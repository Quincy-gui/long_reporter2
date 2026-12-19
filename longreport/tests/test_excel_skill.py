"""Excel discovery uses the complete local index but exposes only structural hints."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longreport import mapping_skill as skill, local_model, workflow as flow
from longreport.tests.test_mapping_feedback import template
from longreport.tests.test_excel_replay import workbook


class ExcelSkill(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=Path(__file__).resolve().parents[2]/'runtime')
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'trial.db'
        flow.initialize(self.path)
        self.db = flow.connect(self.path)
        self.addCleanup(self.db.close)

    def start(self, *sheets, target='报告签发日期', others=()):
        with self.db:
            self.jid=flow.create(self.db,'PRIVATE','MS','ref.docx',template('{{'+target+'}}'),'topic')['id']
            for i,raw in enumerate((workbook(*sheets),*others)):
                flow.add_source(self.db,self.jid,f'PRIVATE-{i}.xlsx',raw)
        with self.db:
            ch=flow.generate(self.db,self.jid,1)
        b,=ch['blocks']
        self.req=dict(seq=ch['seq'], id=b['id'], action='discover', confirmed=True)

    def run_skill(self, enabled=True, **patches):
        with self.db:
            return flow.mapping(self.db,self.jid,1,self.req|patches,dict(enabled=enabled))

    def event(self):
        return json.loads(self.db.execute("SELECT detail FROM events WHERE action='mapping.discover' ORDER BY rowid DESC").fetchone()[0])

    def many(self, same=False):
        self.start(*[(f'Part {i}',[('Report issue date' if same else 'Review date','PRIVATE','')])
                     for i in range(42)], ('Issued',[('Report issue date','2026-04-13','')]))

    def test_late_sheet_crosses_pages_no_values_or_private_text_and_no_auto_save(self):
        self.many()
        before=flow.chapter(self.db,self.jid,1)
        def choose(payload,llm,*,instruction,tools):
            self.assertFalse(self.db.in_transaction)
            self.assertEqual(payload['target'],'报告签发日期')
            sent=json.dumps(payload)
            for term in ('PRIVATE','2026-04-13','.xlsx','A2','B2'):
                self.assertNotIn(term,sent)
            fn=tools[0]['function']['name']
            if fn==skill.FIND:
                self.assertNotIn('candidates',payload)
                return fn,{'terms':['Report issue date']}
            self.assertEqual([x['sheet'] for x in payload['candidates'].values()],['Issued'])
            return fn,{'choice':'1'}
        with patch.object(local_model,'call_tool',side_effect=choose) as call:
            result=self.run_skill(reason='PRIVATE',q='PRIVATE',value='PRIVATE')
        self.assertEqual(call.call_count,2)
        chosen,=result['choices']
        self.assertIn('Issued!A2:B2',chosen['location'])
        self.assertEqual(chosen['value'],'2026-04-13')
        self.assertEqual(before,flow.chapter(self.db,self.jid,1))
        event=self.event()
        self.assertEqual((event['sheets'],event['candidates'],event['shortlist'],event['requests']),(43,43,1,2))
        self.assertFalse('PRIVATE' in str(event) or '2026-04-13' in str(event))
        self.assertTrue(all(s['ms']>=0 for s in event['steps']))

    def test_never_take_first_page_when_many_duplicate_fields(self):
        self.many(same=True)
        with patch.object(local_model,'call_tool',return_value=(skill.FIND,{'terms':['Report issue date']})) as call:
            data=self.run_skill()
        self.assertEqual(data['choices'],[])
        call.assert_called_once()

    def test_stale_source_discards_selection_even_after_valid_reply(self):
        self.start(('Release',[('Report issue date','SECRET','')]))
        def change(*args,**kwargs):
            with closing(flow.connect(self.path)) as other,other:
                flow.add_source(other,self.jid,'new.xlsx',workbook(('Extra',[('Date','changed','')])))
            return skill.SELECT,{'choice':'1'}
        with patch.object(local_model,'call_tool',side_effect=change):
            res=self.run_skill()
        self.assertTrue(res['discovery']['stale'])
        self.assertEqual(res['choices'],[])
        with self.assertRaises(ValueError):
            self.run_skill()

    def test_same_sheet_in_other_file_or_disagreeing_source_blocks_result(self):
        for sheet,v in [('Release','same'),('Other','different')]:
            self.start(('Release',[('Report issue date','same','')]),
                       others=[workbook((sheet,[('Report issue date',v,''),('Book','Other','')]))])
            with patch.object(local_model,'call_tool',return_value=(skill.SELECT,{'choice':'1'})):
                result=self.run_skill()
            self.assertFalse(result['choices'])
            self.assertFalse(result['recommended'])

    def test_incompatible_ids_header_repeats_and_auc_never_reach_model(self):
        with patch.object(local_model,'call_tool') as call:
            for target,other in [('记录 002 编号','Record 044 ID'),('项目编号','Issue date'),
                                 ('AUC0-t','AUC0-∞'),('登记日期','Parameter')]:
                self.start(('Report',[(other,'Value','Unit' if other=='Parameter' else '')]),target=target)
                self.assertFalse(self.run_skill()['choices'])
            call.assert_not_called()

    def test_unapproved_request_or_invalid_result_never_supplies_a_value(self):
        self.start(('Release',[('Report issue date','SECRET','')]))
        with patch.object(local_model,'call_tool') as call:
            for args in [dict(enabled=False),dict(confirmed=False),dict(seq=-1)]:
                with self.assertRaises(ValueError):
                    self.run_skill(**args)
            call.assert_not_called()
        for reply in [('save',{'choice':'1'}),(skill.SELECT,{'choice':'1','value':'forged'}),
                      (skill.SELECT,{'choice':'0'}),(skill.SELECT,{'choice':1}),(skill.SELECT,{'choice':'42'})]:
            with patch.object(local_model,'call_tool',return_value=reply) as call:
                self.assertFalse(self.run_skill()['choices'])
                call.assert_called_once()
        with patch.object(local_model,'call_tool',side_effect=TimeoutError('SECRET')) as call:
            r=self.run_skill()
        call.assert_called_once()
        self.assertFalse(r['choices'])
        self.assertNotIn('SECRET',r['message'])
        self.assertEqual(self.event()['steps'][0]['status'],'failed')
