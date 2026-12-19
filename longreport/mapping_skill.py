"""Discover reviewable source mappings using only this project's structural metadata."""
from collections import Counter
from http.client import HTTPException
import json
from pathlib import Path
import re
from time import perf_counter

from . import local_model, mapping_selector as selector, matching


SKILL = Path(__file__).parent / 'skills/source-mapping/SKILL.md'
MAX_OPTIONS = 32
MAX_FIELDS = 8
FIND = 'find_source_labels'
SELECT = 'select_source_mapping'
FIND_CHAPTER = 'find_chapter_labels'
SELECT_CHAPTER = 'select_chapter_mappings'


def eligible(data, block, rules):
    return (data['state'] == 'draft' and block['mode'] == 'missing' and not rules
            and not block.get('source') and not block.get('lockedConflict') and not block.get('candidates')
            and not any(k in block for k in ('mapping', 'pairedRule', 'deriveAnalysis'))
            and selector.eligible(block))


def _short_label(text):
    # A colon in ordinary prose or a timestamp can look like a field separator.
    return (len(text.split()) <= 5 and bool(re.fullmatch(r'[\w%°/·^+().（） \-]{1,48}', text))
            and any(c.isalpha() for c in text))


def _target(block):
    path = block['path']
    unit = block.get('expected') or block.get('declaredUnit') or selector._label(path[-1])[1]
    if not _short_label(path[-1]) or unit and not selector._clear_unit(unit):
        return None
    target = dict(target=path[-1], unit=unit)
    if path[0] == 'table':
        if not _short_label(path[1]):
            return None
        target['rowHeader'] = path[1]
    return target


def _catalog(block, index, *, names=None, bounded=False):
    """Return local choices separately from the metadata the model may inspect."""
    target = block['path'][-1]
    numbers = re.findall(r'\d+', selector._name(target))
    identifier = bool(matching.IDENTIFIER.search(target))
    files, formats, sheets, rows = {}, Counter(), set(), []
    for choice in selector.iter_choices(block, index, names):
        rule = choice['rule']
        item = index.items[choice['source']]
        fmt = rule['format']
        label = rule['path'][-1]
        cells = item.get('cells')
        if cells and all(matching.key(c['value']) == matching.key(c['header']) for c in cells):
            continue
        if (not _short_label(label) or re.findall(r'\d+', selector._name(label)) != numbers
                or bool(matching.IDENTIFIER.search(label)) != identifier
                or block.get('declaredUnit') and block['declaredUnit'] != rule['unit']):
            continue
        if item['name'] not in files:
            files[item['name']] = len(files)+1
            formats[fmt] += 1
        file_id = files[item['name']]
        if rule['sheet']:
            sheets.add((file_id, rule['sheet']))
        meta = dict(file=file_id, format=fmt, sheet=rule['sheet'], label=label, unit=rule['unit'])
        rows.append((meta, choice))
        if bounded and len(rows) > MAX_OPTIONS:
            break  # Mark the entire list as too large. Never ask the model to rank a truncated list.
    return rows, dict(files=len(files), formats=dict(formats), sheets=len(sheets),
                      candidates=len(rows), requests=0, steps=[])


def _schema(tool, payload):
    batch = tool in (FIND_CHAPTER, SELECT_CHAPTER)
    if tool in (FIND, FIND_CHAPTER):
        key, description = 'terms', '提出同义标签，在本机筛选项目资料中的字段和列。'
        schema = dict(type='array', minItems=1, maxItems=6, items=dict(type='string', maxLength=64))
    else:
        key, description = 'choices' if batch else 'choice', '选择唯一明确的来源候选编号，不确定返回字符串 0。'
        schema = dict(type='string', enum=['0', *payload['candidates']])
    if batch:
        description += '按每个目标编号返回对应项。'
        fields = {k: (dict(type='string', enum=['0', *v['candidates']]) if tool == SELECT_CHAPTER else schema)
                  for k,v in payload['targets'].items()}
        schema = dict(type='object', properties=fields, required=list(fields), additionalProperties=False)
    return key, description, schema


def _valid(value, schema):
    if schema['type'] == 'object':
        return (isinstance(value, dict) and value.keys() == schema['properties'].keys()
                and all(_valid(v, schema['properties'][k]) for k,v in value.items()))
    if schema['type'] == 'array':
        return (isinstance(value, list) and 1 <= len(value) <= 6
                and all(isinstance(t, str) and 1 <= len(t.strip()) <= 64 for t in value))
    return isinstance(value, str) and value in schema['enum']


def _ask(llm, tool, payload, stats):
    key, description, schema = _schema(tool, payload)
    params = dict(type='object', properties={key:schema}, required=[key], additionalProperties=False)
    tools = [dict(type='function', function=dict(name=tool,description=description,parameters=params))]
    instruction = SKILL.read_text(encoding='utf8')
    start = perf_counter()
    stats['requests'] += 1
    step = dict(tool=tool, status='failed')
    stats['steps'].append(step)
    try:
        name, args = local_model.call_tool(payload, llm, instruction=instruction, tools=tools)
        if name != tool or not isinstance(args, dict) or set(args) != {key}:
            raise ValueError
        value = args[key]
        if not _valid(value, schema):
            raise ValueError
        step['status'] = 'ok'
        return value
    finally:
        step['ms'] = round((perf_counter()-start)*1000)


def _fits(rows):
    return len(rows) <= MAX_OPTIONS and len(json.dumps([meta for meta,_ in rows], ensure_ascii=False)) <= 6000


def discover(block, index, llm):
    rows, stats = _catalog(block, index)
    if not rows:
        return None, '未发现符合字段限定和单位要求的结构化来源，请人工核对。', stats
    target = _target(block)
    if not target:
        return None, '字段、表头或单位不适合模型查找，未发送。请人工核对。', stats
    try:
        if not _fits(rows):
            terms = _ask(llm, FIND, target, stats)
            aliases = {selector._name(term) for term in [*terms, target['target']]}
            rows = [row for row in rows if selector._name(row[0]['label']) in aliases]
            if not rows or not _fits(rows):
                return None, '同义标签没有定位到可核对的候选范围，请返回人工列表。', stats
        stats['shortlist'] = len(rows)
        candidates = {str(i): meta for i,(meta,_) in enumerate(rows,1)}
        result = _ask(llm, SELECT, dict(target, candidates=candidates), stats)
    except (ValueError, OSError, HTTPException):
        return None, '模型未返回有效工具调用，已停止自动查找。请返回人工列表。', stats
    if result == '0':
        return None, '模型未确认唯一的资料来源，请人工核对。', stats
    choice, message = _check(block, index, rows[int(result)-1][1])
    return choice, message, stats


def _check(block, index, choice):
    # Check the entire project, including conflicting rows from other sheets or formats.
    actual = selector.resolve(block, index, choice['rule'])
    if actual['status'] != 'ok' or any(actual[k] != choice[k] for k in ('source','value','rule')):
        return None, actual['message'] or '候选来源无法唯一复现，请人工核对。'
    if len(actual['candidates']) != 1:
        return None, '同一字段有多处来源，请手动指定正式版本。'
    return choice, '请核对原文件、位置、取值和单位。手动选用后才能保存。'


def _batch(targets, pools, index):
    """Keep per-target permissions and rendered values local, share one anonymous catalog."""
    files, ids, catalog, options = {}, {}, {}, {}
    for key, rows in pools.items():
        options[key] = {}
        for meta, choice in rows:
            origin = (choice['source'], tuple(choice['rule']['path']))
            ref = ids.setdefault(origin, str(len(ids)+1))
            if len(ids) > MAX_OPTIONS:
                return None, None
            if ref not in catalog:
                name = index.items[choice['source']]['name']
                catalog[ref] = dict(meta, file=files.setdefault(name, len(files)+1))
            options[key][ref] = choice
    payload = dict(targets={k:dict(targets[k], candidates=list(opts)) for k,opts in options.items()},
                   candidates=catalog)
    if len(json.dumps(payload, ensure_ascii=False)) > 6000:
        return None, None
    return payload, options


def discover_chapter(blocks, index, llm):
    """Return only locally verified suggestions. Bounded to one planning and one selection call."""
    stats = dict(requests=0, steps=[], fields=len(blocks))
    targets, pools, results = {}, {}, {}
    for i, block in enumerate(blocks, 1):
        key = str(i)
        target = _target(block)
        if not target:
            results[block['id']] = None, '字段或单位不适合模型查找，请人工核对。'
            continue
        rows, _ = _catalog(block, index, bounded=True)
        if not rows:
            results[block['id']] = None, '没有符合限定和单位的结构化来源。'
            continue
        targets[key], pools[key] = target, rows

    if not pools:
        return results, stats
    try:
        payload, options = _batch(targets, pools, index)
        if not payload:
            terms = _ask(llm, FIND_CHAPTER, dict(targets=targets), stats)
            pools = {}
            for key, aliases in terms.items():
                block = blocks[int(key)-1]
                names = dict.fromkeys(selector._name(t) for t in [targets[key]['target'], *aliases])
                rows, _ = _catalog(block, index, names=names, bounded=True)
                if rows and _fits(rows):
                    pools[key] = rows
                else:
                    results[block['id']] = None, '同义标签未缩小到可核对的范围，请人工指定来源。'
            payload, options = _batch(targets, pools, index)
        if not pools or not payload:
            for key in pools:
                results[blocks[int(key)-1]['id']] = None, '候选仍然过多，请逐项核对。'
            return results, stats
        stats['candidates'] = len(payload['candidates'])
        picks = _ask(llm, SELECT_CHAPTER, payload, stats)
    except (ValueError, OSError, HTTPException):
        for b in blocks:
            results.setdefault(b['id'], (None, '模型未返回有效建议，已停止查找，请手工核对。'))
        return results, stats
    counts = Counter(picks.values())
    for key, ref in picks.items():
        block = blocks[int(key)-1]
        if ref == '0':
            results[block['id']] = None, '模型无法确定唯一来源，请人工核对。'
        elif counts[ref] > 1:
            results[block['id']] = None, '多个字段指向同一处取值，请逐项核对。'
        else:
            results[block['id']] = _check(block, index, options[key][ref])
    return results, stats
