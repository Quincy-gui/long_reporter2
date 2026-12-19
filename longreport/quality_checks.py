"""Local, read-only checks on the values about to be written to the report."""
from collections import Counter, defaultdict
import json
import re

from . import docx_engine, figure_rules, matching, quality_values


_ID_LABEL = re.compile(r'(?:项目|课题|研究|试验|报告)(?:编号|号)|(?:project|study|report)\s*(?:id|code|number|no\.?)', re.I)
_ID_TOKEN = re.compile(r'(?<![A-Za-z0-9_-])[A-Za-z0-9][A-Za-z0-9_./-]{1,62}[A-Za-z0-9](?![A-Za-z0-9_-])')
_REFERENCE_VERB = re.compile(r'\s*(?:显示|列出|给出|表明|所示|所列|中[的可]|shows?\b|lists?\b|presents?\b)', re.I)
OPEN = {'missing': '缺项未处理，请补充证据或申请留空。', 'conflict': '证据冲突，须核实并选定有效来源。',
        'review': '结果分析尚待人工确认。'}


def placeholder(b):
    if b['kind'] != 'text' or b['mode'] in OPEN:
        return False
    text = matching.blank_text(b) if b['mode'] == 'blank' else b['value']
    return '{{' in text and bool(matching.SLOT.search(text))


def _identifier(block):
    path = block.get('path')
    if not path or path[0] != 'field' or not _ID_LABEL.fullmatch(path[1]):
        return None
    name = matching.key(path[1]).casefold()
    before = matching.PAIR.fullmatch(block['text'])
    after = matching.PAIR.fullmatch(block['value'])
    old = matching.key(before[3]) if before else ''
    value = matching.key(after[3] if after else block['value'])
    return name, old, value


def _summary(blocks):
    """No evidence text, source files or page pixels are kept in the cross-chapter cache."""
    identifiers, previous, captions = [], set(), Counter()
    for b in blocks:
        if b['kind'] != 'text' or b['mode'] in OPEN or b['mode'] == 'blank':
            continue
        if b['role'] == 'caption' and b['part'] == docx_engine.MAIN:
            text = matching.key(b['value'])
            m = figure_rules._REF.match(text)
            if m and not _REFERENCE_VERB.match(text, m.end()):
                captions[figure_rules._ref(m)] += 1
        item = _identifier(b)
        if item:
            name, old, value = item
            if value:
                identifiers.append((name, value, b['id']))
            if old != value and _ID_TOKEN.fullmatch(old) and not old.isdecimal():
                previous.add(old)
    return dict(identifiers=identifiers, previous=previous, captions=captions, facts=quality_values.facts(blocks))


def _chapters(db, jid, chapter, evidence, cacheable):
    # The evidence index is already scoped by database, report and input revision.
    # Discard the prior summary as soon as its chapter revision changes.
    cache = vars(evidence).setdefault('quality_summaries', {}) if cacheable else {}
    summaries, pending = {}, 0
    for row in db.execute('SELECT id,title,state,seq FROM chapters WHERE job=? ORDER BY id', (jid,)):
        cid = row['id']
        if row['state'] == 'pending':
            pending += 1
            continue
        saved = cache.get(cid)
        if not saved or saved[0] != row['seq']:
            if cid == chapter['id']:
                blocks = chapter['blocks']
            else:
                content = db.execute('SELECT content FROM chapters WHERE job=? AND id=?', (jid,cid)).fetchone()[0]
                blocks = json.loads(content)['blocks']
            saved = cache[cid] = (row['seq'], _summary(blocks))
        summaries[cid] = (row['title'], saved[1])
    return summaries, pending


def _picture(b, paragraphs, evidence):
    if b['mode'] == 'fixed':
        return '仍使用参考报告的图片，请核对是否适用于本项目。'
    image = evidence.items.get(b.get('source'))
    if not image:
        return ''
    if b.get('digest') and b['digest'] == image.get('digest'):
        return '图片与参考报告相同，请确认所选版本。'
    for field, title in (('caption', '题注'), ('note', '注释')):
        linked = paragraphs.get((b['part'], b.get(field+'At')))
        if linked is not None and (field == 'note' or image.get(field)):
            expected = image.get(field, '')
            if field == 'caption' and b.get('figureRule', {}).get('path') == ['figure', matching.key(expected)]:
                expected = b['caption']
            if matching.key(linked) != matching.key(expected):
                return f'图片的{title}与所选来源不一致，请对照原件。'
    return ''


def inspect(db, jid, chapter, evidence, cacheable):
    cid, blocks = chapter['id'], chapter['blocks']
    summaries, pending = _chapters(db, jid, chapter, evidence, cacheable)
    current = summaries[cid][1]
    by_id = {b['id']: b for b in blocks}
    issues = []

    def add(code, bid, message, level='review'):
        b = by_id.get(bid)
        issues.append(dict(code=code, level=level, chapter=cid, title=chapter['title'],
                           block=bid, location=b['location'] if b else '', message=message))

    captions, previous, identifiers = Counter(), set(), defaultdict(dict)
    for other, (title, summary) in summaries.items():
        captions.update(summary['captions'])
        previous.update(summary['previous'])
        for name, value, _ in summary['identifiers']:
            identifiers[name].setdefault(value, other)
        if current['facts']:
            peer = None if other == cid else summary['facts']
            if peer is not None and not peer:
                continue
            for code, bid, message in quality_values.differences(current['facts'], peer):
                add(code, bid, message if other == cid else f'与第 {other} 章「{title}」对照，{message}')

    for name, value, bid in current['identifiers']:
        values = identifiers[name]
        if len(values) > 1:
            other_value, other = next((v, ch) for v, ch in values.items() if v != value)
            add('identifier', bid, f'「{name}」为 {value}，第 {other} 章另有 {other_value}，请核对项目范围。')
    paragraphs = {(b['part'], b['paragraph']): b['value'] for b in blocks if b['kind']=='text'}
    for b in blocks:
        bid = b['id']
        if b['mode'] in OPEN:
            add(b['mode'], bid, OPEN[b['mode']], 'block')
            continue
        if b['mode'] == 'blank':
            continue
        if b['kind'] == 'image':
            note = _picture(b, paragraphs, evidence)
            if note:
                add('picture', bid, note)
            continue
        text = b['value']
        if placeholder(b):
            add('placeholder', bid, '仍有未替换的字段占位符，请修改后再审批。', 'block')
        old = next((m[0] for m in _ID_TOKEN.finditer(text) if m[0] in previous), None) if previous else None
        if old:
            add('history', bid, f'此处仍出现参考报告编号「{old}」，请核对本项目编号。')
        elif b.get('manual') and 'path' in b and text == b['text'] and not b['source']:
            add('history', bid, '本项沿用参考报告内容，未关联本项目来源，请核对。')
        if b['part'] != docx_engine.MAIN or b['role'] not in ('caption', 'paragraph'):
            continue
        for ref in dict.fromkeys(figure_rules._ref(m) for m in figure_rules._REF.finditer(matching.key(text))):
            count = captions[ref]
            if count == 0:
                add('reference', bid, f'在已生成章节中未找到「{ref}」的题注，请核对引用。')
            elif count > 1:
                add('reference', bid, f'「{ref}」对应 {count} 处题注，请核对编号。')
    return dict(seq=chapter['seq'], checked=len(summaries), pending=pending, issues=issues)
