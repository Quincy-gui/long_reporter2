"""Checks against saved chapter revisions, with simulated local documents only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import local_model, quality_checks, workflow as flow
from longreport.tests.test_docx import blocks
from longreport.tests.test_template_alignment import section, table
from longreport.tests.test_template_library import doc
from longreport.tests.test_workflow import word


class ChapterQuality(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2] / 'runtime'
        root.mkdir(exist_ok=True)
        tmp = TemporaryDirectory(dir=root)
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'quality.db'
        flow.initialize(path)
        self.db = flow.connect(path)
        self.addCleanup(self.db.close)

    def start(self, body, *lines):
        with self.db:
            self.j = flow.create(self.db, '归档', 'MS', 'template.docx', doc(body))['id']
            flow.add_source(self.db, self.j, 'source.docx', word(*(lines or ['项目编号：MS-NEW'])))

    def generate(self, cid):
        with self.db:
            return flow.generate(self.db, self.j, cid)

    def edit(self, ch, value, mode='edit'):
        change = dict(id=ch['blocks'][-1]['id'], mode=mode, value=value, reason='模拟查证')
        with self.db:
            return flow.save(self.db, self.j, ch['id'], dict(seq=ch['seq'], patches=[change]))

    def check(self, ch):
        with self.db:
            return flow.quality(self.db, self.j, ch['id'], dict(seq=ch['seq']))

    def codes(self, ch):
        return [i['code'] for i in self.check(ch)['issues']]

    def test_current_scope_revisions_and_event_privacy(self):
        self.start(section('概况','项目编号：MS-OLD') + section('登记','本次已核实。') +
                   section('附录','图 99 登记记录'))
        with self.assertRaisesRegex(ValueError, '最新章节'):
            self.check(flow.chapter(self.db, self.j, 1))
        self.generate(1)
        ch = self.edit(self.generate(2), '本次按 MS-OLD 归档，详见图 99。')
        with patch.object(quality_checks,'_summary',wraps=quality_checks._summary) as summaries, \
                patch.object(local_model, '_chat') as send:
            report = self.check(ch)
            self.assertEqual((report['checked'], report['pending']), (2, 1))
            self.assertEqual(self.codes(ch), ['history', 'reference'])
            self.assertEqual(summaries.call_count, 2)
            self.assertTrue(all(i['level']=='review' and i['block']==ch['blocks'][-1]['id']
                                for i in report['issues']))
            self.generate(3)
            self.assertEqual(self.codes(ch), ['history'])
            self.assertEqual(summaries.call_count, 3)
            updated = self.edit(ch,'本次按 MS-OLD2 归档，详见图 99。')
            with self.assertRaisesRegex(ValueError, '最新章节'):
                self.check(ch)
            self.assertEqual(self.codes(updated), [])
            self.assertEqual(summaries.call_count, 4)
            send.assert_not_called()
        saved = flow.chapter(self.db, self.j, 2)
        self.assertEqual((saved['seq'], saved['state']), (updated['seq'], 'draft'))
        events = list(self.db.execute("SELECT detail FROM events WHERE action='chapter.quality'"))
        self.assertEqual(len(events), 4)
        self.assertFalse(any('MS-OLD' in r[0] or '归档' in r[0] for r in events))
        with self.db:
            flow.add_source(self.db,self.j,'new.docx',word('项目编号：MS-OTHER'))
        with self.assertRaisesRegex(ValueError, '最新章节'):
            self.check(updated)

    def test_identifiers_and_projects(self):
        self.start(section('概况','项目编号：MS-OLD') + section('登记','项目编号：MS-OLD'))
        a = self.generate(1)
        b = self.edit(self.generate(2),'项目编号：MS-WRONG')
        self.assertEqual(self.codes(a), ['identifier'])
        self.assertEqual(self.codes(b), ['identifier'])
        self.edit(b,'项目编号：MS-NEW')
        self.assertEqual(self.codes(a), [])
        self.start(section('其他','此处已核实。'))
        other = self.edit(self.generate(1),'MS-OLD')
        self.assertEqual(self.codes(other), [])

    def test_unsolved_placeholder_and_explained_blank(self):
        self.start(section('登记','字段：{{归档号}}'))
        ch = self.generate(1)
        self.assertEqual(self.codes(ch), ['missing'])
        ch = self.edit(ch, '字段：{{其他内容}}')
        self.assertEqual(self.codes(ch), ['placeholder'])
        with self.assertRaisesRegex(ValueError,'占位符'), self.db:
            flow.save(self.db,self.j,1,dict(seq=ch['seq'],approve=True))
        ch = self.edit(ch, '', 'blank')
        self.assertEqual(self.codes(ch), [])
        with self.db:
            flow.save(self.db,self.j,1,dict(seq=ch['seq'],approve=True))
            self.assertTrue(flow.export(self.db,self.j,False))

    def test_conflict_stays_blocked(self):
        self.start(section('登记','项目编号：MS-OLD'), '项目编号：MS-A','项目编号：MS-B')
        ch = self.generate(1)
        [issue] = self.check(ch)['issues']
        self.assertEqual((issue['code'],issue['level']), ('conflict','block'))
        with self.assertRaisesRegex(ValueError, '冲突'):
            self.edit(ch,'','blank')

    def test_blank_paragraph_removes_every_slot_in_both_exports(self):
        self.start(section('登记','编号 {{项目号}}，批次 {{批次号}}。'))
        ch = self.generate(1)
        with self.db:
            self.assertEqual(blocks(flow.export(self.db,self.j,True))[-1]['text'], '编号 ，批次 。')
        ch = self.edit(ch, '', 'blank')
        self.assertEqual(ch['blocks'][-1]['value'], '编号 ，批次 。')
        self.assertEqual(self.codes(ch), [])
        with self.db:
            flow.save(self.db,self.j,1,dict(seq=ch['seq'],approve=True))
            self.assertEqual(blocks(flow.export(self.db,self.j,False))[-1]['text'], '编号 ，批次 。')

    def test_reference_sentence_is_not_its_own_caption(self):
        self.start(section('登记','图 1 显示本次记录。') + section('附录','图 1 记录'))
        ch = self.generate(1)
        self.assertEqual(self.codes(ch), ['reference'])
        self.generate(2)
        self.assertEqual(self.codes(ch), [])

    def test_manual_reuse_of_unstructured_number(self):
        self.start(section('登记','共 45 份资料。'))
        ch = self.edit(self.generate(1),'','fixed')
        self.assertEqual(self.codes(ch), ['history'])

    def test_group_comparison_and_corrections(self):
        body = section('汇总','核对记录。') + table(['组别','Cmax (ng/mL)'], ['甲组','10']) + section('登记','登记事项。')
        self.start(body)
        ch = self.generate(1)
        ch = self.edit(ch, '15')
        with self.db:
            ch = flow.save(self.db,self.j,1,dict(seq=ch['seq'],patches=[
                dict(id=ch['blocks'][1]['id'],mode='edit',value='甲组Cmax为12 ng/mL。',reason='核对')]))
        self.assertEqual(self.codes(ch), ['value'])
        ch = self.edit(ch, '12.0')
        self.assertEqual(self.codes(ch), [])
        other = self.edit(self.generate(2),'甲组Cmax为12 μg/mL。')
        [issue] = self.check(other)['issues']
        self.assertEqual(issue['code'],'unit')
        self.assertIn('第 1 章', issue['message'])
        self.edit(other,'乙组Cmax为12 μg/mL。')
        self.assertEqual(self.codes(ch), [])

    def test_duplicate_caption(self):
        self.start(section('登记','图 1 登记记录','图 1 检查记录','核对记录。'))
        ch = self.edit(self.generate(1),'请参照 Figure 1。')
        self.assertEqual(self.codes(ch), ['reference']*3)
