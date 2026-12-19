"""Offline cross-format discovery through the chapter API and real document readers."""
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pypdfium2 as pdfium

from longreport import local_model, mapping_skill as skill, workflow as flow
from longreport.tests.test_docx import blocks
from longreport.tests.test_excel_replay import workbook
from longreport.tests.test_layout import fixture
from longreport.tests.test_mapping_feedback import template
from longreport.tests.test_pair_learning import slide
from longreport.tests.test_sources import NS, package
from longreport.tests.test_workflow import word


class SourceDiscovery(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2] / 'runtime'
        root.mkdir(exist_ok=True)
        tmp = TemporaryDirectory(dir=root)
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'mixed.db'
        flow.initialize(path)
        self.db = flow.connect(path)
        self.addCleanup(self.db.close)

    def project(self, name, ref, **files):
        with self.db:
            jid = flow.create(self.db, name, 'MS', 'template.docx', ref, '项目登记')['id']
            for fmt, raw in files.items():
                flow.add_source(self.db, jid, f'{name}.{fmt}', raw)
        with self.db:
            return jid, flow.generate(self.db, jid, 1)

    def action(self, jid, op, position=0, **args):
        ch = flow.chapter(self.db, jid, 1)
        request = dict(action=op, seq=ch['seq'], id=ch['blocks'][position]['id'], **args)
        with self.db:
            return flow.mapping(self.db, jid, 1, request, llm=dict(enabled=True))

    @patch.object(pdfium.PdfPage, 'render', side_effect=AssertionError('unexpected page render'))
    def test_one_catalog_for_four_formats_keeps_values_and_source_text_local(self, render):
        expected = {
            '交付日期': ('docx', 'Delivery date', '2026-01-02', '正文第 2 段'),
            '接收日期': ('xlsx', 'Receipt date', '2026-01-04', 'Intake!A2:B2'),
            '采集地点': ('pptx', 'Site', 'Site-PRIVATE', '幻灯片第 1 页'),
            '签发日期': ('pdf', 'Report issue date', '2026-01-09', '第 1 页'),
        }
        ref = template(*(target + '：HISTORICAL' for target in expected))
        jid, _ = self.project('PRIVATE', ref,
            docx=word('CONFIDENTIAL paragraph', 'Delivery date: 2026-01-02'),
            xlsx=workbook(('Intake', [('Receipt date', '2026-01-04')])),
            pptx=slide('PRIVATE'), pdf=fixture(body='Report issue date: 2026-01-09'))
        before = flow.chapter(self.db, jid, 1)
        formats = {fmt: 1 for fmt, *_ in expected.values()}

        def choose(payload, llm, *, instruction, tools):
            self.assertEqual(tools[0]['function']['name'], skill.SELECT)
            self.assertEqual(set(payload), {'target', 'unit', 'candidates'})
            for private in ('PRIVATE', 'HISTORICAL', 'CONFIDENTIAL', '2026-', 'B2', 'REASON', 'QUERY'):
                self.assertNotIn(private, str((payload, tools, instruction)))
            candidates = payload['candidates']
            self.assertEqual(len({c['file'] for c in candidates.values()}), 4)
            for meta in candidates.values():
                self.assertEqual(set(meta), {'file', 'format', 'label', 'sheet', 'unit'})
                self.assertIs(type(meta['file']), int)
                self.assertEqual(meta['sheet'], 'Intake' if meta['format'] == 'xlsx' else '')
            label = expected[payload['target']][1]
            token, = [k for k, c in candidates.items() if c['label'] == label]
            return skill.SELECT, {'choice': token}

        with patch.object(local_model, 'call_tool', side_effect=choose) as model:
            for i, (target, (fmt, label, value, location)) in enumerate(expected.items()):
                with self.subTest(fmt=fmt):
                    self.assertTrue(self.action(jid, 'options', i)['canDiscoverSources'])
                    result = self.action(jid, 'discover', i, confirmed=True, q='QUERY', reason='REASON')
                    stats = result['discovery']
                    self.assertEqual(stats['formats'], formats)
                    self.assertEqual((stats['files'], stats['sheets'], stats['candidates'], stats['requests']),
                                     (4, 1, 4, 1))
                    item, = result['choices']
                    self.assertEqual(item['name'], 'PRIVATE.' + fmt)
                    self.assertEqual(item['rule']['path'], ['field', label])
                    self.assertIn(location, item['location'])
                    self.assertEqual(item['value'], target + '：' + value)
        self.assertEqual(model.call_count, 4)
        self.assertEqual(flow.chapter(self.db, jid, 1), before)
        logs = [json.loads(r[0]) for r in self.db.execute(
            "SELECT detail FROM events WHERE action='mapping.discover'")]
        self.assertEqual(len(logs), 4)
        for log in logs:
            self.assertTrue(log['suggested'])
            self.assertNotIn('PRIVATE', str(log))
            self.assertNotIn('2026-', str(log))
        render.assert_not_called()

    def test_image_only_page_and_sentence_with_colon_never_trigger_inference(self):
        with patch.object(local_model, 'call_tool') as model, patch.object(
                pdfium.PdfPage, 'render', side_effect=AssertionError('unexpected page render')):
            jid, _ = self.project('scan', template('签发日期：OLD'), pdf=fixture(body=''),
                docx=word('These are the private notes for this project: confidential'))
            result = self.action(jid, 'discover', confirmed=True)
        model.assert_not_called()
        self.assertEqual(result['choices'], [])
        self.assertEqual(result['discovery']['requests'], 0)
        self.assertEqual(flow.chapter(self.db, jid, 1)['blocks'][0]['mode'], 'missing')

    def test_same_label_in_word_and_pdf_does_not_let_model_choose_official_version(self):
        for other in ('2026-02-03', '2026-02-04'):
            with self.subTest(other=other):
                jid, _ = self.project(other, template('签发日期：OLD'),
                    docx=word('Report issue date: ' + other),
                    pdf=fixture(body='Report issue date: 2026-02-03'))
                with patch.object(local_model, 'call_tool', return_value=(skill.SELECT, {'choice': '1'})):
                    result = self.action(jid, 'discover', confirmed=True)
                self.assertEqual(result['choices'], [])
                self.assertFalse(result['recommended'])
                self.assertEqual(self.action(jid, 'options')['total'], 2)
                self.assertEqual(flow.chapter(self.db, jid, 1)['blocks'][0]['mode'], 'missing')

    def test_hidden_table_and_two_labels_on_one_line_are_not_reusable(self):
        raw = package({'word/document.xml': f"""<document {NS}><body><tbl>
            <tr><tc><p><t>Parameter</t></p></tc><tc><p><t>Value</t></p></tc></tr>
            <tr><tc><p><t>Report date</t></p></tc>
                <tc><p><r><rPr><vanish/></rPr><t>PRIVATE</t></r></p></tc></tr>
            </tbl></body></document>"""})
        jid, _ = self.project('review', template('签发日期：OLD'), docx=raw,
                              pdf=fixture(body='Issue date: 2026-01-01  ID: PRIVATE'))
        self.assertEqual(self.action(jid, 'options')['total'], 0)
        with patch.object(local_model, 'call_tool') as model:
            self.assertFalse(self.action(jid, 'discover', confirmed=True)['choices'])
            model.assert_not_called()

    def test_published_pdf_selector_tracks_new_page_but_rejects_conflicting_word_value(self):
        ref = template('签发日期：OLD')
        for name, date in [('A', '2026-03-01'), ('B', '2026-04-02')]:
            jid, ch = self.project(name, ref, pdf=fixture(body='Report issue date: ' + date))
            with patch.object(local_model, 'call_tool', return_value=(skill.SELECT, {'choice': '1'})):
                item, = self.action(jid, 'discover', confirmed=True)['choices']
            change = dict(id=ch['blocks'][0]['id'], mode='map', token=item['token'],
                          reason='已核对原件的签发日期', reuse=True)
            with self.db:
                flow.save(self.db, jid, 1, dict(seq=ch['seq'], approve=True, patches=[change]))
            replay = self.action(jid, 'replay')
            self.assertEqual(replay['canPublish'], name == 'B')
        self.assertEqual(replay['proposal']['selectors'], [
            dict(format='pdf', sheet='', unit='', path=['field', 'Report issue date'])])
        self.action(jid, 'publish', stamp=replay['stamp'])

        data = BytesIO()
        with pdfium.PdfDocument(fixture(body='Report issue date: 2026-05-03')) as doc:
            doc.new_page(612, 792, index=0).close()
            doc.save(data)
        with patch.object(local_model, 'call_tool', side_effect=AssertionError('unexpected model call')):
            jid, ch = self.project('Renamed', ref, pdf=data.getvalue())
            block, = ch['blocks']
            self.assertEqual((block['mode'], block['value']), ('auto', '签发日期：2026-05-03'))
            self.assertEqual(block['evidence']['name'], 'Renamed.pdf')
            self.assertEqual(block['evidence']['location'], '第 2 页')
            with self.db:
                flow.save(self.db, jid, 1, dict(seq=ch['seq'], approve=True))
                output = flow.export(self.db, jid, False)
            self.assertEqual(blocks(output)[0]['text'], '签发日期：2026-05-03')

            jid, ch = self.project('D', ref, pdf=data.getvalue(), docx=word('Report issue date: 2026-05-04'))
            block, = ch['blocks']
            self.assertEqual((block['mode'], block['value'], block['source']), ('conflict', '', ''))
            self.assertFalse(self.action(jid, 'options')['canDiscoverSources'])
            with self.assertRaisesRegex(ValueError, '冲突'), self.db:
                flow.save(self.db, jid, 1, dict(seq=ch['seq'], approve=True))
