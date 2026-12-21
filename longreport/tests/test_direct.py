"""One DOCX, separate PK rules, folder inputs and an unapproved Word file."""
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from longreport import direct
from longreport.tests.test_workflow import word
from longreport.tests.test_pk_values import excel
from longreport.tests.test_pk_values import table as source_table
from longreport.tests.test_blank_template import paragraph, table
from longreport.tests.test_docx import MAIN, sample
from longreport.tests.test_pk_assets import pdf


def reference():
    body = (paragraph('标题：旧研究') + paragraph('专题代号：OLD-100') +
            paragraph('研究机构：固定机构') + paragraph('委托方：旧项目') +
            paragraph('签字页') + paragraph('标题：旧研究') + paragraph('姓名：旧人名') +
            paragraph('1.试验日程') + paragraph('旧日期') +
            paragraph('3.1 研究目的') + paragraph('旧目的') +
            paragraph('3.2 信息总结表') +
            table(('项目','内容'),('受试物','旧物质'),('内标','旧值'),
                  ('批号','旧批号'),('分析方法','旧方法'),('GLP/Non-GLP','GLP')) +
            paragraph('5.结果和讨论') + paragraph('旧分析'))
    return sample(body)


def project(code='SIM-123'):
    return {'Provantis/BW-ind.xlsx':excel(('Title',code),('For Study','报告模拟项目')),
            '无关/BW-ind.xlsx':excel(('Title','OTHER')),
            '方案/试验方案.docx':word('计划的试验日期：原日期','目的：本次目的','受试物：模拟物',
                                   '批号：B-8','试验指导：本试验是非GLP试验'),
            '方案/试验方案变更1.docx':word('试验日期：变更日期')}


def xml(data):
    with ZipFile(BytesIO(data)) as book:
        return book.read(MAIN).decode()


class DirectPK(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.master = direct.create(self.root,'PK 报告',reference())
        self.tid = self.master['id']

    def test_template_persists_two_projects_separate_no_approval(self):
        self.assertEqual(direct.catalog(self.root)[0]['id'],self.tid)
        blank = direct.download(self.root,self.tid,'template')
        self.assertIn('{{专题代号}}',xml(blank))
        self.assertNotIn('旧',xml(blank))
        for code in ('P1','P2'):
            job = direct.generate(self.root,self.tid,project(code))
            result = xml(direct.download(self.root,job['id'],'export'))
            self.assertNotIn('{{',result)
            for s in ('旧', 'OTHER', '原日期'):
                self.assertNotIn(s,result)
            self.assertEqual(result.count('报告模拟项目'),2)
            for s in (code,'本次目的','模拟物','B-8','Non-GLP','变更日期','固定机构','FF0000'):
                self.assertIn(s,result)
            self.assertFalse(job['issues'])
            self.assertIn('试验方案变更',job['sources']['试验日程'])
        self.assertEqual(blank,direct.download(self.root,self.tid,'template'))

    def test_conflicts_and_absent_files_are_local(self):
        docs = project()
        docs['Provantis/BW-ind2.xlsx'] = docs['Provantis/BW-ind.xlsx']
        docs.pop('方案/试验方案.docx')
        with patch('longreport.local_model.request', side_effect=AssertionError):
            job = direct.generate(self.root,self.tid,docs,
                                  dict(enabled=True,base_url='https://api.deepseek.com'))
        self.assertIn('批号',job['issues'])
        self.assertIn('专题代号',job['issues'])
        self.assertNotIn('内标',job['issues'])
        text = xml(direct.download(self.root,job['id'],'export'))
        self.assertNotIn('SIM-123',text)
        self.assertNotIn('旧研究',text)

    def test_location_validation_and_rule_edit(self):
        for path in ('../private.xlsx','D:/data.pdf','root//资料.docx','root\\1.xlsx'):
            with self.assertRaises(ValueError):
                direct.validate_path(path)
        with self.assertRaises(ValueError):
            direct.download(self.root,'../bad','template')
        mapping = next(self.root.rglob('mapping.json'))
        rules = json.loads(mapping.read_bytes())
        rules['fields']['批号']['aliases'] = ['项目批号']
        mapping.write_text(json.dumps(rules), encoding='utf8')
        job = direct.generate(self.root,self.tid,project())
        self.assertIn('批号',job['issues'])
        self.assertNotIn('B-8',xml(direct.download(self.root,job['id'],'export')))

    def test_duplicate_formats_and_unreadable_amendment(self):
        files = {**project(),'方案/试验方案.pdf':pdf(70),'方案/试验方案变更1.pdf':pdf(80)}
        result = direct.generate(self.root,self.tid,files)
        self.assertFalse(result['unreadable'] or result['issues'])
        files.pop('方案/试验方案变更1.docx')
        result = direct.generate(self.root,self.tid,files)
        self.assertIn('研究目的',result['issues'])
        self.assertNotIn('原日期',xml(direct.download(self.root,result['id'],'export')))

    def test_material_sections_and_coa_roles_are_distinct(self):
        files = project()
        files['方案/试验方案.docx'] = word('受试物信息','受试物名称：新','对照品信息','批号：错误来源')
        result = direct.generate(self.root,self.tid,files)
        self.assertIn('批号',result['issues'])
        self.assertNotIn('错误来源',xml(direct.download(self.root,result['id'],'export')))
        master = direct.create(self.root,'证书',word('附录 G 分析证书'))
        files = {'方案/受试物试验方案.pdf':pdf(90),'CoA/对照品.pdf':pdf(42)}
        job = direct.generate(self.root,master['id'],files)
        self.assertNotIn('试验方案',job['sources']['附录G'])
        self.assertIn('附录G',job['issues'])

    def test_new_group_in_source_reaches_final_docx(self):
        header = ('组别','给药途径','给药剂量')
        ref = sample(paragraph('4.试验设计')+paragraph('表2 给药信息')+
                     table(header,('G1','旧文字','旧值'),('G3','旧文字','旧值')))
        tid = direct.create(self.root,'新增组',ref)['id']
        files = {'方案/试验方案.docx':source_table(header,('G2','乙','第二档'),('G1','甲','第一档'))}
        job = direct.generate(self.root,tid,files)
        text = xml(direct.download(self.root,job['id'],'export'))
        self.assertIn('第二档',text)
        self.assertNotIn('G3',text)
        self.assertFalse(job['issues'])

    def test_foreign_protocol_excluded_from_text_and_pdf_appendix(self):
        master = direct.create(self.root,'方案核对',word('标题：旧标题','3.1 研究目的','旧目的',
                                                      '附录 H 试验方案及方案变更'))
        files = project()
        files['方案/试验方案.docx'] = word('专题代号：OTHER','目的：错误引用')
        files['方案/试验方案.pdf'] = pdf(70)
        files['方案/试验方案变更1.pdf'] = pdf(80)
        result = direct.generate(self.root,master['id'],files)
        self.assertIn('研究目的',result['issues'])
        self.assertNotIn('附录H',result['sources'])
        self.assertIn('专题代号',result['issues']['附录H'])
        with ZipFile(BytesIO(direct.download(self.root,result['id'],'export'))) as archive:
            self.assertFalse(any(n.startswith('word/media/') for n in archive.namelist()))
            self.assertIn('报告模拟项目',archive.read(MAIN).decode())

    @patch('longreport.ocr.recognize',return_value='合格证编号：DEMO-101')
    def test_only_printed_certificate_needs_ocr(self, read):
        ref = word('动物编号：OLD', '附录 G 分析证书')
        master = direct.create(self.root,'证书',ref)
        files = {'动物扫描件/质量合格证.pdf':pdf(90), 'CoA/对照品.pdf':pdf(60,55)}
        result = direct.generate(self.root,master['id'],files,ocr_options={'enabled':True})
        self.assertIn('DEMO-101',xml(direct.download(self.root,result['id'],'export')))
        self.assertIn('OCR',result['sources']['动物编号'])
        read.assert_called_once()
        read.side_effect = ValueError('识别失败')
        job = direct.generate(self.root,master['id'],files,ocr_options={'enabled':True})
        self.assertIn('动物编号',job['issues'])
        self.assertNotIn('OLD',xml(direct.download(self.root,job['id'],'export')))

    def test_bundle_cannot_mix_or_truncate_files(self):
        rows = [{'path':'方案/试验方案.docx','size':3}]
        header = json.dumps(rows).encode()
        load = direct.read_bundle
        self.assertEqual(load(BytesIO(header+b'123'),len(header)+3,len(header)),{rows[0]['path']:b'123'})
        with self.assertRaises(ValueError):
            load(BytesIO(header+b'12'),len(header)+3,len(header))
        duplicate = json.dumps(rows*2).encode()
        with self.assertRaises(ValueError):
            load(BytesIO(duplicate+b'123456'),len(duplicate)+6,len(duplicate))
