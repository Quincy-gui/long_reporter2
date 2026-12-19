"""Chapter-level mapping through real indexed sources and an offline tool double."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import local_model, mapping_skill as skill, workflow as flow
from longreport.tests.test_excel_replay import workbook
from longreport.tests.test_mapping_feedback import template
from longreport.tests.test_workflow import word


class ChapterDiscovery(unittest.TestCase):
    labels = {'接收日期': 'Receipt date', '签发日期': 'Issue date'}

    def setUp(self):
        root = Path(__file__).resolve().parents[2] / 'runtime'
        root.mkdir(exist_ok=True)
        folder = TemporaryDirectory(dir=root)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'batch.db'
        flow.initialize(self.path)
        self.db = flow.connect(self.path)
        self.addCleanup(self.db.close)

    def project(self, *extra):
        ref = template('接收日期：HISTORICAL', '签发日期：HISTORICAL', *extra)
        with self.db:
            self.jid = flow.create(self.db, 'PRIVATE', 'MS', 'ref.docx', ref, '登记')['id']
            flow.add_source(self.db, self.jid, 'PRIVATE.docx', word(
                'CONFIDENTIAL', 'Issue date: 2026-04-08', '项目编号：MS-99', '样品编号：A', '样品编号：B'))
            flow.add_source(self.db, self.jid, 'PRIVATE.xlsx',
                            workbook(('Intake', [('Receipt date', '2026-04-01')])))

    def generate(self):
        with self.db:
            return flow.generate(self.db, self.jid, 1)

    def read(self):
        return flow.chapter(self.db, self.jid, 1)

    def discover(self, enabled=True, **params):
        req = dict(seq=self.read()['seq'], action='chapter', confirmed=True)
        with self.db:
            return flow.mapping(self.db, self.jid, 1, req | params, dict(enabled=enabled))

    def choose(self, payload, llm, *, instruction, tools):
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(tools[0]['function']['name'], skill.SELECT_CHAPTER)
        self.assertEqual(set(payload), {'targets', 'candidates'})
        for private in ('PRIVATE', 'CONFIDENTIAL', 'HISTORICAL', '2026-', 'MS-99', 'B2'):
            self.assertNotIn(private, str((payload, instruction, tools)))
        targets = payload['targets']
        self.assertEqual({t['target'] for t in targets.values()}, set(self.labels))
        catalog = payload['candidates']
        self.assertEqual(len(catalog), 2)
        self.assertEqual({c['format'] for c in catalog.values()}, {'docx', 'xlsx'})
        for item in catalog.values():
            self.assertEqual(set(item), {'file', 'format', 'label', 'unit', 'sheet'})
        picks = {}
        for key, target in targets.items():
            self.assertEqual(set(target['candidates']), set(catalog))
            picks[key], = [k for k, c in catalog.items() if c['label'] == self.labels[target['target']]]
        return skill.SELECT_CHAPTER, dict(choices=picks)

    @staticmethod
    def correction(row):
        return dict(id=row['id'], mode='map', reason='已核对原件', reuse=True,
                    token=row['choice']['token'])

    def test_one_call_skips_exact_and_conflicting_fields_and_restores_preview(self):
        self.project('项目编号：OLD', '样品编号：OLD')
        self.generate()
        before = self.read()['blocks']
        self.assertEqual([b['mode'] for b in before], ['missing', 'missing', 'auto', 'conflict'])
        with patch.object(local_model, 'call_tool', side_effect=self.choose) as model:
            result = self.discover()
            with closing(flow.connect(self.path)) as other:
                restored = flow.view(flow.chapter(other, self.jid, 1), flow.index(other, self.jid))
            self.assertEqual(self.discover(), result)
            model.assert_called_once()
        self.assertEqual(self.read()['blocks'], before)
        self.assertEqual(restored['state'], 'draft')
        batch = restored['proposals']
        self.assertEqual(batch, result['proposals'])
        self.assertEqual((batch['requests'], batch['skipped'], batch['remaining']), (1, 1, 0))
        receipt, issue = batch['rows']
        self.assertEqual(receipt['choice']['value'], '接收日期：2026-04-01')
        self.assertIn('取 B2', receipt['choice']['location'])
        self.assertEqual(issue['choice']['value'], '签发日期：2026-04-08')
        self.assertEqual(issue['choice']['location'], '正文第 2 段')
        self.assertTrue(receipt['reusable'] and issue['reusable'])
        event, = self.db.execute("SELECT detail FROM events WHERE action='mapping.chapter'")
        detail = json.loads(event[0])
        self.assertEqual(detail['steps'][0]['tool'], skill.SELECT_CHAPTER)
        self.assertEqual(detail['steps'][0]['status'], 'ok')
        self.assertNotIn('PRIVATE', event[0])
        self.assertNotIn('2026-', event[0])

    def test_no_model_call_when_rules_resolve_all_fields(self):
        self.project()
        with self.db:
            flow.add_source(self.db, self.jid, 'exact.docx', word('接收日期：正式接收', '签发日期：正式签发'))
        with patch.object(local_model, 'call_tool') as model:
            chapter = self.generate()
            self.assertEqual([b['mode'] for b in chapter['blocks']], ['auto', 'auto'])
            self.discover()
            model.assert_not_called()
        self.assertEqual([b['value'] for b in self.read()['blocks']], ['接收日期：正式接收', '签发日期：正式签发'])

    def test_dense_catalog_narrows_all_fields_once_including_late_sheets(self):
        self.project()
        with self.db:
            sheets = [(f'Sheet {i}', [('Archive date', 'PRIVATE')]) for i in range(40)]
            flow.add_source(self.db, self.jid, 'other.xlsx', workbook(*sheets))
            flow.add_source(self.db, self.jid, 'late.docx', word('Delivery date: 2026-04-10'))
        self.generate()

        def ask(payload, llm, *, instruction, tools):
            tool = tools[0]['function']['name']
            if tool == skill.FIND_CHAPTER:
                self.assertEqual(set(payload), {'targets'})
                self.assertNotIn('PRIVATE', str(payload))
                return tool, dict(terms={'1':['Receipt date'], '2':['Issue date']})
            self.assertEqual(tool, skill.SELECT_CHAPTER)
            self.assertEqual(len(payload['candidates']), 2)
            self.assertNotIn('PRIVATE', str(payload))
            self.assertNotIn('2026-', str(payload))
            picks = {}
            for key, info in payload['targets'].items():
                candidate, = info['candidates']
                self.assertEqual(payload['candidates'][candidate]['label'], self.labels[info['target']])
                picks[key] = candidate
            return tool, dict(choices=picks)

        with patch.object(local_model, 'call_tool', side_effect=ask) as tool:
            preview = self.discover()['proposals']
        self.assertEqual((tool.call_count, preview['requests']), (2, 2))
        self.assertEqual([r['choice']['value'] for r in preview['rows']],
                         ['接收日期：2026-04-01', '签发日期：2026-04-08'])

    def test_overflow_and_invalid_target_candidate_relationship(self):
        self.project('签收地点：旧', '核对地点：旧', '交付地点：旧', '归档地点：旧',
                     '登记地点：旧', '项目代号：旧', '备注地点：旧')
        self.generate()
        def wrong(payload, llm, *, instruction, tools):
            self.assertEqual(len(payload['targets']), 8)
            self.assertNotIn('备注地点', str(payload))
            result = dict.fromkeys(payload['targets'], '0')
            invalid = next(k for k in payload['candidates'] if k not in payload['targets']['8']['candidates'])
            result['8'] = invalid
            return skill.SELECT_CHAPTER, dict(choices=result)
        with patch.object(local_model, 'call_tool', side_effect=wrong) as tool:
            preview = self.discover()['proposals']
        self.assertEqual(tool.call_count, 1)
        self.assertEqual((preview['remaining'], len(preview['rows'])), (1, 8))
        self.assertFalse(any(row.get('choice') for row in preview['rows']))

    def test_save_only_reviewed_rows_require_fresh_tokens_and_keep_approval_separate(self):
        self.project()
        self.generate()
        with patch.object(local_model, 'call_tool', side_effect=self.choose):
            data = self.discover()
        one, two = map(self.correction, data['proposals']['rows'])
        for bad in [dict(two, token=one['token']), dict(two, reason='')]:
            with self.assertRaises(ValueError), self.db:
                flow.save(self.db, self.jid, 1, dict(seq=data['seq'], patches=[one, bad]))
            self.assertTrue(all(b['mode'] == 'missing' for b in self.read()['blocks']))
        with self.db:
            saved = flow.save(self.db, self.jid, 1, dict(seq=data['seq'], patches=[one]))
        self.assertFalse(saved.get('proposals'))
        self.assertFalse(self.read().get('proposals'))
        self.assertEqual(saved['state'], 'draft')
        first, second = saved['blocks']
        self.assertEqual((first['mode'], first['value']), ('edit', '接收日期：2026-04-01'))
        self.assertTrue(first['mapping']['reuse'])
        self.assertEqual((second['mode'], second['value']), ('missing', ''))
        with self.assertRaises(ValueError), self.db:
            flow.save(self.db, self.jid, 1, dict(seq=saved['seq'], patches=[two]))
        with self.assertRaises(ValueError), self.db:
            flow.save(self.db, self.jid, 1, dict(seq=saved['seq'], approve=True))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM mapping_cases').fetchone()[0], 0)

    def test_pending_unconfirmed_disabled_stale_and_approved_cannot_invoke_model(self):
        self.project()
        with patch.object(local_model, 'call_tool', side_effect=self.choose) as model:
            with self.assertRaises(ValueError):
                self.discover()
            self.generate()
            for args in [dict(confirmed=False), dict(enabled=False), dict(seq=-1)]:
                with self.assertRaises(ValueError):
                    self.discover(**args)
            model.assert_not_called()
            data = self.discover()
            patches = [self.correction(r) for r in data['proposals']['rows']]
            with self.db:
                draft = flow.save(self.db, self.jid, 1, dict(seq=data['seq'], patches=patches))
            self.assertEqual([b['mode'] for b in draft['blocks']], ['edit', 'edit'])
            with self.db:
                flow.save(self.db, self.jid, 1, dict(seq=draft['seq'], approve=True))
            with self.assertRaises(ValueError):
                self.discover()
            model.assert_called_once()

    def test_new_source_retires_preview_and_regeneration_uses_exact_evidence(self):
        self.project()
        self.generate()
        with patch.object(local_model, 'call_tool', side_effect=self.choose):
            data = self.discover()
        change = self.correction(data['proposals']['rows'][0])
        with self.db:
            flow.add_source(self.db, self.jid, 'new.docx', word('接收日期：2026-05-01'))
        pending = flow.view(self.read(), flow.index(self.db, self.jid))
        self.assertFalse(pending.get('proposals'))
        updated = self.generate()
        self.assertFalse(updated.get('proposals'))
        self.assertEqual(updated['blocks'][0]['value'], '接收日期：2026-05-01')
        with self.assertRaises(ValueError), self.db:
            flow.save(self.db, self.jid, 1, dict(seq=updated['seq'], patches=[change]))

    def test_upload_during_model_call_does_not_overwrite_newer_revision(self):
        self.project()
        self.generate()

        def upload(*args, **kwargs):
            reply = self.choose(*args, **kwargs)
            with closing(flow.connect(self.path)) as other, other:
                flow.add_source(other, self.jid, 'extra.docx', word('接收日期：2026-06-03'))
            return reply

        with patch.object(local_model, 'call_tool', side_effect=upload) as model:
            with self.assertRaises(ValueError):
                self.discover()
            model.assert_called_once()
        self.assertEqual(self.read()['state'], 'pending')
        self.assertFalse(self.read().get('proposals'))
        self.assertEqual(self.generate()['blocks'][0]['value'], '接收日期：2026-06-03')

    def test_failed_abstaining_or_ambiguous_tool_never_fills_a_draft(self):
        for reply in [TimeoutError('PRIVATE'), ('save', {}), (skill.SELECT_CHAPTER, {'choices': {'1': '99'}}),
                      (skill.SELECT_CHAPTER, {'choices': {'1': '0', '2': '0'}}),
                      (skill.SELECT_CHAPTER, {'choices': {'1': '1', '2': '1'}})]:
            with self.subTest(reply=reply):
                self.project()
                self.generate()
                with patch.object(local_model, 'call_tool', side_effect=[reply]) as model:
                    data = self.discover()
                model.assert_called_once()
                self.assertEqual(data['proposals']['requests'], 1)
                rows = data['proposals']['rows']
                self.assertEqual(len(rows), 2)
                self.assertTrue(all(row['message'] and not row.get('choice') for row in rows))
                self.assertNotIn('PRIVATE', str(rows))
                self.assertTrue(all(b['mode'] == 'missing' for b in self.read()['blocks']))
