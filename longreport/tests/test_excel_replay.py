"""Real Excel parsing, manual confirmation, publication and Word export. Only the model is mocked."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import local_model, workflow as flow
from longreport.tests.test_docx import blocks, sample
from longreport.tests.test_mapping_feedback import template
from longreport.tests.test_sources import NS, links, package
from longreport.tests.test_template_alignment import table


def workbook(*sheets, headers=('Parameter', 'Value', 'Unit')):
    parts, names, targets = {}, [], []
    for i, (name, rows) in enumerate(sheets, 1):
        names.append(f'<sheet name="{name}" r:id="id{i}"/>')
        targets.append(f'worksheets/sheet{i}.xml')
        body = []
        for n, row in enumerate([headers, *rows], 1):
            cells = ''.join(f'<c r="{col}{n}" t="str"><v>{value}</v></c>'
                            for col, value in zip('ABC', row))
            body.append(f'<row>{cells}</row>')
        parts['xl/' + targets[-1]] = '<worksheet><sheetData>' + ''.join(body) + '</sheetData></worksheet>'
    parts['xl/workbook.xml'] = f'<workbook {NS}><sheets>' + ''.join(names) + '</sheets></workbook>'
    parts['xl/_rels/workbook.xml.rels'] = links(*targets)
    return package(parts)


class ExcelReplay(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2] / 'runtime'
        root.mkdir(exist_ok=True)
        folder = TemporaryDirectory(dir=root)
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / 'reports.db'
        flow.initialize(path)
        self.db = flow.connect(path)
        self.addCleanup(self.db.close)
        self.ref = template('样品质量：999 mg')

    def project(self, name, mass, *, shuffled=False, extra=None):
        readings = [('Container mass', '2.7', 'mg'), ('Sample mass', mass, 'mg')]
        sheets = [('Intake', [('Shipping mass', '42', 'mg')]), ('Release', readings)]
        if shuffled:
            readings.reverse()
            sheets.reverse()
        files = [(name + '-packing.xlsx', workbook(('Packing', [('Box mass', '56', 'mg')]))),
                 (name + '-results.xlsx', workbook(*sheets))]
        if extra:
            files.append(('supplement.xlsx', workbook(('Other', [extra]))))
        with self.db:
            jid = flow.create(self.db, name, 'MS', 'report.docx', self.ref, '样品登记')['id']
            for filename, data in (reversed(files) if shuffled else files):
                flow.add_source(self.db, jid, filename, data)
        with self.db:
            return jid, flow.generate(self.db, jid, 1)

    def action(self, jid, action, **kwargs):
        current = flow.chapter(self.db, jid, 1)
        request = dict(seq=current['seq'], id=current['blocks'][0]['id'], action=action, **kwargs)
        with self.db:
            return flow.mapping(self.db, jid, 1, request, llm={'enabled': True})

    def approve_candidate(self, name, mass):
        jid, chapter = self.project(name, mass)
        self.assertEqual(chapter['blocks'][0]['mode'], 'missing')
        self.assertTrue(self.action(jid, 'options')['canDiscoverSources'])

        def choose(payload, llm, *, instruction, tools):
            self.assertEqual(payload['target'], '样品质量')
            sent = json.dumps(payload, ensure_ascii=False)
            for private in (mass, '999', '.xlsx', 'B3'):
                self.assertNotIn(private, sent)
            token, = [key for key, c in payload['candidates'].items()
                      if c['label'] == 'Sample mass' and c['sheet'] == 'Release']
            return 'select_source_mapping', {'choice': token}

        with patch.object(local_model, 'call_tool', side_effect=choose) as call:
            data = self.action(jid, 'discover', confirmed=True)
        call.assert_called_once()
        self.assertEqual((data['discovery']['files'], data['discovery']['sheets']), (2, 3))
        choice, = data['choices']
        self.assertEqual(choice['token'], data['recommended'])
        self.assertEqual(choice['name'], name + '-results.xlsx')
        self.assertIn('Release!A3:C3', choice['location'])
        self.assertEqual(flow.chapter(self.db, jid, 1)['blocks'][0]['mode'], 'missing')
        change = dict(id=chapter['blocks'][0]['id'], mode='map', token=choice['token'],
                      reuse=True, reason='已核对正式工作表、项目名称和单位')
        with self.db:
            approved = flow.save(self.db, jid, 1, dict(seq=chapter['seq'], patches=[change], approve=True))
        self.assertEqual(approved['blocks'][0]['value'], '样品质量：' + mass + ' mg')
        return jid

    def publish(self):
        one = self.approve_candidate('A', '11.1')
        self.assertFalse(self.action(one, 'replay')['canPublish'])
        two = self.approve_candidate('B', '22.2')
        replay = self.action(two, 'replay')
        self.assertTrue(replay['canPublish'], replay)
        self.assertEqual([case['status'] for case in replay['results']], ['pass'])
        self.assertEqual(replay['proposal']['selectors'], [
            dict(format='xlsx', sheet='Release', path=['field', 'Sample mass'], unit='mg')])
        self.assertEqual(self.action(two, 'publish', stamp=replay['stamp'])['version'], 1)

    def test_published_mapping_follows_sheet_and_label_across_permutations(self):
        self.publish()
        with patch.object(local_model, 'call_tool', side_effect=AssertionError('unexpected model call')):
            jid, chapter = self.project('C', '33.3', shuffled=True)
            block, = chapter['blocks']
            self.assertEqual((block['mode'], block['mapping']['version']), ('auto', 1))
            self.assertEqual(block['evidence']['name'], 'C-results.xlsx')
            self.assertIn('Release!A2:C2', block['evidence']['location'])
            self.assertFalse(self.action(jid, 'options')['canDiscoverSources'])
            with self.db:
                flow.save(self.db, jid, 1, dict(seq=chapter['seq'], approve=True))
            with self.db:
                output = flow.export(self.db, jid, False)
        self.assertEqual(blocks(output)[0]['text'], '样品质量：33.3 mg')

    def test_published_sheet_cannot_hide_another_workbooks_conflicting_value_or_unit(self):
        self.publish()
        for key, other in [('different', ('Sample mass', '33.4', 'mg')), ('unit', ('Sample mass', '33.3', 'g'))]:
            with self.subTest(key=key):
                jid, chapter = self.project(key, '33.3', shuffled=True, extra=other)
                block, = chapter['blocks']
                self.assertEqual((block['mode'], block['value'], block['source']), ('conflict', '', ''))
                self.assertTrue(block['lockedConflict'])
                self.assertFalse(self.action(jid, 'options')['canDiscoverSources'])
                with self.assertRaisesRegex(ValueError, '冲突'), self.db:
                    flow.save(self.db, jid, 1, dict(seq=chapter['seq'], approve=True))

    def test_column_selection_keeps_row_key_local_and_uses_only_its_cell(self):
        ref = sample(table(['Group', '签发日期'], ['Private-A', 'OLD']),
                     {'word/header1.xml': '<hdr/>', 'word/footer1.xml': '<ftr/>'})
        xlsx = workbook(('Release', [('Private-B', '2026-03-01', '2026-03-02'),
                                     ('Private-A', '2026-04-01', '2026-04-02')]),
                        headers=('Group', 'Study completion date', 'Report issue date'))
        with self.db:
            jid = flow.create(self.db, '报告核对', 'MS', 'ref.docx', ref, '归档')['id']
            flow.add_source(self.db, jid, 'internal-release.xlsx', xlsx)
        with self.db:
            chapter = flow.generate(self.db, jid, 1)
        target = chapter['blocks'][-1]

        def choose(payload, llm, *, instruction, tools):
            self.assertEqual((payload['target'], payload['rowHeader']), ('签发日期', 'Group'))
            for private in ('Private-', 'internal-release', '2026-', 'OLD'):
                self.assertNotIn(private, str((payload, instruction, tools)))
            token, = [k for k, item in payload['candidates'].items() if item['label'] == 'Report issue date']
            return 'select_source_mapping', {'choice': token}

        request = dict(action='discover', seq=chapter['seq'], id=target['id'], confirmed=True)
        with patch.object(local_model, 'call_tool', side_effect=choose) as call, self.db:
            result = flow.mapping(self.db, jid, 1, request, llm={'enabled': True})
        call.assert_called_once()
        choice, = result['choices']
        self.assertEqual(choice['rule']['path'], ['table', 'Group', 'Private-A', 'Report issue date'])
        self.assertIn('取 C3', choice['location'])
        change = dict(id=target['id'], mode='map', token=choice['token'], reason='已核对签发行及列')
        with self.db:
            saved = flow.save(self.db, jid, 1, dict(seq=chapter['seq'], patches=[change], approve=True))
        self.assertEqual(saved['blocks'][-1]['value'], '2026-04-02')
