"""Value-free layout hints and exact joins to new project figures and rectangular tables."""
from collections import Counter, defaultdict
from hashlib import sha256
import re

from . import analysis_facts, derived_analysis, derived_docx, docx_engine, figure_rules, mapping_selector, matching
from .matching import key


def _signature(text):
    return sha256(key(text).encode()).hexdigest() if text else ''


def _tables(blocks):
    tables = defaultdict(list)
    for b in blocks:
        if b['part'] == docx_engine.MAIN and 'table' in b:
            tables[b['table']].append(b)
    return tables.values()


def _table_hint(cells, visible):
    rows = max(b['row'] for b in cells)
    cols = max(b['col'] for b in cells)
    if (min(rows,cols)<2 or len(cells) != rows*cols or
            any(b['text'] != derived_docx.REVIEW or (b['row']-1)*cols+b['col'] != n
                for n,b in enumerate(cells,1))):
        return
    headers = [visible.get(b['paragraph'],'') for b in cells[:cols]]
    if key(headers[0]).casefold() not in analysis_facts._GROUP_HEADERS | {'项目','项目名','参数','parameter','field','name','样品编号','sample id'}:
        return
    labels = [visible.get(b['paragraph'],'') for b in cells[cols::cols]]
    if not all(headers+labels) or any(len(set(map(key, values))) != len(values) for values in (headers, labels)):
        return
    cells[0]['deriveTable'] = dict(headers=list(map(_signature,headers)), labels=list(map(_signature,labels)))


def describe(chapters, visible):
    """Read transient visible text only at compilation. Nothing from it is rendered or searched as evidence."""
    refs = Counter()
    for chapter in chapters:
        blocks = chapter['blocks']
        for cells in _tables(blocks):
            _table_hint(cells,visible)
        body = {b['paragraph']:b for b in blocks if b['part']==docx_engine.MAIN and 'table' not in b}
        for p, pic in body.items():
            if pic['kind']!='image':
                continue
            titles = [i for i in (p-1,p+1) if i in body and docx_engine.CAPTION.match(visible.get(i,''))]
            notes = [i for i in (p+1,p+2) if i in body and docx_engine.NOTE.match(visible.get(i,''))]
            if len(titles)!=1 or len(notes)>1:
                continue
            title = body[titles[0]]
            note = body[notes[0]] if notes else None
            if (title['text']!=derived_docx.REVIEW or note and note['text']!=derived_docx.REVIEW or
                    not re.fullmatch(r'(?s).{1,240}',visible[titles[0]])):
                continue
            title['derivedCaption'] = True
            if note:
                note['derivedCaption'] = True
            signature = _signature(visible[titles[0]])
            refs[signature] += 1
            pic['deriveFigure'] = dict(title=signature,captionId=title['id'],noteId=note['id'] if note else '')
        for p,b in body.items():
            if b['role']=='paragraph' and b['text']==derived_docx.REVIEW and not b.get('derivedCaption'):
                hint = derived_analysis.hint(visible.get(p,''), chapter['title'])
                if hint:
                    b['deriveAnalysis'] = hint
                    b['templateHint'] = '请查找本次分析建议，或标为结果分析后指定依据并复算。'
    for c in chapters:
        for b in c['blocks']:
            if 'deriveFigure' in b and refs[b['deriveFigure']['title']]!=1:
                del b['deriveFigure']


def _unfilled(b):
    return b['mode']=='missing' and not (b.get('manual') or b.get('source') or b.get('analysis') or b.get('mapping'))


def _pictures(blocks, evidence, history):
    frames = [pic for pic in blocks if pic['kind']=='image' and _unfilled(pic)]
    if not frames:
        return
    if not hasattr(evidence,'derived_titles'):
        evidence.derived_titles = {_signature(title):items for title,items in figure_rules._images(evidence).items()}
    by_id = {b['id']:b for b in blocks}
    for pic in frames:
        row = dict(id=pic['id'],kind='figure',ready=False,origin='',title=pic['location']+' · 图框')
        link = pic.get('deriveFigure')
        if not link:
            yield dict(row,preview='缺少唯一且完整的图题，请指定原图或 PDF 页。')
            continue
        cap, note = by_id[link['captionId']], by_id.get(link['noteId'])
        items = evidence.derived_titles.get(link['title'],[])
        if len(items)!=1 or items[0].get('review'):
            yield dict(row,preview='没有命中同名图题。' if not items else '图题重复或包含复杂图形，请查看原件。')
            continue
        item = items[0]
        row.update(origin=item['name']+' · '+item['location'],title=item['caption']+' · '+pic['location'])
        text = item.get('note','')
        if not _unfilled(cap) or (note and not _unfilled(note)):
            yield dict(row,preview='图题或注释已有人工处理，请逐项复核。')
        elif item.get('digest') in history:
            yield dict(row,preview='图片与历史母版相同，请核实项目归属。')
        elif bool(note)!=bool(text) or re.search(r'[\x00-\x1f]',text+item['caption']):
            yield dict(row,preview='注释缺失、存在多条或没有可写入的位置，请逐项核对。')
        elif not figure_rules._REF.match(key(item['caption'])):
            yield dict(row,preview='图号无法核对，请手工指定来源。')
        else:
            rule = dict(path=['figure',key(item['caption'])],format=figure_rules._format(item),
                        note=figure_rules._note(text),captionId=cap['id'],noteId=link['noteId'],history=[])
            shared = dict(source=item['id'],mode='auto',assisted='figure',manual=False)
            changes = {pic['id']:dict(shared,figureRule=rule,caption=item['caption'],note=text),
                       cap['id']:dict(shared,role='caption',value=item['caption'],figureNote=True)}
            if note:
                changes[note['id']] = dict(shared,value=text,figureNote=True)
            preview = text or '该图无注释。'
            if rule['format']=='pdf':
                preview = '整页引用，核对原页题注是否重复。'+preview
            yield dict(row,source=item['id'],ready=True,preview=preview,changes=changes)


def _sheets(evidence):
    """Group each source row by document and sheet/table, with an explicit header row."""
    if hasattr(evidence,'derived_sheets'):
        return evidence.derived_sheets
    groups = defaultdict(list)
    for item in evidence.items.values():
        if not item.get('cells'):
            continue
        loc = item['location']
        group = loc.rpartition('!')[0] if '!' in loc else loc.rpartition(' 第 ')[0]
        if group:
            groups[item['digestFile'],group].append(item)
    result = defaultdict(list)
    for items in groups.values():
        headers = [item for item in items if all(not c['header'] for c in item['cells'])]
        for header in headers:
            labels = [_signature(c['value']) for c in header['cells']]
            result[labels[0]].append((items,header,labels))
    evidence.derived_sheets = result
    return result


def _matrix(shape, evidence):
    names, keys = shape['headers'], shape['labels']
    options = [(items,h,labels) for items,h,labels in _sheets(evidence).get(names[0],[])
               if set(names[1:]) & set(labels[1:])]
    if len(options)!=1:
        raise ValueError('未找到对应表头。' if not options else '有多个表可能对应，请核对工作表和版本。')
    items, header, labels = options[0]
    if set(labels)!=set(names) or len(labels)!=len(names) or any(item.get('review') for item in items):
        raise ValueError('表头、列数或可见性不一致，请人工核对。')
    columns = [labels.index(name) for name in names]
    source = {}
    for item in items:
        if item is header:
            continue
        cells = item['cells']
        if ([_signature(c['header']) for c in cells]!=labels or
                any(not c['value'].strip() or re.search(r'[\x00-\x1f]',c['value']) for c in cells)):
            raise ValueError('存在缺项或多行单元格，请逐项核对。')
        label = _signature(cells[0]['value'])
        if label in source:
            raise ValueError('行键重复，不能自动填表。')
        source[label] = item
    if set(source)!=set(keys):
        raise ValueError('当前资料的组别或行键发生变化，请人工核对。')
    values = []
    for item in [header]+[source[k] for k in keys]:
        row = [item['cells'][i]['value'] for i in columns]
        if values:
            units = [key(v) for h,v in zip(values[0][1],row) if key(h).casefold() in analysis_facts._UNIT_HEADERS]
            for h,v in zip(values[0][1][1:],row[1:]):
                if key(h).casefold() in analysis_facts._UNIT_HEADERS:
                    continue
                _, unit = mapping_selector._label(h)
                known = {u for u in [unit,matching.unit(v),*units] if u}
                if len(known)>1 or units and (len(units)!=1 or len(row)!=3):
                    raise ValueError('单位列或数值单位无法核实，请检查原始资料。')
        values.append((item,row))
    return values


def _table(cells,evidence):
    first = cells[0]
    result = dict(id=first['id'],kind='table',title=f"表 {first['table']} · {len(cells)} 个单元格",ready=False,origin='')
    if not first.get('deriveTable') or not all(_unfilled(b) for b in cells):
        return dict(result,preview='缺少明确的表头和行键，或已有人工编辑，请单独核对。')
    try:
        rows = _matrix(first['deriveTable'], evidence)
    except ValueError as error:
        return dict(result,preview=str(error))
    changes = {}
    unit_col = next((i for i,h in enumerate(rows[0][1]) if key(h).casefold() in analysis_facts._UNIT_HEADERS),None)
    for b in cells:
        r,c = b['row']-1,b['col']-1
        item,row = rows[r]
        update = dict(mode='auto',value=row[c],source=item['id'],manual=False,assisted='table')
        if r and c:
            update['path'] = ['table',key(rows[0][1][0]),key(row[0]),key(rows[0][1][c])]
            if unit_col is not None and c!=unit_col:
                update['rowUnit'] = key(row[unit_col])
        else:
            update['derivedLabel'] = row[c]
        changes[b['id']] = update
    header = rows[0][0]
    locations = '、'.join(item['location'] for item,_ in rows[:5])
    if len(rows)>5:
        locations += f' 等 {len(rows)} 行，逐格出处见草稿'
    return dict(result,ready=True,changes=changes,origin=header['name']+' · '+locations,
                preview='\n'.join(' | '.join(row) for _,row in rows))


def propose(chapter, evidence, history):
    blocks = chapter['blocks']
    results = [_table(cells,evidence) for cells in _tables(blocks) if any(_unfilled(b) for b in cells)]
    results.extend(_pictures(blocks, evidence, history))
    return results


def reset(b):
    """Invalidate the complete bundle when inputs change, including caption and row labels."""
    if 'assisted' not in b:
        return
    for attr in ('assisted','derivedLabel','rowUnit','figureRule','figureNote','mapping'):
        b.pop(attr,None)
    if b.get('derivedCaption'):
        b['role'] = 'paragraph'
    if b['kind']=='image':
        b.update(caption='',note='')
    b.update(path=[],manual=False,mode='missing',source='',reason='',value='',lockedConflict=False)


def relink(pic, blocks, evidence):
    """Changing the picture must not silently leave the previous title or note."""
    rule = pic['figureRule']
    caption, note = blocks[rule['captionId']], blocks.get(rule['noteId'])
    item = evidence.items.get(pic['source'])
    text = item.get('note','') if item else ''
    if (not item or key(item.get('caption',''))!=rule['path'][1] or bool(note)!=bool(text)
            or '\n' in text or '\r' in text):
        reset(caption)
        if note:
            reset(note)
        pic.pop('figureRule')
        pic.pop('assisted')
        pic.update(caption='',note='')
        return
    pic.update(caption=item['caption'],note=text)
    caption.update(source=item['id'],value=item['caption'],manual=False,mode='auto',reason='')
    if note:
        note.update(source=item['id'],value=text,manual=False,mode='auto',reason='')
    rule.update(note=figure_rules._note(text),format=figure_rules._format(item))
