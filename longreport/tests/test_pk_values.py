"""Only synthetic, in-memory TSP inputs. Outgoing model requests are mocked."""
from hashlib import sha256
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from longreport import workflow
from longreport.pk_values import resolve
from longreport.tests.test_docx import sample
from longreport.tests.test_sources import spreadsheet
from longreport.tests.test_workflow import word


RULES = json.loads((Path(__file__).parents[1] / 'pk_rules.json').read_bytes())
STUDY = '模拟项目/Provantis/BW-ind.xlsx'
PLAN = '模拟项目/方案/试验方案.docx'
AMEND = '模拟项目/方案/试验方案变更.docx'


def parsed(**files):
    return {path:workflow.parse_source(path.rsplit('/',1)[-1], raw, sha256(raw).hexdigest())['items']
            for path,raw in files.items()}


def excel(*rows):
    return spreadsheet(''.join('<row>' + ''.join(
        f'<c r="{chr(65+c)}{r}" t="str"><v>{value}</v></c>' for c,value in enumerate(row)
    ) + '</row>' for r,row in enumerate(rows,1)))


def table(*rows, heading=''):
    def p(value):
        return f'<w:p><w:r><w:t>{value}</w:t></w:r></w:p>'
    return sample(p(heading) + '<w:tbl>' + ''.join(
        '<w:tr>' + ''.join('<w:tc>' + p(cell) + '</w:tc>' for cell in row) + '</w:tr>'
        for row in rows) + '</w:tbl>')


class PKValuesTests(unittest.TestCase):
    def test_direct_fields_and_file_roles(self):
        docs = parsed(**{STUDY:excel(['Title','TEST-1'],['For Study','模拟标题']),
                         '模拟项目/其他/BW-ind.xlsx':excel(['Title','无关']),
                         '模拟项目/Provantis/BW.xlsx':excel(['体重','原始记录']),
                         '模拟项目/动物扫描件/质量合格证.docx':word('证书编号：QC-101')})
        values, sources, issues = resolve(RULES, ['标题','专题代号','体重','动物编号'], docs)
        self.assertFalse(issues)
        self.assertEqual(values, dict(标题='模拟标题', 专题代号='TEST-1', 体重='原始记录', 动物编号='QC-101'))
        self.assertIn(STUDY + ' · Results!A2:B2', sources['标题'])

    def test_alternate_export_layouts(self):
        for rows in [
            [['Title: TEST-2'], ['For Study：模拟标题']],
            [['Title'], ['TEST-2'], ['For Study'], ['模拟标题']],
            [['Title', 'For Study'], ['TEST-2', '模拟标题']],
            [['For Study', 'Title'], ['模拟标题', 'TEST-2']],
        ]:
            with self.subTest(rows=rows):
                result, _, issues = resolve(RULES,['标题','专题代号'],parsed(**{STUDY:excel(*rows)}))
                self.assertEqual(result, {'标题':'模拟标题','专题代号':'TEST-2'})
                self.assertFalse(issues)

    def test_no_review_for_intentional_blanks_or_fixed_sections(self):
        fields = ['研究完成日期','委托方','研究机构','姓名','内标','定量下限','标曲范围','药代动力学分析',
                  '结果和讨论','结论','参考文献','表3.一.二','表4.一','分析方法']
        values, sources, issues = resolve(RULES,fields,{})
        self.assertFalse(issues or sources)
        self.assertEqual(values.pop('分析方法'), RULES['fields']['分析方法']['text'])
        self.assertFalse(any(values.values()))

    def test_amendment_field_priority_and_duplicate_file_formats(self):
        docs = parsed(**{PLAN:word('目的：模拟目标','计划的实验日期：原日期','批号：T-1'),
                         AMEND:word('试验日期：原日期变更为新日期'),
                         '模拟项目/方案/试验方案草稿.docx':word('批号：草稿')})
        docs[PLAN[:-4] + 'pdf'] = docs[PLAN]
        docs[AMEND[:-4] + 'pdf'] = docs[AMEND]
        values, sources, issues = resolve(RULES,['试验日程','研究目的','批号'],docs)
        self.assertFalse(issues)
        self.assertEqual(values, {'试验日程':'新日期','研究目的':'模拟目标','批号':'T-1'})
        self.assertIn(AMEND, sources['试验日程'])
        self.assertIn(PLAN, sources['研究目的'])

    def test_change_table_and_duplicate_ambiguity(self):
        docs = parsed(**{PLAN:word('目的：初稿','计划的实验日期：原日期'),
                         AMEND:table(['项目','变更前','变更后'],['目的','初稿','新内容'])})
        self.assertEqual(resolve(RULES,['研究目的'], docs)[0]['研究目的'], '新内容')
        docs.update(parsed(**{'模拟项目/方案/试验方案变更二.docx':word('目的：第二次更新')}))
        values, _, issues = resolve(RULES,['研究目的','试验日程'],docs)
        self.assertEqual(values, {'研究目的':'','试验日程':'原日期'})
        self.assertIn('研究目的',issues)

    def test_sections_synonyms_and_glp(self):
        docs = parsed(**{PLAN:word('批号：其他','4. 受试物信息','名称字段：测试','受试物：A',
                                   '批号：模拟批号','含量：原值','试验指导：本试验是非GLP试验',
                                   '2.3 目的','模拟目的')})
        keys = ['化合物名称','待测物','批号','表5.含量','GLP/Non-GLP','研究目的']
        values, _, issues = resolve(RULES, keys, docs)
        self.assertFalse(issues)
        self.assertEqual(list(values.values()),['A','A','模拟批号','原值','Non-GLP','模拟目的'])

    def test_multiple_protocols_or_unresolvable_ledger(self):
        docs = parsed(**{PLAN:word('批号：原值'),'模拟项目/方案/试验方案A.docx':word('批号：原值'),
                         '模拟项目/台账.xlsx':excel(['饲料批号','历史批号'])})
        result, _, issues = resolve(RULES,['批号','饲料'],docs)
        self.assertEqual(result,{'批号':'','饲料':''})
        self.assertIn('日历',issues['饲料'])
        self.assertIn('多份',issues['批号'])

    def test_calendar_and_ledger_require_unique_date_match(self):
        calendar = '日历/日历.docx'
        ledger = '台账/台账.xlsx'
        docs = parsed(**{calendar:word('实际试验日期：2026年4月5日'),
                         ledger:excel(['日期','饲料批号','垫料批号'],['2026-04-04','早','早'],
                                      ['2026-04-05','F-1','B-1'])})
        values, sources, issues = resolve(RULES,['饲料','表1.垫料'],docs)
        self.assertEqual(values, {'饲料':'F-1','表1.垫料':'B-1'})
        self.assertFalse(issues)
        self.assertIn(calendar, sources['饲料'])
        self.assertIn(ledger, sources['饲料'])
        docs.update(parsed(**{ledger:excel(['日期','饲料批号'],['2026-04-05','冲突1'],['2026-04-05','冲突2'])}))
        self.assertEqual(resolve(RULES,['饲料'],docs)[0]['饲料'],'')

    def test_numbered_amendments_in_reverse_and_unreadable_file(self):
        docs = parsed(**{PLAN:word('目的：基础','试验日期：原日期'),
                         '方案/试验方案变更10.docx':word('目的：最新'),
                         '方案/试验方案变更2.docx':word('目的：早期','试验日期由旧日期变更为：新日期')})
        keys = ['研究目的','试验日程']
        self.assertEqual(resolve(RULES,keys,docs)[0], {'研究目的':'最新','试验日程':'新日期'})
        docs['方案/试验方案变更11.pdf'] = []
        self.assertEqual(resolve(RULES,keys,docs)[0], {'研究目的':'','试验日程':''})

    def test_group_counts_kept_in_source_order(self):
        docs = parsed(**{PLAN:table(['组别','雄性（只）','雌性（只）'],['第1组','1','2'],['第2组','3','4'])})
        self.assertEqual(resolve(RULES,['每组动物数量'],docs)[0]['每组动物数量'],'第1组：1雄/2雌；第2组：3雄/4雌')

    def test_unrelated_project_blocked(self):
        docs = parsed(**{STUDY:excel(['Title','TEST-1']),PLAN:word('专题代号：TEST-2','目的：另一个项目')})
        values, _, issues = resolve(RULES,['研究目的'],docs)
        self.assertEqual(values['研究目的'],'')
        self.assertIn('专题代号',issues['研究目的'])

    def test_contradictory_study_ids_without_provantis_and_wrong_section(self):
        docs = parsed(**{PLAN:word('专题代号：A','目的：一个项目'),
                         AMEND:word('专题代号：B','目的：其他项目')})
        self.assertEqual(resolve(RULES,['研究目的'],docs)[0]['研究目的'],'')
        docs = parsed(**{PLAN:word('溶媒信息','批号：其他材料')})
        self.assertIn('批号',resolve(RULES,['批号'],docs)[2])

    def test_table_key_and_group_summary(self):
        docs = parsed(**{PLAN:table(['组别','给药途径','剂量'],['G2','方式B','原值2'],['G1','方式A','原值1'],
                                    heading='给药信息')})
        keys = ['给药剂量','表2.G1.剂量','表2.G3.剂量']
        values, _, issues = resolve(RULES,keys,docs)
        self.assertEqual(values['给药剂量'],'方式B，G2：原值2；方式A，G1：原值1')
        self.assertEqual(values['表2.G1.剂量'],'原值1')
        self.assertEqual(list(issues),['表2.G3.剂量'])

    @patch('longreport.pk_values.local_model.request')
    def test_semantic_labels_once_only_local_and_value_from_file(self, request):
        docs = parsed(**{PLAN:word('样品的采集和处理','样本类型：模拟值')})
        for url in ('https://api.deepseek.com', 'https://api.deepseek.com/v1'):
            _, _, issues = resolve(RULES,['分析基质'],docs,dict(enabled=True,base_url=url))
            self.assertIn('分析基质',issues)
        request.assert_not_called()
        llm = dict(enabled=True,base_url='http://127.0.0.1/v1')
        request.return_value = {'t0':'c0','t1':'unlisted'}
        values, sources, issues = resolve(RULES,['分析基质','表2.其他'],docs,llm)
        request.assert_called_once()
        self.assertNotIn('模拟值',str(request.call_args.args[0]))
        self.assertEqual(values['分析基质'],'模拟值')
        self.assertIn('内网模型', sources['分析基质'])
        self.assertIn('表2.其他',issues)
        request.side_effect = TimeoutError()
        self.assertTrue(resolve(RULES,['分析基质'],docs,llm)[2])
