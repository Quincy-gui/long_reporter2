"""Borrow a layout, verify isolation, then earn reuse on separate projects."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import derived, local_model, template_library as lib, workflow as flow
from longreport.tests.test_docx import blocks, PIC
from longreport.tests.test_pair_learning import raw, report
from longreport.tests.test_template_alignment import section
from longreport.tests.test_template_library import doc
from longreport.tests.test_workflow import word


class Borrow(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2]/'runtime'
        root.mkdir(exist_ok=True)
        tmp = TemporaryDirectory(dir=root)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'local.sqlite3'
        flow.initialize(self.path)
        self.db = flow.connect(self.path)
        self.addCleanup(lambda: self.db.close())
        self.args = dict(name='新归档', lab='MS', topic='新课题', file='历史.docx')

    def start(self, base=None, tid=None):
        with self.db:
            self.jid = derived.start(self.db, self.args, base or report('OLD'), tid)['id']

    def add(self, *lines, file='原始.docx'):
        with self.db:
            flow.add_source(self.db, self.jid, file, word(*lines))

    def plan(self):
        return derived.plan(self.db, self.jid)

    def confirm(self, data=None, confirmed=True):
        with self.db:
            return derived.save_plan(self.db, self.jid, (data or self.plan()) | dict(confirmed=confirmed))

    def generate(self, cid=1):
        with self.db:
            return flow.generate(self.db, self.jid, cid)

    def save(self, data, patches=None, approve=True):
        with self.db:
            return flow.save(self.db, self.jid, data['id'], dict(seq=data['seq'], patches=patches or [], approve=approve))

    def handoff(self):
        with self.db:
            return derived.candidate(self.db, self.jid)['derived']['templateId']

    def ask(self, data, msg):
        with self.db:
            return derived.guide(self.db, self.jid, data['id'], dict(seq=data['seq'], message=msg))

    def test_plan_persist_explicit_drop_stale_revision_and_export_lock(self):
        base = doc(section('概况','项目编号：OLD')+section('旧附录','旧图编号：ABC-123'))
        self.start(base)
        self.assertEqual(flow.summaries(self.db)[0]['total'],0)
        for draft in (True,False):
            with self.assertRaisesRegex(ValueError,'确认'), self.db:
                flow.export(self.db,self.jid,draft)
        with self.assertRaises(ValueError):
            flow.original(self.db,self.jid)
        initial = self.plan()
        self.add('项目编号：MS-C','归档编号：ARC-C')
        with self.assertRaisesRegex(ValueError,'更新'):
            self.confirm(initial)
        p = self.plan()
        self.assertEqual(p['available'],['归档编号'])
        self.assertEqual(p['sections'][0]['hits'],['项目编号'])
        self.assertNotIn('ABC-123', str(p))
        for rows in (p['sections'][:1], p['sections']*2, [s|{'action':'drop'} for s in p['sections']]):
            with self.assertRaises(ValueError):
                self.confirm(p|dict(sections=rows))
        p['sections'][1]['action']='drop'
        p['sections'].append(dict(id=0,title='新归档', action='add', fields=['归档编号']))
        p['brief']='仅保留归档必需字段'
        self.confirm(p, False)
        self.db.close()
        self.db=flow.connect(self.path)
        self.assertEqual(self.plan()['brief'],p['brief'])
        with self.assertRaisesRegex(ValueError,'更新'):
            self.confirm(p)
        job = self.confirm()
        self.assertEqual([s['title'] for s in job['chapters']],['概况','新归档'])
        with self.assertRaisesRegex(ValueError,'已确认'):
            self.plan()
        self.assertIsNone(self.db.execute('SELECT master FROM derived_jobs').fetchone()[0])
        twin = doc(section('概况','项目编号：OLD')+section('旧附录','旧图编号：ABC-123'),
                   **{'docProps/core.xml':'<changed/>'})
        for raw_doc in [base,twin]:
            with self.assertRaisesRegex(ValueError,'当前项目资料'), self.db:
                flow.add_source(self.db,self.jid,'改名.docx',raw_doc)
        first = self.generate(1)
        with self.db:
            check = flow.quality(self.db,self.jid,1,dict(seq=first['seq']))
        self.assertEqual((check['issues'],check['pending']),([],1))
        self.save(first)
        with self.assertRaisesRegex(ValueError,'逐章'):
            self.handoff()
        self.save(self.generate(2))
        with self.db:
            final = flow.export(self.db,self.jid,False)
        self.assertEqual([b['text'] for b in blocks(final)],['概况','项目编号：MS-C','新归档','归档编号：ARC-C'])

    def test_no_history_as_evidence_no_silent_fixed_or_guess(self):
        self.start(doc(section('结论','OLD 判断')+'<w:p>'+PIC+'</w:p>'))
        self.add('待填写：禁止自动填入')
        self.confirm()
        data = self.generate()
        for b in data['blocks'][1:]:
            self.assertEqual((b['mode'],b['path'],b['value']),('missing',[],''))
            with self.assertRaisesRegex(ValueError,'历史值'):
                self.save(data,[dict(id=b['id'], mode='fixed')])
        with self.assertRaisesRegex(ValueError,'缺项'):
            self.save(data)
        with self.db:
            draft = flow.export(self.db,self.jid,True)
        self.assertEqual([b['text'] for b in blocks(draft) if b['kind']=='text'],['结论'])
        self.save(data,[dict(id=b['id'],mode='blank',reason='本次未提供，批准留空') for b in data['blocks'][1:]])

    def test_guide_persists_but_never_resolves_a_conflict_or_changes_project(self):
        self.start()
        self.add('项目编号：MS-A','项目编号：MS-B')
        self.confirm()
        ch = self.generate()
        q = self.ask(ch,'本章缺什么？')
        self.assertIn('冲突',q['turns'][-1]['reply'])
        self.assertEqual(q['blocks'],ch['blocks'])
        with self.assertRaises(ValueError):
            self.ask(ch,'旧版本')
        q = self.ask(q,'下一处')
        self.assertIn('采集地点',q['turns'][-1]['reply'])
        q = self.ask(q,'原始.docx')
        self.assertIn('原始.docx', q['turns'][-1]['reply'])
        q = self.ask(q,'不相关词')
        self.assertIn('停止查找',q['turns'][-1]['reply'])
        b = q['blocks'][1]
        with self.assertRaisesRegex(ValueError,'冲突'):
            self.save(q,[dict(id=b['id'],mode='blank',reason='无')])
        with self.db:
            options = flow.mapping(self.db,self.jid,1,dict(action='options',id=b['id'],seq=q['seq']))
        chosen = next(c for c in options['choices'] if c['value'].endswith('MS-B'))
        final = self.save(q,[dict(id=b['id'],mode='map',token=chosen['token'],reason='按原件核对'),
                             dict(id=q['blocks'][2]['id'],mode='blank',reason='本次不适用')])
        self.assertTrue(final['blocks'][1]['value'].endswith('MS-B'))
        self.assertEqual(len(flow.chapter(self.db,self.jid,1)['turns']),4)
        self.assertFalse(lib.catalog(self.db))
        self.add('补充项：一',file='补充.docx')
        self.assertEqual(flow.job(self.db,self.jid)['derived']['state'],'active')
        self.assertEqual(self.generate()['blocks'][1]['mode'],'conflict')

    def test_one_optional_outline_call_cannot_inject_fields_delete_or_publish(self):
        self.start()
        self.add('项目编号：SECRET-2','归档编号：CONFIDENTIAL-3')
        p=self.plan()
        p['brief']='加归档信息'
        def suggest():
            with self.db:
                return derived.suggest(self.db,self.jid,p,dict(enabled=True))
        with patch.object(local_model,'request',return_value={'remove':[1],'add':[dict(title='归档',fields=['归档编号'])]}) as model:
            result=suggest()
        self.assertEqual(model.call_count,1)
        for word_ in ('OLD','SECRET','CONFIDENTIAL','原始.docx'):
            self.assertNotIn(word_, str(model.call_args))
        self.assertEqual([s['action'] for s in result['sections']],['revise','add'])
        self.assertEqual(self.plan()['seq'],0)
        for response in ({'remove':[22]}, {'add':[dict(title='伪造',fields=['不存在'])]}, {'approved':True}):
            with patch.object(local_model,'request',return_value=response):
                self.assertIn('未取得',suggest()['notice'])
        with patch.object(local_model,'request',side_effect=TimeoutError) as model:
            self.assertEqual(suggest()['sections'],p['sections'])
            self.assertEqual(model.call_count,1)

    def test_approved_heading_is_immutable_and_pk_names_do_not_shadow_longer_names(self):
        self.start(doc(section('核对', 'AUC：1','AUCinf：2','编号：3','项目编号：4')))
        self.add('AUC：4','AUCinf：5','编号：C','项目编号：D')
        self.confirm()
        ch=self.generate()
        for n, question in [(2,'AUCinf的出处'),(4,'项目编号')]:
            ch=self.ask(ch,question)
            self.assertEqual(ch['turns'][-1]['focus'],ch['blocks'][n]['id'])
            self.assertIn(f'第 {n} 段',ch['turns'][-1]['reply'])
        ch=self.ask(ch,'AUC 和 AUCinf')
        self.assertFalse(ch['turns'][-1]['focus'])
        with self.assertRaisesRegex(ValueError,'章名'):
            self.save(ch,[dict(id=ch['blocks'][0]['id'],mode='blank',reason='取消')])

    def test_units_from_approved_label_checked_without_inheriting_old_value(self):
        self.start(doc(section('参数','Cmax (ng/mL)：9 ng/mL','Tmax (h)：8 h','AUCinf：9 mg')))
        self.add('Cmax (ng/mL)：2 mg/mL','Tmax (h)：2','AUCinf：5 ng')
        self.confirm()
        ch=self.generate()
        self.assertEqual([b['mode'] for b in ch['blocks'][1:]],['conflict','auto','auto'])
        with self.assertRaisesRegex(ValueError,'冲突'):
            self.save(ch)

    def test_replay_publish_then_borrow_only_layout_in_same_lab(self):
        self.start()
        self.add('项目编号：MS-A','采集地点：Site-A')
        self.confirm()
        self.save(self.generate())
        tid=self.handoff()
        self.assertEqual(self.handoff(),tid)
        self.assertEqual(lib.detail(self.db,tid)['derived'],'current')
        with self.assertRaisesRegex(ValueError,'已发布'), self.db:
            derived.start(self.db, self.args|dict(topic='第三类型'), tid=tid)
        with self.assertRaisesRegex(ValueError,'另一|至少'), self.db:
            lib.publish(self.db,tid,dict(seq=1,confirmed=True))
        with self.db:
            second=lib.append(self.db,tid,1,'B.docx',report('B'))
        with self.assertRaisesRegex(ValueError,'回放'), self.db:
            lib.publish(self.db,tid,dict(seq=second['seq'],confirmed=True))
        with self.db:
            for i, code in enumerate('AB'):
                second=lib.attach(self.db,tid,second['seq'],i,'source.docx',raw(code))
            decision=lib.discover(self.db,tid,dict(seq=second['seq']))
            result=decision['paired']['result']
            ids=[r['id'] for r in result['rows'] if r['status']=='ready']
            self.assertEqual(len(ids),2)
            lib.publish(self.db,tid,dict(seq=decision['seq'],confirmed=True,selection=ids,stamp=result['stamp']))
        for args in (dict(lab='DMPK',topic='第三类型'),dict(topic='新课题')):
            with self.assertRaises(ValueError),self.db:
                derived.start(self.db,self.args|args,tid=tid)
        self.args['topic']='第三类型'
        self.start(tid=tid)
        for excluded in (raw('A'),report('B')):
            with self.assertRaises(ValueError), self.db:
                flow.add_source(self.db,self.jid,'历史资料.docx',excluded)
        with self.db:
            flow.add_source(self.db,self.jid,'C.docx',raw('C'))
        job=self.confirm()
        self.assertNotIn('blueprint',job)
        data=self.generate()
        self.assertFalse(any('pairedRule' in b for b in data['blocks']))
        self.assertEqual(data['blocks'][1]['mode'],'missing')
        self.assertNotIn('MS-A',json.dumps(data))

    def test_edit_or_new_evidence_withdraws_unpublished_candidate(self):
        self.start()
        self.add('项目编号：MS-X','采集地点：Site-X')
        self.confirm()
        approved=self.save(self.generate())
        tid=self.handoff()
        edited=self.save(approved,approve=False)
        with self.assertRaisesRegex(ValueError,'失效'),self.db:
            lib.append(self.db,tid,1,'B.docx',report('B'))
        self.assertEqual(lib.detail(self.db,tid)['derived'],'expired')
        self.save(edited)
        replacement=self.handoff()
        self.assertNotEqual(replacement,tid)
        self.add('补充：资料',file='append.docx')
        self.assertEqual(lib.detail(self.db,replacement)['derived'],'expired')
        with self.assertRaises(ValueError):
            self.handoff()
