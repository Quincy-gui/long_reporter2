"""Rebuild an analysis from current labelled data without storing an old assertion."""
from hashlib import sha256
import re

from . import analysis_agent, analysis_facts, analysis_schema, derived_docx, docx_engine, mapping_selector
from .matching import key


def _fingerprint(label):
    return sha256(key(label).casefold().encode()).hexdigest()


def hint(text, title):
    """Keep the operation and exact-label fingerprints only. Directions must be recomputed."""
    text = key(text)
    if not text or docx_engine.NOTE.match(text) or docx_engine.CAPTION.match(text):
        return None
    subject = analysis_schema.METRIC.search(text) or analysis_schema.GROUP.search(text)
    judgement = re.search(r'显著|统计学|置信|判定|达标|合格|因果|阳性|阴性|significant|caused',text,re.I)
    if judgement or (subject and (analysis_schema.REQUIRES_RECORD.search(text)
                                 or re.search(r'归因|引起|因为|由于|显效',text))):
        return {'protected': True}
    if not (analysis_schema.CLAIM.search(text) or re.search(r'比较|倍数|fold|compare', text, re.I)
            or analysis_schema.SECTION.search(title) and analysis_schema.METRIC.search(text)):
        return None
    rule = analysis_schema.infer(text, analysis_schema.DOSES)
    if not rule['metrics'] and len(rule['groups']) < 2:
        return None
    # A separated or partly recognized interval is not permission to look up generic AUC.
    if any(m.casefold() in ('auc','auc0') for m in rule['metrics']) and re.search(
            r'(?<![a-z])AUC(?:\s*[\[(]?\s*(?:0|inf|last|∞)|0\s+[-–~])', text, re.I):
        rule['metrics'] = []
    rule['groups'] = [_fingerprint(g) for g in rule['groups']]
    rule['metrics'] = [_fingerprint(mapping_selector._label(m)[0]) for m in rule['metrics']]
    return dict(protected=False, **rule)


def available(b):
    return (b['part'] == docx_engine.MAIN and b['role'] == 'paragraph' and b['kind'] == 'text'
            and b['text'] == derived_docx.REVIEW and b.get('path') == [] and b.get('mode') == 'missing'
            and not (b.get('manual') or b.get('lockedConflict') or b.get('source') or b.get('value')
                     or 'analysis' in b or 'table' in b or b.get('figureNote') or b.get('derivedCaption')))


def mark(block, title):
    """Open the existing analysis editor for an unclaimed, sanitized body paragraph."""
    if not available(block):
        raise ValueError('仅可将未处理的空白正文段落标为结果分析。')
    analysis_schema.mark(block, title, force=True)
    a = block['analysis']
    # All derived paragraphs contain the same blank marker. Never share its signature.
    a['signature'] = _fingerprint(f"derived\0{title}\0{block['id']}")
    a['protected'] = bool((block.get('deriveAnalysis') or {}).get('protected'))
    a['template'] = '需要本次项目的直接依据' if a['protected'] else '按本项目组别和指标复算'
    block['templateHint'] = '须核对本项目的直接依据。' if a['protected'] else '请核对本项目分析规则、组别顺序、单位和来源。'


def current_rule(block, evidence):
    hint = block.get('deriveAnalysis')
    if hint and not hint['protected']:
        try:
            return _rule(hint,evidence)
        except ValueError:
            # No certain group-to-metric join. The reviewer can supply the comparison.
            return None


def _catalog(evidence):
    """Index only current, unambiguous group columns. Reuse this revision's evidence cache."""
    if hasattr(evidence, 'derived_groups'):
        return evidence.derived_groups
    catalog = {}
    # The facts index already validated the group column. Preserve spelling from the
    # displayed labels only; the calculator still checks every record for conflicts.
    for (group, metric), records in analysis_facts._lookup(evidence).items():
        if not group or not analysis_schema.METRIC.fullmatch(metric):
            continue
        cells = records[0][2]['cells']
        label = next(key(c['value']) for c in cells if key(c['header']).casefold() in analysis_facts._GROUP_HEADERS)
        for cell in cells:
            header = key(cell['header'])
            name, unit = mapping_selector._label(header)
            # AUC(inf) must not turn into bare AUC with a fictitious unit.
            if name == metric:
                display = header.rsplit('(', 1)[0].strip() if unit else header
                catalog[_fingerprint(group), _fingerprint(metric)] = label, display
                break
    evidence.derived_groups = catalog
    return catalog


def _rule(h, evidence):
    groups, metrics = h['groups'], h['metrics']
    if not (2 <= len(groups) <= 12 and 1 <= len(metrics) <= 8):
        raise ValueError('缺少明确的比较对象、指标或顺序。请手工指定本项目分析规则。')
    catalog = _catalog(evidence)
    if not all((g, m) in catalog for g in groups for m in metrics):
        raise ValueError('本次资料未在明确的组别列下找到全部指标。请核对组名、指标全称和区间。')
    return analysis_schema.validate(dict(h, groups=[catalog[g, metrics[0]][0] for g in groups],
                                        metrics=[catalog[groups[0], m][1] for m in metrics]))


def _table(source):
    location = source['location']
    table = location.rpartition('!')[0] if '!' in location else location.rpartition(' 第 ')[0]
    return source['name'], table


def propose(chapter, evidence):
    """A proposal never edits the live chapter and cannot approve its own results."""
    results = []
    for b in chapter['blocks']:
        h = b.get('deriveAnalysis')
        if not h or not available(b):
            continue
        item = dict(id=b['id'], kind='analysis', title=b['location']+' · 结果分析',
                    ready=False, changes={}, origin='', preview='')
        results.append(item)
        if h['protected']:
            item['preview'] = '涉及统计、判定或解释，须引用本项目的直接依据并人工核对。'
            continue
        try:
            rule = _rule(h, evidence)
        except ValueError as error:
            item['preview'] = str(error)
            continue
        block = b.copy()
        mark(block, chapter['title'])
        analysis_agent.calculate(block, evidence, rule=rule)
        a = block['analysis']
        origins = dict.fromkeys(f"{s['name']} {s['location']}" for s in a['sources'])
        item['origin'] = '、'.join(list(origins)[:6]) + (f' 等 {len(origins)} 处' if len(origins)>6 else '')
        if a['status'] != 'ok':
            item['preview'] = a['message']
        elif len({_table(s) for s in a['sources']}) != 1:
            item['preview'] = '分析依据分布在不同表中。请确认项目、组别和数据版本后手工复算。'
        else:
            item.update(ready=True, preview=block['value'], changes={b['id']:block})
    return results
