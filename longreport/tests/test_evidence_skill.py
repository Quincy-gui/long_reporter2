"""Run the long-report investigation with simulated model responses and isolated data."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import evidence_skill as skill, local_model, retrieval, workflow as flow
from longreport.tests.test_workflow import word


PLAN = ('find_evidence', {'terms': ['Sample receipt date', '收样日期'], 'semantic': True})


class Investigation(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2] / 'runtime'
        root.mkdir(exist_ok=True)
        folder = TemporaryDirectory(dir=root)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'case.db'
        flow.initialize(self.path)
        self.db = flow.connect(self.path)
        self.addCleanup(self.db.close)
        with self.db:
            self.job = flow.create(self.db, 'Private', 'MS', 'reference.docx',
                                   word('样品接收日期：Old', '{{归档地点}}', 'Code: OLD'))['id']
            flow.add_source(self.db, self.job, 'Secret.docx',
                            word('Sample receipt date: NEW', 'Code: MS-VALUE'))
        with self.db:
            data = flow.generate(self.db, self.job, 1)
        self.date, self.site, self.code = data['blocks']
        self.req = dict(seq=data['seq'], block=self.date['id'], confirmed=True)
        self.settings = dict(llm=dict(enabled=True),
                             embedding=dict(enabled=True, model_path='mock', device='cpu'),
                             reranker=dict(enabled=True, model_path='mock', device='cpu'))

    def lookup(self, **fields):
        with self.db:
            return skill.investigate(self.db, self.job, 1, self.req | fields, self.settings)

    def event(self):
        return json.loads(self.db.execute(
            "SELECT detail FROM events WHERE action='evidence.investigate' ORDER BY rowid DESC"
        ).fetchone()[0])

    def test_only_saved_label_sent_keyword_success_skips_ranking_and_never_writes_draft(self):
        before = flow.chapter(self.db, self.job, 1)
        with patch.object(local_model, 'call_tool', return_value=PLAN) as call, \
                patch.object(retrieval, 'search') as rank:
            result = self.lookup(field='Private', query='Foreign input')
        call.assert_called_once()
        self.assertEqual(call.call_args.args[0], {'field': '样品接收日期'})
        self.assertEqual(call.call_args.kwargs['tools'][0]['function']['name'], 'find_evidence')
        rank.assert_not_called()
        self.assertEqual(before, flow.chapter(self.db, self.job, 1))
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['items'][0]['text'], 'Sample receipt date: NEW')
        self.assertIn('需复核', result['items'][0]['location'])
        event = self.event()
        self.assertEqual([s['tool'] for s in event['steps']], ['find_evidence', 'keywords'])
        self.assertTrue(all(s['ms'] >= 0 for s in event['steps']))
        for term in ('NEW', 'Old', 'Private', 'Secret', 'MS-VALUE', 'Foreign input'):
            self.assertNotIn(term, str(call.call_args) + str(event))

    def test_local_semantic_runs_once_only_after_miss_and_returns_review_candidates(self):
        plan = ('find_evidence', dict(terms=['Archive location'], semantic=True))
        with patch.object(local_model, 'call_tool', return_value=plan), \
                patch.object(retrieval, '_rank', return_value=[1, 0]) as rank:
            result = self.lookup(block=self.site['id'])
        rank.assert_called_once()
        self.assertEqual(result['total'], 2)
        self.assertIn('相近候选', result['warning'])
        self.assertTrue(all('需复核' in item['location'] for item in result['items']))
        self.assertEqual([s['status'] for s in self.event()['steps']], ['planned', 'miss', 'candidates'])

    def test_misses_disabled_and_semantic_errors_stop_without_more_calls(self):
        for enabled, requested, outcome, note in [
                (False, True, None, '未执行'), (True, False, None, '未执行'),
                (True, True, RuntimeError('secret'), '不可用'), (True, True, None, '均未命中')]:
            self.settings['embedding']['enabled'] = self.settings['reranker']['enabled'] = enabled
            plan = ('find_evidence', dict(terms=['Archive location'], semantic=requested))
            with self.subTest(note=note), patch.object(local_model, 'call_tool', return_value=plan) as call, \
                    patch.object(retrieval, 'search', side_effect=outcome, return_value={'items': []}) as rank:
                result = self.lookup(block=self.site['id'])
                self.assertEqual(result['items'], [])
                self.assertIn(note, result['warning'])
                self.assertNotIn('secret', str(result) + str(self.event()))
                call.assert_called_once()
                self.assertEqual(rank.call_count, int(enabled and requested))

    def test_reject_invalid_plans_and_failures_without_retry(self):
        bad = [('other', PLAN[1]), ('find_evidence', dict(PLAN[1], target='foreign')),
               ('find_evidence', dict(PLAN[1], semantic='true'))]
        for terms in ([], ['ok']*5, ['ABC', 'abc'], ['x'*49], ['a.pdf'], [5], ['\nabc']):
            bad.append(('find_evidence', dict(terms=terms, semantic=True)))
        for failure in [*bad, TimeoutError('private')]:
            with self.subTest(failure=failure), patch.object(local_model, 'call_tool', side_effect=[failure]) as call, \
                    patch.object(skill, '_keywords') as search:
                result = self.lookup()
                self.assertEqual(result['total'], 0)
                self.assertNotIn('private', str(result))
                self.assertEqual(self.event()['steps'][0]['status'], 'failed')
                call.assert_called_once()
                search.assert_not_called()

    def test_only_plain_missing_fields_from_confirmed_current_draft(self):
        self.assertTrue(skill.eligible(self.date))
        for changes in (dict(mapping={}), dict(pairedRule={}), dict(analysis={}), dict(deriveAnalysis=True),
                        dict(lockedConflict=True), dict(candidates=['x']), dict(path=['field', 'AUCinf']),
                        dict(path=['field', 'Report 2025']), dict(path=['table', 'a', 'b', 'c'])):
            self.assertFalse(skill.eligible(self.date | changes))
        with patch.object(local_model, 'call_tool') as call:
            for fields in [dict(seq=123), dict(confirmed=1), dict(block='other'), dict(block=self.code['id'])]:
                with self.assertRaises(ValueError):
                    self.lookup(**fields)
            self.settings['llm']['enabled'] = False
            with self.assertRaises(ValueError):
                self.lookup()
            self.settings['llm']['enabled'] = True
            with self.db:
                flow.add_source(self.db, self.job, 'extra.docx', word('New file'))
            with self.assertRaises(ValueError):
                self.lookup(seq=flow.chapter(self.db, self.job, 1)['seq'])
            call.assert_not_called()

    def test_revision_changed_during_model_call_discards_match(self):
        def change(*args, **kwargs):
            self.assertFalse(self.db.in_transaction)
            db = flow.connect(self.path)
            self.addCleanup(db.close)
            with db:
                flow.add_source(db, self.job, 'new.docx', word('Additional evidence'))
            return PLAN

        with patch.object(local_model, 'call_tool', side_effect=change):
            result = self.lookup()
        self.assertEqual(result['items'], [])
        self.assertIn('已更新', result['warning'])
        self.assertTrue(self.event()['stale'])

    def test_keyword_limit_and_file_names_are_not_evidence(self):
        with self.db:
            flow.add_source(self.db, self.job, 'Archive location.docx',
                            word(*(f'收样日期 {i}' for i in range(12))))
        with self.db:
            self.req['seq'] = flow.generate(self.db, self.job, 1)['seq']
        with patch.object(local_model, 'call_tool', return_value=PLAN):
            self.assertEqual(self.lookup()['total'], 8)
        plan = ('find_evidence', dict(terms=['Archive location'], semantic=False))
        with patch.object(local_model, 'call_tool', return_value=plan):
            self.assertEqual(self.lookup(block=self.site['id'])['total'], 0)
