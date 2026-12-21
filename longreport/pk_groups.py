"""Adjust only complete, keyed table 2 rows; preserve authored material elsewhere."""
from collections import defaultdict
from copy import deepcopy
import re

from .docx_engine import W
from .pk_paths import matches
from .pk_values import _ID, _IND, _norm, _paths, _records, spec_for


_GROUP = {'组别','组号','分组','组','group','groupid','groupno.'}


def _group(value):
    match = re.fullmatch(r'(?:g(?:roup)?|第)?(\d+)组?',_norm(value))
    return str(int(match[1])) if match and len(match[1]) <= 6 else ''


def _text(node):
    return ''.join(t.text or '' for t in node.iter(W+'t')).strip()


def _source(documents, rules, columns):
    def paths(role):
        return _paths([p for p in documents if matches(p,rules['sources'][role])],role)
    role = rules['tables']['表2']['source']
    candidates = paths(role)
    bw = paths('bw_ind')
    if len(candidates)!=1 or len(bw)>1:
        raise ValueError('无法唯一定位方案或专题信息，未调整分组。')
    codes = set()
    for path in candidates+bw:
        for entry in _records(path,documents[path],_ID|_IND,set(),False):
            field = _norm(entry.label)
            if (field in _ID and not entry.row) or (path in bw and field=='title'):
                codes.add(_norm(entry.value))
    if len(codes)>1:
        raise ValueError('专题代号冲突，未调整分组。')

    labels = []
    for col in columns:
        spec = spec_for('表2.G1.'+col,rules)
        labels.append({_norm(v) for v in spec.get('aliases',[col])})
    tables = defaultdict(list)
    for item in documents[candidates[0]]:
        if item.get('cells'):
            location = item['location']
            area = location.rsplit('!',1)[0] if '!' in location else location.split(' 第 ')[0]
            tables[area].append(item)
    found = []
    for rows in tables.values():
        header = [_norm(c['value']) for c in rows[0]['cells']]
        if header[0] not in _GROUP or not all(set(header[1:]) & names for names in labels):
            continue
        if any(sum(col in names for col in header[1:])!=1 for names in labels):
            raise ValueError('方案表头有歧义，未调整分组。')
        groups = {}
        for item in rows[1:]:
            cells = item['cells']
            name = cells[0]['value'].strip()
            number = _group(name)
            if (item.get('review') or not number or number in groups or
                    _norm(cells[0]['header'])!=header[0]):
                raise ValueError('方案组别缺失、重复或无法唯一识别，未调整分组。')
            groups[number] = name
        found.append(groups)
    if len(found)!=1 or not found[0]:
        raise ValueError('未找到唯一且列名匹配的方案分组表，未调整分组。')
    return found[0]


def _align(table, rules, documents):
    header,*rows = table.findall(W+'tr')
    columns = [_text(c) for c in header.findall(W+'tc')][1:]
    error = '含合并单元格、非重复内容或不明确的组别，未自动增减行。'
    if (not rows or not all(columns) or len(set(columns))!=len(columns) or
            next(table.iter(W+'vMerge',W+'gridSpan',W+'hMerge',W+'drawing',W+'fldChar'),None) is not None):
        raise ValueError(error)
    by_group = {}
    for row in rows:
        cells = row.findall(W+'tc')
        if len(cells)!=len(columns)+1:
            raise ValueError(error)
        name = _text(cells[0])
        number = _group(name)
        if not number or number in by_group:
            raise ValueError(error)
        for cell,col in zip(cells[1:],columns):
            if _text(cell)!='{{表2.'+name+'.'+col+'}}' and not (
                    len(columns)==1 and _text(cell)=='{{表2.'+name+'}}'):
                raise ValueError(error)
        by_group[number] = row

    groups = _source(documents,rules,columns)
    order = [g for g in by_group if g in groups] + [g for g in groups if g not in by_group]
    if list(by_group)==order and all(
            [_text(c) for c in row.findall(W+'tc')]==_values(groups[g],columns)
            for g,row in by_group.items()):
        return False
    for row in rows:
        table.remove(row)
    for g in order:
        row = by_group[g] if g in by_group else deepcopy(rows[-1])
        for cell,value in zip(row.findall(W+'tc'),_values(groups[g],columns)):
            texts = list(cell.iter(W+'t'))
            texts[0].text = value
            for t in texts[1:]:
                t.text = ''
        table.append(row)
    return True


def _values(name, columns):
    return [name]+['{{表2.'+name+'.'+col+'}}' for col in columns]


def align(root, rules, documents):
    """Return mutation flag and one nonblocking message for ambiguous grouped tables."""
    tables = []
    for table in root.find(W+'body').findall(W+'tbl'):
        first = table.find(W+'tr/'+W+'tc')
        if first is not None and _norm(_text(first)) in _GROUP and '{{表2.' in _text(table):
            tables.append(table)
    if not tables:
        return False, {}
    if len(tables)!=1:
        return False, {'表2':'存在多张分组表，未自动增减行。'}
    try:
        return _align(tables[0],rules,documents), {}
    except ValueError as exc:
        return False, {'表2':str(exc)}
