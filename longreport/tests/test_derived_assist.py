"""The assisted chapter path must never turn a suggestion into an approval."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import derived, derived_assist, docx_engine, local_model, sources, workflow as flow
from longreport.tests.test_docx import image
from longreport.tests.test_figure_rules import final, slides
from longreport.tests.test_layout import fixture
from longreport.tests.test_template_alignment import section, table
from longreport.tests.test_template_library import doc
from longreport.tests.test_workflow import word


class Assistance(unittest.TestCase):
    def setUp(self):
        root=Path(__file__).resolve().parents[2]/'runtime'
        root.mkdir(exist_ok=True)
        folder=TemporaryDirectory(dir=root)
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/'assisted.db'
        flow.initialize(self.path)
        self.db=flow.connect(self.path)
        self.addCleanup(lambda:self.db.close())

    def start(self, base, inputs):
        with self.db:
            req=dict(lab='MS',name='新项目',topic='派生测试',file='base.docx')
            self.j=derived.start(self.db,req,base)['id']
        for name,content in inputs.items():
            with self.db:
                flow.add_source(self.db,self.j,name,content)
        with self.db:
            derived.save_plan(self.db,self.j,derived.plan(self.db,self.j)|dict(confirmed=True))
        with self.db:
            self.ch=flow.generate(self.db,self.j,1)

    def ask(self, **kwargs):
        with self.db:
            return derived_assist.assist(self.db,self.j,1,dict(seq=self.ch['seq'])|kwargs,dict(enabled=True))

    def apply(self,data,**extra):
        selection=[r['id'] for r in data['rows']]
        self.ch=self.ask(**(dict(stamp=data['stamp'],selection=selection)|extra))

    def save(self,*patches,approve=True):
        with self.db:
            self.ch=flow.save(self.db,self.j,1,dict(seq=self.ch['seq'],patches=list(patches),approve=approve))

    def test_preview_and_rule_candidates_are_revision_bound_and_server_owned(self):
        self.start(doc(section('登记','项目编号：OLD','项目名称：OLD')),
                   {'a.docx':word('Study ID: MS-X','Study Title: Example')})
        old=self.ask()
        self.assertEqual([r['kind'] for r in old['rows']],['field','field'])
        self.assertNotIn('changes', str(old))
        self.assertNotIn('OLD',str(self.ch))
        self.assertEqual(self.ch['seq'],flow.chapter(self.db,self.j,1)['seq'])
        more=self.ask()
        with self.assertRaisesRegex(ValueError,'失效'):
            self.apply(old)
        with self.assertRaisesRegex(ValueError,'说明'):
            self.apply(more,reuse=True)
        self.db.close()
        self.db=flow.connect(self.path)
        self.apply(more,reuse=True,reason='复核',value='伪造值',source='伪造来源')
        self.assertEqual(self.ch['state'],'draft')
        self.assertTrue(self.ch['blocks'][1]['value'].endswith('MS-X'))
        self.assertFalse(self.db.execute('SELECT 1 FROM mapping_cases').fetchone())
        self.save()
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM mapping_cases').fetchone()[0],2)
        self.assertFalse(self.db.execute('SELECT 1 FROM mapping_versions').fetchone())
        with self.assertRaises(ValueError):
            self.ask()

    def test_ordinary_template_and_stale_upload_are_excluded(self):
        self.start(doc(section('登记','项目编号：旧')),{'a.docx':word('Study ID: MS-X')})
        current=self.ask()
        with self.db:
            flow.add_source(self.db,self.j,'b.docx',word('Study ID: MS-Y'))
        with self.assertRaises(ValueError):
            self.apply(current)
        with self.db:
            self.ch=flow.generate(self.db,self.j,1)
        new=self.ask()
        self.assertFalse(new['rows'][0]['ready'])
        with self.assertRaises(ValueError):
            self.apply(new)
        with self.db:
            self.j=flow.create(self.db,'普通','MS','base.docx',doc(section('登记','项目编号：旧')))['id']
            flow.add_source(self.db,self.j,'new.docx',word('Study ID: MS-X'))
        with self.db:
            self.ch=flow.generate(self.db,self.j,1)
        with self.assertRaises(ValueError):
            self.ask()

    def test_optional_model_once_does_not_choose_in_place_of_user(self):
        self.start(doc(section('登记','委托单位：旧')),{'a.docx':word('Sponsor: NEW')})
        with patch.object(local_model,'request',return_value={'1':'1'}) as model:
            self.assertFalse(self.ask()['rows'])
            preview=self.ask(model=True)
            self.assertTrue(preview['rows'][0]['ready'])
            self.assertNotIn('NEW',str(model.call_args))
            self.apply(preview)
            self.assertEqual(model.call_count,1)
        self.assertTrue(self.ch['blocks'][1]['value'].endswith('NEW'))

    def test_title_not_page_order_and_no_history_in_the_proposal(self):
        self.start(final(image(20),caption='图 2 归档记录',note='Note: OLD'),
                   {'a.pptx':slides(40,'图 1 归档记录'),'b.pptx':slides(60,'图 2 归档记录','Note: NEW')})
        self.assertNotIn('归档记录',str(self.ch))
        preview=self.ask()
        self.assertNotIn('OLD',str(preview))
        self.assertIn('b.pptx',preview['rows'][0]['origin'])
        self.apply(preview)
        pic,cap,note=self.ch['blocks'][-3:]
        self.assertEqual({pic['source'],cap['source'],note['source']},{preview['rows'][0]['source']})
        self.assertEqual(note['value'],'Note: NEW')
        self.save()
        with self.db:
            out=flow.export(self.db,self.j,False)
        self.assertEqual(docx_engine.read_image(out,pic['id']),image(60))
        with self.db:
            flow.add_source(self.db,self.j,'third.pptx',slides(70,'图 2 归档记录'))
        with self.db:
            self.ch=flow.generate(self.db,self.j,1)
        self.assertTrue(all(b['mode']=='missing' and not b['source'] for b in self.ch['blocks'][1:]))
        self.assertFalse(self.ask()['rows'][0]['ready'])

    def test_missing_note_reused_image_and_mismatched_title_block(self):
        for source in (slides(50,'图 1 场地统计'),slides(60,'图 1 场地统计',''),slides(90,'图 1 其他项目')):
            self.start(final(image(50)),{'x.pptx':source})
            preview=self.ask()
            self.assertFalse(preview['rows'][0]['ready'])
            with self.assertRaises(ValueError):
                self.apply(preview)

    def test_manual_change_cannot_keep_former_title_or_note(self):
        self.start(final(image(50)),{'x.pptx':slides(60,'图 1 场地统计'),'y.pptx':slides(90,'图 2 其他条目')})
        self.apply(self.ask())
        pic=self.ch['blocks'][1]
        other=flow.search(flow.index(self.db,self.j),'image','y.pptx',0)['items'][0]
        self.save(dict(id=pic['id'],mode='edit',source=other['id'],reason='确认替换'),approve=False)
        self.assertTrue(all(b['mode']=='missing' and not b['value'] for b in self.ch['blocks'][-2:]))
        with self.assertRaisesRegex(ValueError,'缺项'):
            self.save()

    def test_pdf_only_renders_when_exported(self):
        page=fixture(body='Figure 7 Archive',image_x=60)
        with patch.object(sources,'_page_png',wraps=sources._page_png) as render:
            self.start(final(image(50),'Figure 7 Archive',''),{'p.pdf':page})
            self.apply(self.ask())
            self.save()
            render.assert_not_called()
            with self.db:
                flow.export(self.db,self.j,False)
            self.assertEqual(render.call_count,1)

    def test_table_aligns_both_axes_and_refuses_edited_row_key(self):
        base=doc(section('统计表')+table(['Group','Left','Right'],['A','998','997'],['B','996','995']))
        current=doc(table(['Group','Right','Left'],['B','4','3'],['A','2','1']))
        self.start(base,{'data.docx':current})
        p=self.ask()
        self.assertTrue(p['rows'][0]['ready'])
        self.apply(p)
        cells=self.ch['blocks'][1:]
        self.assertEqual([b['value'] for b in cells],['Group','Left','Right','A','1','2','B','3','4'])
        self.assertIn('第 3 行',cells[4]['evidence']['location'])
        with self.assertRaisesRegex(ValueError,'组别'):
            self.save(dict(id=cells[3]['id'],mode='edit',value='C',reason='改名'))
        self.save()

    def test_changing_unit_alone_requires_review_of_the_value(self):
        base=doc(section('参数')+table(['Group','Cmax','Unit'],['A','19','ng/mL']))
        self.start(base,{'data.docx':doc(table(['Group','Cmax','Unit'],['A','40','ng/mL']))})
        self.apply(self.ask())
        unit=self.ch['blocks'][-1]
        for mode in ('edit','blank'):
            with self.assertRaisesRegex(ValueError,'单位'):
                self.save(dict(id=unit['id'],mode=mode,value='mg/mL',reason='换单位'))

    def test_table_and_narrative_need_independent_confirmation(self):
        base=doc(section('结果分析','甲组均值高于乙组，约为乙组的 2.000 倍。')+
                 table(['组别','均值'],['甲组','90'],['乙组','45']))
        current=doc(table(['组别','均值'],['乙组','24'],['甲组','11']))
        self.start(base,{'measured.docx':current})
        p=self.ask()
        self.assertEqual({r['kind'] for r in p['rows']},{'analysis','table'})
        self.apply(p)
        b=self.ch['blocks'][1]
        self.assertEqual(b['mode'],'review')
        self.assertIn('低于',b['value'])
        self.assertIn('0.458 倍',b['value'])
        with self.assertRaisesRegex(ValueError,'待确认'):
            self.save()
        confirm=dict(id=b['id'],mode='confirm',value=b['value'])
        with self.assertRaisesRegex(ValueError,'发布'):
            self.save(confirm|dict(publish=True))
        with self.assertRaisesRegex(ValueError,'不一致'):
            self.save(confirm,dict(id=self.ch['blocks'][5]['id'],mode='edit',value='100',reason='改值'))
        self.save(confirm)

    def test_conflict_requires_resolution_and_protected_analysis_needs_direct_evidence(self):
        self.start(doc(section('结果分析','甲组均值高于乙组。','甲组均值显著高于乙组。')),
                   {'a.docx':doc(table(['组别','均值'],['甲组','1'],['乙组','3'])),
                    'b.docx':doc(table(['组别','均值'],['甲组','5'],['乙组','7']))})
        self.assertFalse(any(r['ready'] for r in self.ask()['rows']))
        a,b=self.ch['blocks'][1:]
        with self.assertRaisesRegex(ValueError,'冲突'):
            self.save(dict(id=a['id'],mode='blank',reason='无'),approve=False)
        with self.assertRaisesRegex(ValueError,'依据'):
            self.save(dict(id=b['id'],mode='edit',value='假设结论',reason='意见'),approve=False)
        self.save(*[dict(id=r['id'],mode='mark_analysis') for r in (a,b)],approve=False)
        self.assertTrue(self.ch['blocks'][1]['lockedConflict'])
        self.assertTrue(self.ch['blocks'][2]['analysis']['protected'])
