"""Regression checks for the reusable empty TSP template. Synthetic documents only."""
import json
from pathlib import Path
import unittest

from lxml import etree as ET

from longreport import blank_template, docx_engine
from longreport.docx_engine import W
from longreport.tests.test_docx import contents, sample, MAIN, NS, PIC, R, IMAGE_REL


RULES = json.loads((Path(__file__).parents[1]/'pk_rules.json').read_bytes())


def paragraph(text):
    return f'<w:p><w:r><w:t>{text}</w:t></w:r></w:p>'


def table(*rows):
    result = '<w:tbl><w:tblPr><w:tblW w:w="8760" w:type="dxa"/></w:tblPr>'
    for row in rows:
        result += '<w:tr>'+''.join('<w:tc>'+paragraph(c)+'</w:tc>' for c in row)+'</w:tr>'
    return result+'</w:tbl>'


def build(body):
    raw, warnings = blank_template.build(sample(body), RULES)
    root = ET.fromstring(contents(raw)[MAIN])
    return root, ''.join(root.itertext()), warnings


class BlankTemplate(unittest.TestCase):
    def test_no_old_data_even_in_non_visible_parts(self):
        struct = (paragraph('报告标题：旧课题')+paragraph('专题代号：OLD-001')+paragraph('研究机构：模拟机构')
                  +paragraph('签字页')+paragraph('标题：旧课题')+paragraph('姓名：假名')+
                  paragraph('研究完成日期：2026-04-09')+paragraph('委托方：旧公司')+
                  '<w:p><w:ins w:author="OLD"><w:r><w:t>旧修订</w:t></w:r></w:ins>'+PIC+'</w:p>'+
                  '<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>OLD</w:t></w:r></w:p>'+
                  '<w:p><w:r><w:instrText> TOC \\o "1-3"</w:instrText><w:t>旧目录</w:t></w:r></w:p>')
        doc = (f'<w:document {NS}><w:body>{struct}<w:sectPr>'
               '<w:headerReference r:id="r2" w:type="default"/><w:footerReference r:id="r3" w:type="default"/>'
               '<w:pgMar w:left="1120" w:right="980"/></w:sectPr></w:body></w:document>')
        rels = (IMAGE_REL+f'<Relationship Id="r2" Type="{R}/header" Target="header1.xml"/>'
                f'<Relationship Id="r3" Type="{R}/footer" Target="footer1.xml"/>')
        header = f'<w:hdr {NS}>'+paragraph('保密')+paragraph('专题代号：OLD-001')+'</w:hdr>'
        footer = (f'<w:ftr {NS}><w:p><w:fldSimple w:instr="PAGE"><w:r><w:t>9999</w:t></w:r>'
                  '</w:fldSimple></w:p></w:ftr>')
        raw = sample('', {MAIN: doc, 'word/header1.xml':header, 'word/footer1.xml':footer,
                          'docProps/core.xml':'旧项目', 'word/comments.xml':'旧批注',
                          'word/embeddings/secret.bin':b'OLD'}, rels)
        result, _ = blank_template.build(raw,RULES)
        files = contents(result)
        self.assertFalse(any('/media/' in name or 'comments' in name or 'embeddings' in name or
                             'docProps' in name for name in files))
        xml = ''.join(part.decode() for part in files.values())
        for secret in ('旧','假名','OLD','2026-04-09','9999'):
            self.assertNotIn(secret,xml)
        for expected in ('{{专题代号}}','研究机构：模拟机构','保密','姓名：','PAGE','TOC','1120'):
            self.assertIn(expected,xml)
        self.assertEqual(xml.count('{{标题}}'),2)
        self.assertEqual(xml.count('{{专题代号}}'),2)
        self.assertTrue(docx_engine.scan(result)['chapters'])

    def test_summary_and_excluded_sections(self):
        root, text, warnings = build(paragraph('1.试验日程')+paragraph('旧日期')+
                                     paragraph('2. 定义与缩写')+paragraph('批号：旧')+
                                     paragraph('3.1 研究目的')+paragraph('旧目的')+
                                     paragraph('3.2 信息总结表')+
                                     table(('项目','内容'),('受试物','旧'),('分析方法','旧'),('内标','旧'),
                                           ('标曲范围','旧'),('种属/品系','旧'),('GLP/Non-GLP','旧'))+
                                     paragraph('5.结果和讨论')+paragraph('旧数据')+
                                     paragraph('6.结论')+paragraph('批号：旧')+
                                     paragraph('7.参考文献')+paragraph('旧引用'))
        self.assertNotIn('旧',text)
        self.assertNotIn('{{批号}}',text)
        for expected in ('试验日程','研究目的','种类/品系','化合物名称','GLP/Non-GLP'):
            self.assertEqual(text.count('{{'+expected+'}}'),1)
        self.assertIn('蛋白沉淀、采用液相质谱联用技术[1]',text)
        self.assertNotIn('{{内标}}',text)
        self.assertIn('内标',text)
        marker = root.find('.//'+W+'tbl').getnext()
        self.assertEqual(''.join(marker.itertext()),'此处为分析部分')
        self.assertEqual(marker.find('.//'+W+'color').get(W+'val'),'FF0000')
        self.assertEqual(warnings,[])

    def test_design_tables_and_annexes(self):
        body = (paragraph('4.试验设计')+paragraph('表1 动物信息表')+paragraph('旧饲养摘要')+
                table(('编号','旧'),('体重','旧'),('饲料批号','旧'))+
                paragraph('表2 给药信息')+table(('组别','给药途径','给药剂量'),('第1组','旧','旧'))+
                paragraph('表3 溶媒信息')+table(('溶媒','旧'))+
                paragraph('表4 制剂状态')+table(('批号','旧'))+
                paragraph('表5 受试物信息')+table(('批号','旧'))+
                paragraph('表6 药代动力学样品采集')+table(('样品类型','旧'))+paragraph('8.附录'))
        for letter in 'ABCDEFGH':
            body += paragraph('附录 '+letter)+paragraph('旧项目附件')+table(('旧','旧'))+f'<w:p>{PIC}</w:p>'
        root, text, _ = build(body)
        self.assertNotIn('旧',text)
        self.assertNotIn('{{溶媒}}',text)
        self.assertEqual(text.count('{{批号}}'),1)
        self.assertEqual(len(list(root.iter(W+'tbl'))),6)
        for key in ('进食饮水','动物编号','体重','饲料','表2.第1组.给药剂量','表2.第1组.给药途径','表6.样品类型'):
            self.assertIn('{{'+key+'}}',text)
        paras=[''.join(p.itertext()) for p in root.iter(W+'p')]
        self.assertEqual([x for x in paras if x.startswith('{{附录')],
                         ['{{附录'+k+'}}' for k in ('A1','A2','A3',*'BCDEFGH')])

    def test_no_unclassified_text_in_fallback(self):
        _,text,warnings = build(paragraph('旧项目-A234')+paragraph('旧项目-34')+table(('未知内容','旧值')))
        self.assertNotIn('旧',text)
        self.assertEqual(len(warnings),2)

    def test_toc_cache_does_not_create_slots(self):
        body = (paragraph('目录')+'<w:p><w:r><w:fldChar w:fldCharType="begin"/>'
                '<w:instrText> TOC \\o "1-3" </w:instrText><w:fldChar w:fldCharType="separate"/></w:r></w:p>'+
                paragraph('附录 G 分析证书 99')+paragraph('3.1 研究目的')+
                '<w:p><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>'+
                paragraph('1. 试验日程')+paragraph('旧日期')+paragraph('附录 G 分析证书')+paragraph('旧图'))
        _,text,_ = build(body)
        self.assertNotIn('99',text)
        self.assertNotIn('研究目的',text)
        self.assertLess(text.index('{{试验日程}}'),text.index('{{附录G}}'))
        self.assertEqual(text.count('{{附录G}}'),1)

    def test_numeric_group_labels_are_not_subject_identifiers(self):
        _,text,_ = build(paragraph('4.试验设计')+paragraph('表2 给药信息')+
                         table(('组别','给药途径','给药剂量'),('1','旧','旧'),
                               ('G2','旧','旧'),('旧项目-91','旧','旧')))
        self.assertIn('{{表2.1.给药剂量}}',text)
        self.assertIn('{{表2.G2.给药途径}}',text)
        self.assertNotIn('旧',text)
