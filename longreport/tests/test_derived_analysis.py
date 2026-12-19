"""Derived narrative never relies on an old conclusion, an old value, or the order of rows."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from longreport import analysis_agent, derived_analysis as narrative, derived_docx, docx_engine
from longreport import local_model, matching, sources
from longreport.tests.test_sources import spreadsheet
from longreport.tests.test_template_alignment import table
from longreport.tests.test_template_library import doc


OLD = '结果显示，甲组的 Cmax 高于乙组，浓度分别为 987.65 和 12.33，约为乙组的 80.101 倍。'
TITLE = '实验结果'


def paragraph(text=OLD, bid='d1p2s1'):
    return dict(id=bid, role='paragraph', kind='text', location='正文 · 第 2 段',
                text=derived_docx.REVIEW, part=docx_engine.MAIN, mode='missing', path=[],
                reason='', source='', value='', manual=False, lockedConflict=False,
                templateDynamic=True, deriveAnalysis=narrative.hint(text, TITLE))


def current(*rows, header='Cmax (ng/mL)'):
    body = table(['组别', header], *rows)
    items = sources.scan('records.docx', doc(body))['items']
    return matching.Index([dict(item, id=str(n), name='records.docx') for n, item in enumerate(items)])


def propose(block, evidence):
    proposal, = narrative.propose(dict(title=TITLE, blocks=[block]), evidence)
    return proposal


class Narrative(unittest.TestCase):
    def test_order_is_explicit_reversal_ratios_and_approval(self):
        evidence = current(['乙组','8'], ['甲组','3'])
        block = paragraph()
        before = deepcopy(block)
        result = propose(block, evidence)
        self.assertEqual(block, before)
        self.assertTrue(result['ready'], result)
        self.assertEqual(result['kind'], 'analysis')
        self.assertIn('records.docx 表 1 第 3 行', result['origin'])
        b = result['changes'][block['id']]
        self.assertEqual(b['mode'], 'review')
        self.assertIn('甲组的Cmax低于乙组', result['preview'])
        self.assertIn('0.375 倍', result['preview'])
        self.assertEqual(result['preview'], b['value'])
        self.assertEqual(b['analysis']['facts'][0]['unit'], 'ng/mL')
        self.assertEqual(b['analysis']['facts'][0]['values'], ['3','8'])
        for marker in ('高于','987.65','12.33','80.101','甲组','乙组','Cmax'):
            self.assertNotIn(marker, json.dumps(block['deriveAnalysis'], ensure_ascii=False))
        with self.assertRaises(ValueError):
            analysis_agent.revise(b, dict(mode='confirm', value=OLD), evidence)
        analysis_agent.revise(b, dict(mode='confirm', value=result['preview']), evidence)
        self.assertEqual(b['mode'], 'edit')

    def test_unordered_excel_trend_and_auc_subtypes(self):
        rows = '''
        <row><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c>
          <c r="C1" t="str"><v>AUC0-t (ng·h/mL)</v></c><c r="D1" t="str"><v>AUC0-∞ (ng·h/mL)</v></c></row>
        <row><c r="A2" t="str"><v>高剂量组</v></c><c r="B2"><v>8</v></c><c r="C2"><v>30</v></c><c r="D2"><v>10</v></c></row>
        <row><c r="A3" t="str"><v>低剂量组</v></c><c r="B3"><v>20</v></c><c r="C3"><v>10</v></c><c r="D3"><v>20</v></c></row>
        <row><c r="A4" t="str"><v>中剂量组</v></c><c r="B4"><v>12</v></c><c r="C4"><v>15</v></c><c r="D4"><v>15</v></c></row>'''
        items = sources.scan('study.xlsx', spreadsheet(rows))['items']
        evidence = matching.Index([dict(row, id=str(n), name='study.xlsx') for n, row in enumerate(items)])
        text = '随着剂量增加，Cmax 和 AUC0-t 呈上升趋势。'
        result = propose(paragraph(text), evidence)
        self.assertTrue(result['ready'], result)
        self.assertIn('Results!A4:D4', result['origin'])
        self.assertIn('Cmax 呈下降趋势', result['preview'])
        self.assertIn('AUC0-t 呈上升趋势', result['preview'])
        for variant in ('AUC','AUCinf','AUC(0-t)'):
            self.assertFalse(propose(paragraph(text.replace('AUC0-t',variant)), evidence)['ready'])
        replaced = propose(paragraph(text.replace('AUC0-t','AUC0-∞')), evidence)
        self.assertIn('AUC0-∞ 均呈下降趋势', replaced['preview'])

    def test_unresolved_records_do_not_produce_changes(self):
        first, second = ['甲组','4'], ['乙组','3']
        for evidence in [current(first),current(first,second,second),current(first,['乙组','0']),
                         current(first,['乙组','BLQ']), current(first,['丙组','9']),
                         current(first,['乙组','3 mg/mL']), current(first,second,header='Tmax')]:
            result = propose(paragraph(), evidence)
            self.assertFalse(result['ready'], result)
            self.assertFalse(result['changes'])
        for label, value in [('review', True), ('location', '表 2 第 3 行')]:
            evidence = current(first, second)
            list(evidence.items.values())[-1][label] = value
            self.assertFalse(propose(paragraph(), evidence)['ready'])

    def test_protected_claims_and_marking_a_new_analysis(self):
        for neutral in ('本报告汇总数据表及项目交接记录。','提示：使用前请确认资料版本。','统计资料与说明',
                        '注：甲组的 Cmax 高于乙组。', '图 1 组间统计比较', '说明：本批统计图仅供演示。'):
            self.assertIsNone(narrative.hint(neutral, TITLE))
        evidence = current(['甲组','2'], ['乙组','9'])
        for word in ('显著','因为','判定','导致','差异无统计学意义'):
            b = paragraph(word+OLD)
            self.assertEqual(b['deriveAnalysis'], {'protected': True})
            self.assertFalse(propose(b, evidence)['ready'])
            narrative.mark(b, TITLE)
            analysis_agent.calculate(b, evidence)
            self.assertTrue(b['analysis']['protected'])
            with self.assertRaises(ValueError):
                analysis_agent.revise(b, dict(mode='recalculate'), evidence)
        marked = [paragraph('普通段落。', bid=str(i)) for i in (1,2)]
        for b in marked:
            narrative.mark(b, TITLE)
            self.assertEqual(b['analysis']['rule']['groups'], [])
            with self.assertRaises(ValueError):
                narrative.mark(b, TITLE)
        self.assertNotEqual(marked[0]['analysis']['signature'], marked[1]['analysis']['signature'])
        rule = dict(marked[0]['analysis']['rule'], groups=['甲组','乙组'], metrics=['Cmax'])
        analysis_agent.revise(marked[0], dict(mode='recalculate',rule=rule), evidence)
        self.assertEqual(marked[0]['mode'], 'review')

    def test_no_overwrite_and_no_eager_scans(self):
        evidence = current(['甲组','2'], ['乙组','9'])
        for change in [dict(role='caption'),dict(role='table'),dict(kind='image'),dict(role='heading'),
                       dict(text='{{Cmax}}'),dict(part='word/header1.xml'),dict(manual=True),
                       dict(source='1'),dict(lockedConflict=True),dict(path=['field','Cmax']),dict(value='人工填写'),
                       dict(analysis={}),dict(derivedCaption=True),dict(figureNote=True)]:
            slot = paragraph() | change
            with self.assertRaises(ValueError):
                narrative.mark(slot, TITLE)
            self.assertFalse(narrative.propose(dict(title=TITLE, blocks=[slot]),evidence))
        self.assertFalse(hasattr(evidence,'derived_groups'))

    def test_generic_auc_does_not_satisfy_a_partly_parsed_interval(self):
        evidence = current(['甲组','3'],['乙组','2'],header='AUC')
        for marker in ('AUCinf','AUC (0-t)','AUC 0–∞','AUC(0-t)','AUC0-t'):
            result = propose(paragraph(f'甲组的{marker}高于乙组。'),evidence)
            self.assertFalse(result['ready'],marker)

    def test_model_can_only_organize_placeholders_and_new_data_recomputes(self):
        evidence = current(['甲组','2'], ['乙组','10'])
        p = paragraph()
        result = propose(p, evidence)
        b = result['changes'][p['id']]
        ch = dict(blocks=[b], flags=[])
        with patch.object(local_model, 'request', return_value={b['id']:'旧结论[[F1]]。'}) as mock:
            analysis_agent.draft(ch, evidence, dict(enabled=True), refreshed=False)
        payload = json.dumps(mock.call_args.args[0], ensure_ascii=False)
        for s in ('甲组','987.65','records.docx','Cmax','低于','0.200'):
            self.assertNotIn(s,payload)
        self.assertEqual(b['value'], result['preview'])
        self.assertTrue(ch['flags'])
        analysis_agent.draft(ch, current(['乙组','8'], ['甲组','24']), None, refreshed=True)
        self.assertIn('高于乙组',b['value'])
        self.assertIn('3.000 倍',b['value'])
