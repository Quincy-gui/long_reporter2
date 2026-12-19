"""Field discovery is read-only, local by default, and independent of old values."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from longreport import derived_fields, local_model, mapping_selector, matching
from longreport.tests.test_mapping_selector import field, sheet, text


def chapter(*labels):
    return dict(blocks=[field(name,id=f'b{i}',mode='missing',prefix=name+'：') for i,name in enumerate(labels)])


class DiscoveredFields(unittest.TestCase):
    def test_excel_lookup_is_value_free_and_replays_when_rows_move(self):
        ch = chapter('项目编号','项目名称')
        original = deepcopy(ch)
        index = sheet([['Parameter','Value'],['Study Title','New title'],['Study ID','MS-007']])
        with patch.object(local_model, 'request') as call:
            rows, notice = derived_fields.propose(ch,index,dict(enabled=True))
            call.assert_not_called()
        self.assertEqual(notice,'')
        self.assertEqual(ch,original)
        self.assertEqual([r['preview'] for r in rows],['项目编号：MS-007','项目名称：New title'])
        self.assertIn('Results!A3:B3 · 取 B3',rows[0]['origin'])
        self.assertEqual(rows[0]['rule'],dict(format='xlsx',sheet='Results',path=['field','Study ID'],unit=''))
        changed = sheet([['Parameter','Value'],['Study ID','MS-008']])
        result = mapping_selector.resolve(ch['blocks'][0],changed,rows[0]['rule'])
        self.assertEqual(result['value'],'项目编号：MS-008')

    def test_numbered_records_exact_and_catalog_reused(self):
        index = text('Record 002 site: South','Record 01 ID: wrong','Record 001 ID: True','Record 001 site: North')
        with patch.object(mapping_selector,'choices',side_effect=AssertionError('full scan')):
            rows, _ = derived_fields.propose(chapter('记录 001 编号','记录 001 地点','记录 1 编号'),index)
            self.assertEqual([r['preview'] for r in rows],['记录 001 编号：True','记录 001 地点：North'])
            saved=index.derived_fields
            self.assertEqual(derived_fields.propose(chapter('记录 002 地点'),index)[0][0]['source'],'0')
            self.assertIs(index.derived_fields,saved)

    def test_no_fallback_on_existing_mapping_manual_conflict_or_unrelated_blocks(self):
        ch = chapter(*(['项目编号']*9))
        for b, override in zip(ch['blocks'],[
                dict(mode='conflict'),dict(mode='edit'),dict(manual=True),dict(lockedConflict=True),
                dict(mapping={'status':'missing'}),dict(pairedRule={'sheet':'A'}),
                dict(kind='image'),dict(analysis={}),dict(path=['table','Group','A','项目编号'])]):
            b.update(override)
        self.assertEqual(derived_fields.propose(ch,text('Study ID: X'))[0],[])

    def test_ambiguity_including_duplicate_same_value_stays_manual(self):
        for inputs in [('Study ID: X','Project ID: Y'), ('Study ID: X','Study ID: X'),
                       ('Study ID: X\nStudy ID: Y',), ('项目编号：Y','Study ID: X')]:
            with patch.object(local_model,'request') as call:
                (row,), _ = derived_fields.propose(chapter('项目编号'),text(*inputs),dict(enabled=True))
                call.assert_not_called()
            self.assertFalse(row['ready'])
            self.assertNotIn('rule',row)
            self.assertNotIn('source',row)

    def test_endpoint_group_and_unit_distinctions(self):
        index = text('AUCinf: 9 ng·h/mL','AUC (0-t): 5 ng·h/mL','甲组 Cmax: 12 ng/mL','T max (h): 4')
        with patch.object(local_model,'request') as call:
            rows, _ = derived_fields.propose(chapter('AUC','AUC0-t','乙组 Cmax','Tmax (min)'),index,dict(enabled=True))
            call.assert_not_called()
        self.assertEqual(len(rows),1)
        self.assertFalse(rows[0]['ready'])
        self.assertEqual(rows[0]['title'],'Tmax (min)')

    def test_no_merging_separate_digits_or_numbers_with_units_into_ids(self):
        inputs = text('Record 00 1 ID: X', 'Study ID (ng/mL): 42')
        rows, _ = derived_fields.propose(chapter('记录 001 编号','项目编号'),inputs)
        self.assertEqual([r['ready'] for r in rows],[False,False])

    def test_model_excludes_labels_used_by_existing_and_local_matches(self):
        ch = chapter('项目编号','项目名称','负责人')
        ch['blocks'][1].update(mode='edit',manual=True,source='1')
        index = text('Study ID: MS-X','Title: sample','Director: Current')
        with patch.object(local_model,'request',return_value={'1':'1'}) as call:
            rows, _ = derived_fields.propose(ch,index,dict(enabled=True))
        self.assertEqual(call.call_args.args[0]['1']['candidates'],{'1':'Director'})
        self.assertEqual([r['preview'] for r in rows],['项目编号：MS-X','负责人：Current'])

    def test_user_requested_model_is_bounded_and_sees_only_anonymous_labels(self):
        ch = chapter('项目负责人','报告日期')
        index = text('Study Director: SECRET PERSON','Report Date: SECRET DATE')
        self.assertEqual(derived_fields.propose(ch,index)[0],[])
        with patch.object(local_model,'request',return_value={'1':'1','2':'2'}) as call:
            rows, notice = derived_fields.propose(ch,index,dict(enabled=True))
        self.assertEqual(call.call_count,1)
        payload=json.dumps(call.call_args.args[0],ensure_ascii=False)
        self.assertIn('Study Director',payload)
        self.assertIn('报告日期',payload)
        for banned in ['SECRET','source.docx','b0','b1']:
            self.assertNotIn(banned,payload)
        self.assertEqual(rows[0]['preview'],'项目负责人：SECRET PERSON')
        self.assertIn('模型建议',notice)
        self.assertTrue(all(b['mode']=='missing' for b in ch['blocks']))

    def test_model_cannot_create_fields_reuse_one_choice_or_bypass_local_results(self):
        for reply in [TimeoutError(), {'1':'999'}, {'1':1}, {'1':'1','2':'1'}, {'1':{'value':'injected'}}]:
            with patch.object(local_model,'request',side_effect=reply if isinstance(reply,Exception) else None,
                              return_value=reply) as call:
                rows, notice = derived_fields.propose(chapter('项目编号','负责人','报告日期'),
                    text('Study ID: MS-C','Director: Current'),dict(enabled=True))
                self.assertEqual(call.call_count,1)
                self.assertIn('人工',notice)
                self.assertEqual([r['preview'] for r in rows],['项目编号：MS-C'])

    def test_model_not_called_on_table_protected_or_excessive_labels(self):
        for evidence in [sheet([['Field','Value'],['Study Director','Name']]),
                         text('Group A: A','AUCinf: 12','Owner 001: A'),
                         text(*(f'Director {chr(65+i)}: A' for i in range(21)))]:
            with patch.object(local_model,'request') as call:
                rows, _ = derived_fields.propose(chapter('负责人'),evidence,dict(enabled=True))
                self.assertFalse(rows)
                call.assert_not_called()
