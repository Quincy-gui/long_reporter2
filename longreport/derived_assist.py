"""Preview once, then apply a selection to exactly the displayed draft revision."""
import json
from uuid import uuid4

from . import derived_analysis, derived_fields, derived_links, mapping_feedback as feedback
from . import mapping_selector, workflow as flow


def _preview(db, jid, chapter, evidence, llm):
    cid, seq = chapter['id'], chapter['seq']
    rows, notice = derived_fields.propose(chapter, evidence, llm)
    history = {r[0] for r in db.execute('SELECT digest FROM derived_media WHERE job=?', (jid,))}
    rows.extend(derived_links.propose(chapter, evidence, history))
    rows.extend(derived_analysis.propose(chapter, evidence))
    stamp = uuid4().hex
    # Save validated decisions only. The browser never submits a value, selector, or source.
    decisions = {r['id']:r for r in rows if r['ready']}
    changed = db.execute("""INSERT OR REPLACE INTO derived_previews(job,chapter,seq,stamp,decisions)
        SELECT job,id,seq,?,? FROM chapters WHERE job=? AND id=? AND seq=? AND state='draft'""",
        (stamp,flow.dumps(decisions),jid,cid,seq))
    if not changed.rowcount:
        raise ValueError('查找期间资料或章节已变化，请重新打开。')
    flow.log(db,jid,'derive.preview',cid,seq,dict(modelRequested=bool(llm),ready=len(decisions),total=len(rows)))
    return dict(stamp=stamp,notice=notice,rows=[
        {k:v for k,v in r.items() if k in ('id','kind','title','preview','origin','ready','source')} for r in rows])


def _apply(db, jid, chapter, evidence, request):
    cid, seq = chapter['id'],chapter['seq']
    ids = request.get('selection')
    if (not isinstance(ids,list) or not ids or not all(isinstance(i,str) for i in ids) or len(ids)!=len(set(ids))):
        raise ValueError('请勾选本次可用的建议，不可重复。')
    result = db.execute('SELECT decisions FROM derived_previews WHERE job=? AND chapter=? AND seq=? AND stamp=?',
                        (jid,cid,seq,request['stamp'])).fetchone()
    if not result:
        raise ValueError('当前建议已失效，请重新查找。')
    saved = json.loads(result[0])
    if not set(ids) <= saved.keys():
        raise ValueError('不能使用未命中或未核实的建议。')
    reason, reuse = request.get('reason',''), request.get('reuse') is True
    if not isinstance(reason,str) or len(reason)>600 or reuse and not reason.strip():
        raise ValueError('请核对处理说明，提交规则候选时必填，最多 600 字。')
    reason = reason.strip() or '已核对本次项目来源并选择填入草稿。'
    blocks = {b['id']:b for b in chapter['blocks']}
    signatures = feedback.targets(db,jid,chapter) if any(saved[i]['kind']=='field' for i in ids) else {}
    versions = feedback.versions(db, list(signatures.values()))
    trace = []
    changed = set()
    for bid in ids:
        item = saved[bid]
        touched = set(item.get('changes', {bid:None}))
        if changed.intersection(touched):
            raise ValueError('多条建议指向同一位置，请分别核对。')
        changed.update(touched)
        if item['kind']=='field':
            sig = signatures.get(bid)
            version, active = versions.get(sig,(0,[]))
            if active or reuse and not sig:
                raise ValueError('字段规则已更新或章名和字段不唯一，请重新生成或取消提交规则候选。')
            choice = mapping_selector.resolve(blocks[bid], evidence, item['rule'])
            if choice['status']!='ok' or choice['source']!=item['source'] or choice['value']!=item['preview']:
                raise ValueError('取数依据已变化，请重新查找。')
            feedback.assign(blocks[bid],choice,version,reason,reuse)
        else:
            for target, update in item['changes'].items():
                blocks[target].update(update, reason=reason)
        trace.append(dict(block=bid,kind=item['kind'],source=item.get('source',''),rule=item.get('rule')))
    flow.persist(db,jid,chapter,'derive.apply',dict(items=trace,reason=reason,reuse=reuse))
    return flow.view(chapter,evidence)


def assist(db, jid, cid, request, llm=None):
    apply = 'stamp' in request or 'selection' in request
    if apply and not db.in_transaction:
        db.execute('BEGIN IMMEDIATE')
    chapter = flow.chapter(db,jid,cid)
    if ('turns' not in chapter or chapter['state']!='draft' or request.get('seq')!=chapter['seq']):
        raise ValueError('请重新打开新课题已生成、待审批的最新章节。')
    evidence = flow.index(db,jid)
    if apply:
        if not isinstance(request.get('stamp'),str):
            raise ValueError('请先查找填充建议。')
        return _apply(db,jid,chapter,evidence,request)
    model = request.get('model') is True
    if model and not (llm and llm['enabled']):
        raise ValueError('未启用模型辅助，请使用本地查找。')
    return _preview(db,jid,chapter,evidence,llm if model else None)
