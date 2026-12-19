"""Only the saved field label leaves the workstation. All candidates require review."""
from http.client import HTTPException
from pathlib import Path
import re
from time import perf_counter

from . import derived_fields, local_model, matching


SKILL = Path(__file__).parent / 'skills/evidence-retrieval/SKILL.md'
TOOLS = [{'type': 'function', 'function': {
    'name': 'find_evidence',
    'description': '按同义词在本次资料中找原文，未命中时可按需做本地语义检索。',
    'parameters': {
        'type': 'object', 'additionalProperties': False, 'required': ['terms', 'semantic'],
        'properties': {
            'terms': {'type': 'array', 'minItems': 1, 'maxItems': 4, 'uniqueItems': True,
                      'items': {'type': 'string', 'minLength': 2, 'maxLength': 48}},
            'semantic': {'type': 'boolean'},
        },
    },
}}]


def eligible(block):
    path = block.get('path')
    return (block.get('mode') == 'missing' and block.get('kind') == 'text'
            and isinstance(path, list) and len(path) == 2 and path[0] == 'field'
            and not block.get('lockedConflict') and not block.get('candidates') and not block.get('source')
            and not any(k in block for k in ('analysis', 'deriveAnalysis', 'mapping', 'pairedRule'))
            and derived_fields._language(path[-1]) is not None)


def _plan(label, llm):
    name, args = local_model.call_tool({'field': label}, llm,
                                       instruction=SKILL.read_text(encoding='utf8'), tools=TOOLS)
    if (name != 'find_evidence' or not isinstance(args, dict) or set(args) != {'terms', 'semantic'}
            or not isinstance(args['semantic'], bool) or not isinstance(args['terms'], list)
            or not 1 <= len(args['terms']) <= 4):
        raise ValueError
    terms = []
    for raw in args['terms']:
        if not isinstance(raw, str) or not re.fullmatch(r'[a-zA-Z\u4e00-\u9fff ]{2,48}', raw):
            raise ValueError
        term = raw.strip().casefold()
        if len(term) < 2 or term in terms:
            raise ValueError
        terms.append(term)
    return list(dict.fromkeys([label.casefold(), *terms])), args['semantic']


def _keywords(index, terms):
    # Search all phrases in one pass. A filename or sheet name alone isn't a match.
    hits = []
    for item in index.items.values():
        if item['kind'] == 'text':
            body = item['text'].casefold()
            if any(term in body for term in terms):
                hits.append(matching.describe(item))
                if len(hits) == 8:
                    break
    return hits


def _lookup(index, label, settings, steps):
    start = perf_counter()

    def record(tool, status, count=0):
        nonlocal start
        now = perf_counter()
        steps.append(dict(tool=tool, status=status, count=count, ms=round((now - start)*1000)))
        start = now

    try:
        terms, semantic = _plan(label, settings['llm'])
    except (ValueError, OSError, HTTPException):
        record('find_evidence', 'failed')
        return [], '模型未返回可用的补查计划，请手动查找来源。'
    record('find_evidence', 'planned')
    hits = _keywords(index, terms)
    record('keywords', 'candidates' if hits else 'miss', len(hits))
    if hits:
        return hits, '关键词候选最多显示 8 条，请核对字段含义、单位和原件。'
    if not semantic or not (settings['embedding']['enabled'] or settings['reranker']['enabled']):
        return [], '关键词未命中，未执行语义查找。请人工核对或补充资料。'
    try:
        from . import retrieval
        result = retrieval.search(index, ' '.join(terms), 0, settings['embedding'], settings['reranker'])
    except (RuntimeError, ImportError, OSError, ValueError):
        record('semantic', 'failed')
        return [], '关键词未命中，本地语义查找不可用。请人工核对。'
    hits = result['items'][:8]
    record('semantic', 'candidates' if hits else 'miss', len(hits))
    if not hits:
        return [], '两种查找均未命中，请人工核对或补充资料。'
    return hits, '关键词未命中。相近候选可能不包含答案，请逐项核对原件。'


def investigate(db, jid, cid, request, settings):
    from . import workflow as flow

    if request.get('confirmed') is not True or not settings['llm']['enabled']:
        raise ValueError('请先启用模型并确认本次补查。')
    flow.scope(db, jid)
    chapter = flow.chapter(db, jid, cid)
    seq = chapter['seq']
    if chapter['state'] != 'draft' or type(request.get('seq')) is not int or request['seq'] != seq:
        raise ValueError('请打开本章的最新草稿再补查。')
    block = flow.required(next((b for b in chapter['blocks'] if b['id'] == request.get('block')), None))
    if not eligible(block):
        raise ValueError('仅支持没有匹配来源的普通中英文字段，请人工核对该项。')
    index = flow.index(db, jid)
    if not any(item['kind'] == 'text' for item in index.items.values()):
        raise ValueError('当前资料没有可检索的文字，请核对原图或补充资料。')
    steps = []
    hits, warning = _lookup(index, block['path'][-1], settings, steps)
    # Serialize the version check and audit only after the model and local ranking complete.
    if not db.in_transaction:
        db.execute('BEGIN IMMEDIATE')
    valid = db.execute("SELECT 1 FROM chapters WHERE job=? AND id=? AND seq=? AND state='draft'",
                       (jid, cid, seq)).fetchone()
    if not valid:
        hits, warning = [], '补查期间章节或资料已更新，结果已丢弃，请重新打开本章。'
    for item in hits:
        if '需复核' not in item['location']:
            item['location'] += ' · 候选，需复核'
    flow.log(db, jid, 'evidence.investigate', cid, seq, dict(block=block['id'], steps=steps, stale=not valid))
    return dict(items=hits, total=len(hits), warning=warning)
