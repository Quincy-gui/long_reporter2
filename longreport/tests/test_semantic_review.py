"""Saved claim/evidence pairs only. No model, gateway or external documents."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import local_model, workflow as flow
from longreport.tests.test_template_alignment import section
from longreport.tests.test_template_library import doc
from longreport.tests.test_workflow import word


LLM = dict(enabled=True, model='test', base_url='http://127.0.0.1:8000/v1')
DIRECTION = ('甲组均值高于乙组。', '甲组均值低于乙组。')
NEGATION = ('发现样品混淆。', '未发现样品混淆。')
UNSUPPORTED = ('两组差异显著。', '甲组均值为 8，乙组均值为 12。')
CORRECT = ('乙组均值高于甲组。', DIRECTION[1])


class SemanticReview(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2] / 'runtime'
        root.mkdir(exist_ok=True)
        tmp = TemporaryDirectory(dir=root)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'review.db'
        flow.initialize(self.path)
        self.db = flow.connect(self.path)
        self.addCleanup(self.db.close)
        model = patch.object(local_model, 'request')
        self.send = model.start()
        self.addCleanup(model.stop)

    def create(self, *pairs):
        template = doc(section('档案登记', *(['旧稿段落。'] * len(pairs))))
        lines = dict.fromkeys(e for _, e in pairs if e)
        with self.db:
            self.job = flow.create(self.db, '内部项目', 'MS', 'ref.docx', template)['id']
            flow.add_source(self.db, self.job, 'private.docx', word(*lines, '无关的保密段落。'))
        with self.db:
            ch = flow.generate(self.db, self.job, 1)
            sources = {i['text']: i['id'] for i in flow.index(self.db, self.job).items.values()}
            changes = [dict(id=b['id'], mode='edit', value=t, source=sources[e] if e else '',
                            reason='本机核对意见') for b, (t, e) in zip(ch['blocks'][1:], pairs, strict=True)]
            return flow.save(self.db, self.job, 1, dict(seq=ch['seq'], patches=changes))

    def review(self, ch, page=0, stamp=None, llm=LLM):
        request = dict(seq=ch['seq'], page=page)
        if stamp is not None:
            request.update(confirmed=True, stamp=stamp)
        with self.db:
            return flow.semantic(self.db, self.job, 1, request, llm)

    def reminders(self, ch):
        with self.db:
            issues = flow.quality(self.db, self.job, 1, dict(seq=ch['seq']))['issues']
        return [(i['level'], i['block']) for i in issues if i['code'] == 'semantic']

    def test_exact_payload_local_reminders_and_approval(self):
        pairs = [DIRECTION, NEGATION, UNSUPPORTED, CORRECT]
        ch = self.create(*pairs)
        preview = self.review(ch)
        self.assertEqual([r['code'] for r in preview['rows']], ['pending'] * 4)
        self.assertTrue(all('private.docx' in r['source'] for r in preview['rows']))
        self.assertEqual(self.reminders(ch), [])
        self.send.assert_not_called()
        codes = ['direction', 'negation', 'unsupported', 'ok']
        self.send.return_value = dict(zip('1234', codes))
        result = self.review(ch, stamp=preview['stamp'])
        self.assertEqual(result['requests'], 1)
        self.assertEqual([r['code'] for r in result['rows']], codes)
        expected = {str(i): dict(text=t, evidence=e) for i, (t, e) in enumerate(pairs, 1)}
        self.assertEqual(self.send.call_args.args[0], dict(items=expected))
        self.assertEqual(self.reminders(ch), [('review', b['id']) for b in ch['blocks'][1:4]])
        saved = flow.chapter(self.db, self.job, 1)
        self.assertEqual((saved['seq'], saved['state']), (ch['seq'], 'draft'))
        self.assertEqual([b['value'] for b in saved['blocks'][1:]], [t for t, _ in pairs])
        event, = self.db.execute("SELECT detail FROM events WHERE action='chapter.semantic'")
        for private in ('private.docx', '内部项目', '甲组', '混淆', '旧稿', '本机核对意见'):
            self.assertNotIn(private, event[0])
        with self.db:
            approved = flow.save(self.db, self.job, 1, dict(seq=ch['seq'], approve=True))
        self.assertEqual(approved['state'], 'approved')
        self.assertTrue(self.review(approved)['cached'])
        self.send.assert_called_once()

    def test_no_source_long_or_incomplete_text_stays_local(self):
        ch = self.create((NEGATION[0], ''), (DIRECTION[0], '长' * 601),
                         ('未见' + '长' * 360, NEGATION[1]), ('甲组高于{{待核}}。', DIRECTION[1]))
        preview = self.review(ch)
        self.assertEqual([r['code'] for r in preview['rows']], ['manual'] * 4)
        self.assertTrue(all(not r['evidence'] for r in preview['rows']))
        self.assertEqual(self.review(ch, stamp=preview['stamp'])['requests'], 0)
        self.send.assert_not_called()

    def test_one_edit_keeps_other_findings_and_only_resends_the_changed_claim(self):
        ch = self.create(DIRECTION, NEGATION)
        self.send.return_value = {'1':'direction','2':'negation'}
        self.review(ch, stamp=self.review(ch)['stamp'])
        first, second = ch['blocks'][1:]
        with self.db:
            revised = flow.save(self.db, self.job, 1, dict(seq=ch['seq'], patches=[
                dict(id=first['id'], mode='edit', source=first['source'], value=CORRECT[0])]))
        self.assertEqual(self.reminders(revised), [('review', second['id'])])
        preview = self.review(revised)
        self.assertEqual([r['code'] for r in preview['rows']], ['pending','negation'])
        self.send.return_value = {'1':'ok'}
        self.review(revised,stamp=preview['stamp'])
        self.assertEqual(self.send.call_args.args[0], dict(items={'1':dict(text=CORRECT[0], evidence=CORRECT[1])}))
        self.assertEqual(self.reminders(revised), [('review',second['id'])])

    def test_second_confirm_in_flight_is_rejected_then_reuses_commit(self):
        ch = self.create(DIRECTION)
        stamp = self.review(ch)['stamp']
        def simultaneous(*args, **kwargs):
            with closing(flow.connect(self.path)) as other, self.assertRaisesRegex(ValueError,'正在运行'):
                flow.semantic(other,self.job,1,dict(seq=ch['seq'],confirmed=True,stamp=stamp),LLM)
            return {'1':'direction'}
        self.send.side_effect = simultaneous
        self.review(ch, stamp=stamp)
        self.assertTrue(self.review(ch, stamp=stamp)['cached'])
        self.send.assert_called_once()

    def test_recomputed_analysis_uses_local_calculation_and_selected_sources(self):
        with self.db:
            self.job = flow.create(self.db,'分析','MS','ref.docx',doc(section('结果','甲组均值高于乙组。')))['id']
            flow.add_source(self.db,self.job,'new.docx',word('甲组均值：8','乙组均值：12','未选用的意见。'))
        with self.db:
            ch = flow.generate(self.db,self.job,1)
        b = ch['blocks'][-1]
        self.assertEqual(b['mode'],'review')
        preview = self.review(ch)
        row, = preview['rows']
        self.assertEqual(row['text'],'甲组均值低于乙组。')
        self.assertIn('甲组 8、乙组 12',row['evidence'])
        self.assertIn('正文第 2 段',row['source'])
        self.send.return_value = {'1':'ok'}
        self.review(ch,stamp=preview['stamp'])
        self.assertNotIn('未选用',str(self.send.call_args.args[0]))
        with self.db, self.assertRaisesRegex(ValueError,'待确认分析'):
            flow.save(self.db,self.job,1,dict(seq=ch['seq'],approve=True))

    def test_one_page_at_a_time_and_cache_after_reopen(self):
        ch = self.create(*([DIRECTION] * 6 + [NEGATION]))
        first = self.review(ch)
        self.assertEqual((first['total'], first['pages'], len(first['rows'])), (7, 2, 6))
        second = self.review(ch, page=1)
        with self.assertRaises(ValueError):
            self.review(ch, page=1, stamp=first['stamp'])
        self.send.assert_not_called()
        self.send.return_value = {'1': 'negation'}
        self.review(ch, page=1, stamp=second['stamp'])
        self.assertEqual(self.send.call_args.args[0], dict(items={'1': dict(text=NEGATION[0], evidence=NEGATION[1])}))
        with closing(flow.connect(self.path)) as reopened:
            cached = flow.semantic(reopened, self.job, 1, dict(seq=ch['seq'], page=1), LLM)
        self.assertTrue(cached['cached'])
        self.assertEqual((cached['requests'], cached['rows'][0]['code']), (0, 'negation'))
        self.assertFalse(self.review(ch)['cached'])
        self.assertEqual(self.reminders(ch), [('review', ch['blocks'][-1]['id'])])
        self.send.assert_called_once()

    def test_same_inputs_in_another_project_do_not_share_results(self):
        ch = self.create(DIRECTION)
        stamp = self.review(ch)['stamp']
        self.send.return_value = {'1': 'direction'}
        self.review(ch, stamp=stamp)
        other = self.create(DIRECTION)
        self.assertFalse(self.review(other)['cached'])
        self.assertEqual(self.reminders(other), [])
        with self.assertRaises(ValueError):
            self.review(other, stamp=stamp)
        self.send.assert_called_once()

    def test_correction_and_new_files_invalidate_review(self):
        ch = self.create(DIRECTION)
        stamp = self.review(ch)['stamp']
        self.send.return_value = {'1': 'direction'}
        self.review(ch, stamp=stamp)
        b = ch['blocks'][-1]
        with self.db:
            revised = flow.save(self.db, self.job, 1, dict(seq=ch['seq'], patches=[
                dict(id=b['id'], mode='edit', source=b['source'], value=CORRECT[0])]))
        self.assertEqual(self.reminders(revised), [])
        self.assertFalse(self.review(revised)['cached'])
        for old in (ch, revised):
            with self.assertRaises(ValueError):
                self.review(old, stamp=stamp)
        with self.db:
            flow.add_source(self.db, self.job, 'extra.docx', word('补充原件。'))
        with self.assertRaises(ValueError):
            self.review(flow.chapter(self.db, self.job, 1))
        with self.db:
            fresh = flow.generate(self.db, self.job, 1)
        self.assertFalse(self.review(fresh)['cached'])
        self.send.assert_called_once()

    def test_newer_edit_while_request_is_in_flight_wins(self):
        ch = self.create(DIRECTION)
        stamp = self.review(ch)['stamp']
        b = ch['blocks'][-1]

        def concurrent_edit(*args, **kwargs):
            with closing(flow.connect(self.path)) as db, db:
                flow.save(db, self.job, 1, dict(seq=ch['seq'], patches=[
                    dict(id=b['id'], mode='edit', source=b['source'], value=CORRECT[0])]))
            return {'1': 'direction'}

        self.send.side_effect = concurrent_edit
        discarded = self.review(ch, stamp=stamp)
        self.assertEqual(discarded['rows'][0]['code'], 'manual')
        saved = flow.chapter(self.db, self.job, 1)
        self.assertEqual(saved['blocks'][-1]['value'], CORRECT[0])
        self.assertFalse(self.review(saved)['cached'])
        self.assertEqual(self.reminders(saved), [])
        self.send.assert_called_once()

    def test_mixed_page_excludes_manual_rows_and_rejects_fake_approval(self):
        ch = self.create(('未发现杂质。', ''), DIRECTION, ('普通归档文字。', '标本复查。'))
        preview = self.review(ch)
        self.assertEqual([r['code'] for r in preview['rows']], ['manual', 'pending'])
        self.send.return_value = {'2': 'uncertain'}
        request = dict(seq=ch['seq'], page=0, stamp=preview['stamp'], confirmed=True,
                       approve=True, items={'2': dict(text='伪造草稿', evidence='伪造依据')})
        with self.db:
            result = flow.semantic(self.db, self.job, 1, request, LLM)
        self.assertEqual(self.send.call_args.args[0], dict(items={'2': dict(text=DIRECTION[0], evidence=DIRECTION[1])}))
        self.assertEqual([r['code'] for r in result['rows']], ['manual', 'uncertain'])
        self.assertEqual(flow.chapter(self.db, self.job, 1)['state'], 'draft')
        self.assertEqual(self.reminders(ch), [('review', ch['blocks'][2]['id'])])

    def test_no_requests_for_invalid_preview_parameters(self):
        ch = self.create(DIRECTION)
        stamp = self.review(ch)['stamp']
        for args in (dict(page=-1), dict(page=1), dict(stamp='invalid'),
                     dict(llm={'enabled': False}), dict(llm=dict(LLM, model='other'), stamp=stamp)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.review(ch, **args)
        self.send.assert_not_called()

    def test_timeout_unknown_ids_and_invalid_codes_degrade_without_retry(self):
        ch = self.create(DIRECTION, NEGATION)
        stamp = self.review(ch)['stamp']
        for reply in (TimeoutError('private'), {'1': 'ok'}, {'1': 'ok', '9': 'ok'},
                      {'1': 'ok', '2': '直接批准'}, {'1': 'ok', '2': ['negation']}):
            with self.subTest(reply=reply):
                self.send.reset_mock()
                self.send.side_effect = [reply]
                result = self.review(ch, stamp=stamp)
                self.assertEqual([r['code'] for r in result['rows']], ['manual', 'manual'])
                self.assertFalse(self.review(ch)['cached'])
                self.assertEqual(self.reminders(ch), [])
                self.send.assert_called_once()
