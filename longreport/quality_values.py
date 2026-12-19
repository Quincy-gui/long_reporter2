"""Advisory comparisons of explicitly grouped measurements in the current draft."""
from collections import Counter, defaultdict
from decimal import Decimal
import re
from typing import NamedTuple

from . import analysis_facts, analysis_schema, mapping_selector
from .matching import key


class Fact(NamedTuple):
    block: str
    location: str
    group: str
    metric: str
    number: Decimal
    units: tuple

    @property
    def endpoint(self):
        return self.group.casefold(), self.metric.casefold()


def _metric(label):
    label = key(label)
    _, unit = mapping_selector._label(label)
    name = (label.rsplit('(', 1)[0].strip() if unit else label).replace(' (', '(')
    if analysis_schema.METRIC.fullmatch(name):
        return name, unit


def _reading(b, group, metric, value, unit=''):
    if not metric:
        return
    group = key(group)
    reading = analysis_facts._NUMBER.fullmatch(key(value))
    if not reading or len(reading[1]) > 40 or not group:
        return
    name, header_unit = metric
    units = tuple(dict.fromkeys(u for u in (reading[2], header_unit, key(unit)) if u))
    if not all(mapping_selector._clear_unit(u) for u in units):
        return
    yield Fact(b['id'], b['location'], group, name, Decimal(reading[1]), units)


def _prose(b, value):
    path = b.get('path')
    if path and path[0] == 'field' and analysis_facts._NUMBER.fullmatch(key(value)):
        value = path[1] + ':' + value
    for clause in re.split(r'[。；;\n]|，(?!\s*\d)', value):
        pair = re.fullmatch(r'(.{1,70}?)(?:[:=为]| is | was )\s*(.+)', key(clause).removesuffix('.'), re.I)
        if not pair:
            continue
        group = analysis_schema.GROUP.match(pair[1])
        if group:
            label = pair[1][group.end():].strip().removeprefix('的').strip()
            yield from _reading(b, group[0], _metric(label), pair[2])


def _table(rows):
    # Read the displayed headings and row keys, never the historic mapping path.
    headings = {col: key(b['value']) for col, b in rows.get(1, {}).items() if b}
    groups = [c for c, h in headings.items() if h.casefold() in analysis_facts._GROUP_HEADERS]
    units = [c for c, h in headings.items() if h.casefold() in analysis_facts._UNIT_HEADERS]
    if len(groups) != 1 or (units and (len(units) != 1 or len(headings) != 3)):
        return
    metrics = {col: _metric(h) for col, h in headings.items() if col not in groups and col not in units}
    # Extra dimensions (time points, subject IDs, etc.) make group alone an unsafe key.
    if not all(metrics.values()) or any(set(row) - headings.keys() for row in rows.values()):
        return
    counts = Counter(key(cells[groups[0]]['value']).casefold() for row, cells in rows.items()
                     if row != 1 and cells.get(groups[0]))
    for row, cells in rows.items():
        group = cells.get(groups[0])
        if row == 1 or not group or counts[key(group['value']).casefold()] != 1:
            continue
        unit = cells.get(units[0]) if units else None
        for col, b in cells.items():
            if b and metrics.get(col):
                yield from _reading(b, group['value'], metrics[col], b['value'], unit['value'] if unit else '')


def facts(blocks):
    result = []
    tables = defaultdict(dict)
    for b in blocks:
        value = b.get('value')
        if (not value or b.get('kind') != 'text'
                or b.get('mode') in ('blank', 'missing', 'conflict', 'review')):
            continue
        analysis = b.get('analysis')
        if analysis and analysis.get('status') == 'ok':
            for f in analysis['facts']:
                metric = _metric(f['metric'])
                for group, number in zip(f['groups'], f['values']):
                    result.extend(_reading(b, group, metric, number, f['unit']))
        elif 'table' in b:
            cells = tables[b['part'], b['table']].setdefault(b['row'], {})
            # Multiple paragraphs in one cell do not make a single reading.
            cells[b['col']] = None if b['col'] in cells else b
        elif any(c.isdigit() for c in value):
            result.extend(_prose(b, value))
    for rows in tables.values():
        result.extend(_table(rows))
    return result


def differences(current, other=None):
    """Show one discrepancy per reading without a pairwise scan."""
    index = defaultdict(dict)
    if other is not None:
        for ref in other:
            # Two distinct readings suffice even if the first one matches.
            peers = index[ref.endpoint]
            if len(ref.units) <= 1 and len(peers) < 2:
                peers.setdefault((ref.number, ref.units), ref)
    for fact in current:
        label = f'{fact.group} {fact.metric}'
        if len(fact.units) > 1:
            if other is None:
                yield 'unit', fact.block, f'{label} 标注了不同单位（{"、".join(fact.units)}），请核对。'
            continue
        peers = index[fact.endpoint]
        reading = fact.number, fact.units
        if other is None and not peers:
            peers[reading] = fact
            continue
        ref = next((peer for value, peer in peers.items() if value != reading), None)
        if not ref:
            continue
        if fact.units != ref.units:
            left, right = (f.units[0] if f.units else '未标明' for f in (fact, ref))
            yield 'unit', fact.block, f'{label} 的单位标注不一致（此处 {left}，{ref.location} {right}），请核对。'
        elif fact.number != ref.number:
            unit = ' ' + fact.units[0] if fact.units else ''
            yield 'value', fact.block, f'{label} 为 {fact.number}{unit}，{ref.location} 为 {ref.number}{unit}，请核对。'
