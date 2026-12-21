"""Synthetic tests of editable table 2 row expansion before field lookup."""
from pathlib import Path
import json
import unittest

from lxml import etree as ET

from longreport import blank_template, pk_groups, pk_values
from longreport.docx_engine import W, MAIN
from longreport.tests.test_blank_template import paragraph, table
from longreport.tests.test_docx import contents, sample
from longreport.tests.test_pk_values import parsed, table as source_table, excel, PLAN, STUDY


RULES = json.loads((Path(__file__).parents[1]/'pk_rules.json').read_bytes())
HEADER = ('组别','给药方式','剂量')


def master(*groups, header=HEADER):
    rows = [[g]+['旧']*(len(header)-1) for g in groups]
    raw = sample(paragraph('4.试验设计')+paragraph('表2 给药信息')+table(header,*rows))
    return ET.fromstring(contents(blank_template.build(raw,RULES)[0])[MAIN])


def data(*groups):
    return parsed(**{PLAN:source_table(HEADER,*[(g,g+'方式',g+'数值') for g in groups])})


def labels(root):
    return [[ ''.join(c.itertext()) for c in tr.findall(W+'tc')]
            for tr in root.iter(W+'tr')][1:]


class PKGroups(unittest.TestCase):
    def test_preserve_matching_rows_and_add_missing(self):
        root = master('G1','G2','G4')
        docs = data('G2','G3','G1')
        self.assertEqual(pk_groups.align(root,RULES,docs),(True,{}))
        rows = labels(root)
        self.assertEqual([row[0] for row in rows], ['G1','G2','G3'])
        self.assertEqual(rows[-1], ['G3','{{表2.G3.给药方式}}','{{表2.G3.剂量}}'])
        self.assertEqual(pk_groups.align(root,RULES,docs),(False,{}))
        values,_,issues = pk_values.resolve(RULES,[v[2:-2] for row in rows for v in row[1:]],docs)
        self.assertFalse(issues)
        self.assertEqual(values['表2.G3.剂量'],'G3数值')

    def test_two_columns_keyed_by_row_and_column(self):
        root = master('G1',header=('组别','剂量'))
        self.assertEqual(pk_groups.align(root,RULES,data('G2')),(True,{}))
        self.assertEqual(labels(root),[['G2','{{表2.G2.剂量}}']])

    def test_ambiguous_or_wrong_project_does_not_mutate(self):
        conflict = parsed(**{STUDY:excel(('Title','A-1')), PLAN:source_table(HEADER,('G1','甲','乙'),heading='专题代号：B-2')})
        for docs in (conflict,data('G2','G2'),data('G1','1'),data('非组号')):
            root = master('G1','G3')
            before = ET.tostring(root)
            changed, issues = pk_groups.align(root,RULES,docs)
            self.assertFalse(changed)
            self.assertTrue(issues)
            self.assertEqual(ET.tostring(root),before)

    def test_keep_nonrepeating_payload_or_unrelated_table(self):
        root = master('G1','G2')
        list(root.iter(W+'tr'))[-1].find('.//'+W+'t').text='说明'
        self.assertFalse(pk_groups.align(root,RULES,data('G1'))[0])
        root = ET.fromstring(contents(sample(table(('项目','内容'),('标题','{{标题}}'))))[MAIN])
        self.assertEqual(pk_groups.align(root,RULES,data('G1')),(False,{}))

    def test_sparse_group_numbers_and_duplicate_sources(self):
        root = master('G1')
        src = excel(HEADER,('第3组','方式3','数值3'),('第8组','方式8','数值8'))
        docs = parsed(**{'方案/试验方案.xlsx':src})
        self.assertEqual(pk_groups.align(root,RULES,docs),(True,{}))
        self.assertEqual([r[0] for r in labels(root)],['第3组','第8组'])
        docs.update(data('G9'))
        changed,issues = pk_groups.align(root,RULES,docs)
        self.assertFalse(changed)
        self.assertTrue(issues)
        self.assertEqual([r[0] for r in labels(root)],['第3组','第8组'])

    def test_clone_row_style_and_skip_merged_cells(self):
        root = master('G1')
        cell = list(root.iter(W+'tr'))[-1].find(W+'tc')
        props = ET.SubElement(cell,W+'tcPr')
        color = ET.SubElement(props,W+'shd')
        color.set(W+'fill','EEEEEE')
        self.assertEqual(pk_groups.align(root,RULES,data('G1','G2')),(True,{}))
        self.assertEqual([node.get(W+'fill') for node in root.iter(W+'shd')],['EEEEEE']*2)
        ET.SubElement(props,W+'vMerge')
        before = ET.tostring(root)
        changed,issues = pk_groups.align(root,RULES,data('G1','G2','G3'))
        self.assertFalse(changed)
        self.assertTrue(issues)
        self.assertEqual(ET.tostring(root),before)
