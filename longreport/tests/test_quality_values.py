"""Synthetic chapter summaries, with no document or model dependencies."""
from decimal import Decimal
import unittest

from longreport.quality_values import differences, facts


def block(bid, value, **attrs):
    return dict(id=bid, location='位置' + bid, kind='text', value=value, text='甲组均值：99',
                mode=attrs.pop('mode', 'edit'), **attrs)


def table(*rows):
    return [block(f'r{r}c{c}', v, part='body', table=1, row=r, col=c)
            for r, row in enumerate(rows, 1) for c, v in enumerate(row, 1)]


class ValueChecks(unittest.TestCase):
    def test_local_table_uses_visible_labels_and_current_values(self):
        cells = table(['组别', 'Cmax (ng/mL)'], ['乙组', '12'], ['甲组', '15'])
        cells[-1]['path'] = ['table', '组别', '乙组', 'Tmax']
        readings = facts([block('p', '甲组Cmax为12 ng/mL，乙组的 Cmax 为 1.2e1 ng/mL。'), *cells])
        self.assertEqual(len(readings), 4)
        self.assertEqual(readings[1].number, Decimal(12))
        [(code, bid, message)] = differences(readings)
        self.assertEqual((code, bid), ('value', 'r3c2'))
        self.assertIn('位置p', message)
        self.assertIn('甲组', message)

    def test_cross_chapter_checks_current_only(self):
        current = facts([block('field', '8.00000000000000001', path=['field', '甲组均值'])])
        other = facts([block('s', '甲组均值：8；乙组均值：7。'), block('b', '乙组均值：9')])
        [(code, bid, message)] = differences(current, other)
        self.assertEqual((code, bid), ('value', 'field'))
        self.assertIn('位置s', message)
        self.assertEqual(list(differences(other, [])), [])

    def test_matching_first_peer_does_not_hide_a_different_reading(self):
        current = facts([block('c', '甲组均值：8')])
        other = facts([block('a', '甲组均值：8'), block('b', '甲组均值：8.0'), block('d', '甲组均值：9')])
        [(code, bid, message)] = differences(current, other)
        self.assertEqual((code, bid), ('value', 'c'))
        self.assertIn('位置d', message)

    def test_unit_missing_or_different_never_convert(self):
        current = facts([block('p', 'Group A Cmax was 1 µg/mL.')])
        for unit in ['ng/mL', '']:
            other = facts(table(['Group', 'Cmax', 'Unit'], ['Group A', '1000', unit]))
            [(code, bid, message)] = differences(current, other)
            self.assertEqual((code, bid), ('unit', 'p'))
            self.assertIn(unit or '未标明', message)
        multiple = facts(table(['组别', 'Cmax (ng/mL)'], ['甲组', '8 μg/mL']))
        self.assertEqual([c for c, _, _ in differences(multiple)], ['unit'])

    def test_confirmed_analysis_only(self):
        analysis = dict(status='ok', facts=[dict(metric='均值', groups=['甲组', '乙组'],
                                                 values=['8', '12'], unit='')])
        blocks = [block(m, '甲组低于乙组。', mode=m, analysis=analysis)
                  for m in ['missing', 'conflict', 'blank', 'review', 'edit']]
        readings = facts(blocks)
        self.assertEqual([r.block for r in readings], ['edit', 'edit'])
        self.assertEqual(list(differences(readings, facts([block('x', '甲组均值：8.0')]))), [])
        [(code, bid, _)] = differences(readings, facts([block('y', '乙组均值：11')]))
        self.assertEqual((code, bid), ('value', 'edit'))

    def test_distinct_intervals_groups_and_ambiguous_readings(self):
        text = ('甲组AUC(0-t)为8 ng·h/mL；甲组AUC(0-∞)：11 ng·h/mL；乙组AUC(0-t)：3 ng·h/mL；'
                'AUC(0-t)：6 ng·h/mL；甲组AUC(0-t)：≤7；甲组AUC(0-t)：9±2；甲组编号：123；'
                '第2天甲组AUC(0-t)：18；项目编号：ABC-12；甲组均值：BLQ；甲组均值：1，230')
        readings = facts([block('p', text)])
        self.assertEqual(len(readings), 3)
        self.assertEqual(list(differences(readings)), [])

    def test_ambiguous_table_not_joined(self):
        cells = table(['组别', 'Cmax', 'Tmax', '单位'], ['甲组', '12', '5', 'h'])
        self.assertFalse(facts(cells))
        cells = table(['组别', 'Cmax'], ['甲组', '12'])
        self.assertFalse(facts([*cells, dict(cells[-1], id='dup', value='34')]))

    def test_sampling_times_and_repeated_groups_are_not_same_reading(self):
        time_series = table(['组别','时间(h)','浓度(ng/mL)'], ['甲组','0','0'], ['甲组','1','12'])
        self.assertFalse(facts(time_series))
        self.assertFalse(facts(time_series[:6]))
        self.assertFalse(facts(table(['Group','Cmax'], ['A','1'], ['A','2'])))


if __name__ == '__main__':
    unittest.main()
