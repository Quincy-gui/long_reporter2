"""Insert only the requested appendix blocks, in source order, into the final Word copy."""
from collections import defaultdict
from io import BytesIO
from pathlib import PurePosixPath
import re
from zipfile import ZipFile, ZIP_DEFLATED

from lxml import etree as ET
from PIL import Image

from . import docx_engine as doc, sources
from .derived_docx import PIC, REL, RELS, WP
from .docx_engine import A, CT, MAIN, R, TYPES, W
from .pk_paths import matches
from .pk_values import _paths


_NUMBER = re.compile(r'(?:变更|修订|amend(?:ment)?)(?:单|方案)?[ ._#-]*(?:no\.?|第|编号)?[ ._#-]*(\d{1,6})(?!\d)', re.I)
_LABELS = {'coa_standard':'对照品证书', 'coa_test':'受试药证书', 'amendment_pdf':'方案变更',
           'protocol_pdf':'试验方案', 'pk_param':'PK Param', 'pk_conc':'PK Conc',
           'bw':'BW', 'co':'CO', 'do':'DO', 'method':'生物分析方法',
           'formulation':'制剂分析', 'chromatogram':'色谱图'}
_CAPTIONS = {'附录A1':'表 A1 体重', '附录A2':'表 A2 笼旁观察', '附录A3':'表 A3 详细临床观察'}
_IMAGE_SUFFIXES = ('.png','.jpg','.jpeg')
_HEADERS = {'day':{'day','studyday','天','天数','试验天','试验日','天次','日程'},
            'group':{'group','groupno.','groupid','组别','组号','组'},
            'route':{'route','给药途径','给药方式'},'dose':{'dose','剂量','给药剂量'}}
_DATE = re.compile(r'(?:(?<![a-z])day\s*[-+]?\d+|第\s*[-+]?\d+\s*天)(?![\d.])',re.I)
_GROUP = re.compile(r'(?:(?<![a-z])g(?:roup)?\s*\d+|第\s*\d+\s*组)',re.I)


def _number(value, group=False):
    pattern = r'(?:g(?:roup)?|第)?(\d+)组?' if group else r'(?:d(?:ay)?|第)?([-+]?\d+)天?'
    match = re.fullmatch(pattern, re.sub(r'\s+','',value),re.I)
    return match[1] if match else ''


def _columns(item):
    result = {}
    for cell in item.get('cells',[]):
        heading = re.sub(r'\s+','',cell['header']).casefold()
        for name,labels in _HEADERS.items():
            if heading in labels:
                result[name] = cell['value'] if name not in result else ''
    return result


def _lookup(documents, rules, role, key, required):
    """Only a single unambiguous table from one named source can supply notes."""
    spec = rules['sources'].get(role)
    paths = _paths([p for p in documents if spec and matches(p,spec)], role)
    if len(paths)!=1:
        return {},''
    result, locations = {},set()
    for item in documents[paths[0]]:
        cols = _columns(item)
        if not required <= cols.keys():
            continue
        if item.get('review') or any(not cols[k] for k in required):
            return {},''
        pos = item['location']
        locations.add(pos.rsplit('!',1)[0] if '!' in pos else pos.split(' 第 ')[0])
        ident = _number(cols[key],key=='group')
        if ident:
            result[ident] = cols if ident not in result else None
    if len(locations)!=1:
        return {},''
    return result,paths[0]+' · '+locations.pop()


def _notes(rows, batch, plan):
    """Return no notes if any row has an unresolved day, group or regimen."""
    lines = {}
    for item in rows[1:]:
        cols = _columns(item)
        day = _number(cols.get('day',''))
        entry = batch.get(day)
        if not entry:
            return ''
        group = _number(entry['group'],True)
        regimen = plan.get(group)
        if not regimen or ('group' in cols and _number(cols['group'],True)!=group):
            return ''
        lines[day] = '，'.join([cols['day'],entry['group'],regimen['route'],regimen['dose']])
    return '；'.join(lines.values())


def _figure_group(path, caption, note, batch):
    context = PurePosixPath(path).stem if path.lower().endswith(_IMAGE_SUFFIXES) else caption+' '+note
    dates = _DATE.findall(context)
    if len(dates)!=1:
        return ''
    entry = batch.get(_number(dates[0]))
    group = _number(entry['group'],True) if entry else ''
    if not group or any(_number(g,True)!=group for g in _GROUP.findall(context)):
        return ''
    return '组别：'+entry['group']+'（'+dates[0]+'）'


def _select(files, spec, mode, role):
    names = [name for name in files if matches(name, spec)]
    if mode == 'tables':
        paths = [p for p in names if p.lower().endswith(('.xlsx','.docx'))]
    else:
        paths = [p for p in names if p.lower().endswith('.pdf')]
        if not paths and mode == 'images':
            paths = names
    if not paths and role != 'amendment_pdf':
        raise ValueError('缺少可用的' + ('表格' if mode == 'tables' else '图片或 PDF' if mode == 'images' else ' PDF'))
    if len(paths) <= 1:
        return paths
    if mode == 'images' and all(p.lower().endswith(_IMAGE_SUFFIXES) for p in paths):
        series = [re.fullmatch(r'(.+?)(\d{1,6})',p.rsplit('.',1)[0]) for p in paths]
        if all(series) and len({m[1] for m in series}) == 1:
            ordered = {int(m[2]):p for m,p in zip(series,paths)}
            if len(ordered) == len(paths):
                return [ordered[k] for k in sorted(ordered)]
        raise ValueError('图片序号不明确，未自动插入')
    if role != 'amendment_pdf':
        raise ValueError('存在多份候选，未自动选用')
    ordered = {}
    for path in paths:
        numbers = _NUMBER.findall(PurePosixPath(path).stem)
        if len(numbers) != 1 or int(numbers[0]) in ordered:
            raise ValueError('变更顺序不明或编号重复，未插入变更文件')
        ordered[int(numbers[0])] = path
    return [ordered[k] for k in sorted(ordered)]


def _size(section):
    """Convert the section's printable area in twips to DrawingML units."""
    def value(part, field, default):
        node = section.find(part) if section is not None else None
        return int(node.get(W+field,default)) if node is not None else default
    w = value(W+'pgSz','w',11906) - value(W+'pgMar','left',1440) - value(W+'pgMar','right',1440)
    h = value(W+'pgSz','h',16838) - value(W+'pgMar','top',1440) - value(W+'pgMar','bottom',1440)
    return max(1,w-80)*635, max(1,h-640)*635


def _graphic(data, bounds, number, page_break):
    with Image.open(BytesIO(data),formats=('PNG','JPEG')) as image:
        width,height = image.size
    scale = min(bounds[0]/width,bounds[1]/height)
    cx,cy = str(round(width*scale)),str(round(height*scale))
    p = ET.Element(W+'p')
    props = ET.SubElement(p,W+'pPr')
    if page_break:
        ET.SubElement(props,W+'pageBreakBefore')
    ET.SubElement(props,W+'spacing',{W+'before':'0',W+'after':'0',W+'line':'240',W+'lineRule':'auto'})
    ET.SubElement(props,W+'jc',{W+'val':'center'})
    inline = ET.SubElement(ET.SubElement(ET.SubElement(p,W+'r'),W+'drawing'),WP+'inline')
    ET.SubElement(inline,WP+'extent',cx=cx,cy=cy)
    attr = dict(id=str(number),name=f'Appendix {number}')
    ET.SubElement(inline,WP+'docPr',**attr)
    graphic = ET.SubElement(inline,A+'graphic')
    picture = ET.SubElement(ET.SubElement(graphic,A+'graphicData',uri=PIC[1:-1]),PIC+'pic')
    props = ET.SubElement(picture,PIC+'nvPicPr')
    ET.SubElement(props,PIC+'cNvPr',**attr)
    ET.SubElement(props,PIC+'cNvPicPr')
    fill = ET.SubElement(picture,PIC+'blipFill')
    ET.SubElement(fill,A+'blip',{R+'embed':f'rPk{number}'})
    ET.SubElement(ET.SubElement(fill,A+'stretch'),A+'fillRect')
    shape = ET.SubElement(picture,PIC+'spPr')
    transform = ET.SubElement(shape,A+'xfrm')
    ET.SubElement(transform,A+'off',x='0',y='0')
    ET.SubElement(transform,A+'ext',cx=cx,cy=cy)
    ET.SubElement(ET.SubElement(shape,A+'prstGeom',prst='rect'),A+'avLst')
    return p


def _paragraph(text):
    p = ET.Element(W+'p')
    ET.SubElement(ET.SubElement(p,W+'r'), W+'t').text = text
    return p


def _table(items, role, width):
    """Never flatten unrelated worksheets, merged cells, cached formulas or sparse columns."""
    groups = defaultdict(list)
    for item in items:
        if item.get('cells'):
            location = item['location']
            table = location.rsplit('!',1)[0] if '!' in location else location.split(' 第 ')[0]
            groups[table].append(item)
    if len(groups) > 1:
        groups = {k:v for k,v in groups.items() if re.sub('[ _-]+','',k.casefold())==role.replace('_','')}
    if len(groups)!=1:
        raise ValueError('未找到唯一对应的规则表格')
    name,rows = next(iter(groups.items()))
    header = [c['value'] for c in rows[0]['cells']]
    cols = len(header)
    if not (2<=cols<=63 and len(rows)>=2 and len(set(header))==cols):
        raise ValueError('表头或行列结构不明确')
    table = ET.Element(W+'tbl')
    props = ET.SubElement(table,W+'tblPr')
    ET.SubElement(props,W+'tblW',{W+'type':'pct', W+'w':'5000'})
    borders = ET.SubElement(props,W+'tblBorders')
    for edge in ['top','bottom','insideH']:
        ET.SubElement(borders,W+edge,{W+'val':'single',W+'sz':'4'})
    grid = ET.SubElement(table,W+'tblGrid')
    for _ in header:
        ET.SubElement(grid,W+'gridCol',{W+'w':str(width//635//cols)})
    for i,row in enumerate(rows):
        cells = row['cells']
        if row.get('review') or (i and [c['header'] for c in cells]!=header):
            raise ValueError('表格含合并、公式缓存、特殊格式或行列未对齐，未自动复制')
        tr = ET.SubElement(table,W+'tr')
        if not i:
            ET.SubElement(ET.SubElement(tr,W+'trPr'),W+'tblHeader')
        for cell in cells:
            tc = ET.SubElement(tr,W+'tc')
            for line in cell['value'].splitlines():
                tc.append(_paragraph(line))
    return table, f'{name} · {len(rows)-1} 行', rows


def _excel_pictures(raw):
    """Follow sheet and drawing relationships, never archive/media order or hidden sheets."""
    with sources._office(raw) as book:
        for tab, path in sources._parts(book,'xl/workbook.xml','sheet','xl'):
            if tab.get('state','visible') != 'visible' or re.search('草稿|draft',tab.get('name',''),re.I):
                continue
            sheet = sources._xml(book,path)
            for link in sheet.findall('{*}drawing'):
                part = sources._links(book,path)[link.get(R+'id')]
                drawing = sources._xml(book,part)
                links = sources._links(book,part)
                for anchor in drawing:
                    if anchor.find('.//{*}chart') is not None or anchor.find('.//{*}grpSp') is not None:
                        raise ValueError('Excel 原生或组合图表请提供对应 PDF')
                    pic = anchor.find('{*}pic')
                    if pic is None:
                        continue
                    rid = pic.find('.//'+A+'blip')
                    media = links.get(rid.get(R+'embed'),'') if rid is not None else ''
                    if not media.startswith('xl/media/') or any(
                            v!='0' for n in pic.iter(A+'srcRect') for v in n.attrib.values()):
                        raise ValueError('图片含裁切或外部引用，请提供对应 PDF')
                    yield sources._picture(book,media), '', ''


def _images(path, raw, items):
    if path.lower().endswith('.pdf'):
        with sources._pdf(raw) as pdf:
            for n in range(1,len(pdf)+1):
                yield sources._render(pdf,n), '', ''
    elif path.lower().endswith('.xlsx'):
        yield from _excel_pictures(raw)
    elif path.lower().endswith(_IMAGE_SUFFIXES):
        yield sources._validated_picture(raw),'',''
    else:
        pictures = [i for i in items if i['kind']=='image']
        if any(i.get('review') for i in pictures):
            raise ValueError('存在组合或裁切图，请提供对应 PDF')
        images = sources.read_images(path,raw,[i['asset'] for i in pictures])
        for pic in pictures:
            yield images[pic['asset']],pic.get('caption',''),pic.get('note','')


def render(raw, rules, files, documents=None, *, conflicts=()):
    """Replace standalone appendix markers. Source failures are local to a named role."""
    with doc._archive(raw) as book:
        main = doc._xml(book,MAIN)
        slots = []
        bounds = _size(None)
        for node in reversed(main.find(W+'body')):
            if node.tag==W+'sectPr':
                bounds = _size(node)
            elif node.tag==W+'p':
                section = node.find(W+'pPr/'+W+'sectPr')
                if section is not None:
                    bounds = _size(section)
                marker = re.fullmatch(r'\{\{(附录(?:A[123]|[B-H]))\}\}', sources._text(node))
                if marker:
                    slots.append((node,marker[1],bounds))
        if not slots:
            return raw,{},{}
        keys = {key for _,key,_ in slots}
        if keys.intersection(_CAPTIONS) or '附录E' in keys:
            batch, batch_source = _lookup(documents or {},rules,'batch','day',{'group','day'})
        if keys.intersection(_CAPTIONS):
            plan, plan_source = ({},'') if 'protocol' in conflicts else _lookup(
                documents or {},rules,'protocol','group',{'group','route','dose'})
        rels = doc._xml(book,RELS) if RELS in book.NameToInfo else ET.Element(REL+'Relationships',nsmap={None:REL[1:-1]})
        types = doc._xml(book,TYPES)
        ids = {r.get('Id') for r in rels}
        number = max((int(n.get('id','0')) for n in main.iter(WP+'docPr')),default=0)
        origins,issues,added = {},{},{}
        for p,key,bounds in reversed(slots):
            spec = rules['assets'].get(key,{})
            mode = spec.get('mode')
            errors,used = [],[]
            for role in spec.get('roles',[]):
                try:
                    if role.removesuffix('_pdf') in conflicts:
                        raise ValueError('专题代号不一致，未插入')
                    paths = _select(files,rules['sources'][role],mode,role)
                    for path in paths:
                        source = files[path]
                        rows = (documents or {}).get(path)
                        if rows is None and (mode=='tables' or path.lower().endswith(('.docx','.pptx'))):
                            rows = sources.scan(path,source)['items']
                        if mode=='tables':
                            table,caption,table_rows = _table(rows,role,bounds[0])
                            if key in _CAPTIONS:
                                p.addprevious(_paragraph(_CAPTIONS[key]))
                            elif used:
                                p.addprevious(ET.Element(W+'p'))
                            p.addprevious(table)
                            used.append(f'{path} · {caption}')
                            if key in _CAPTIONS:
                                note = _notes(table_rows,batch,plan)
                                if note:
                                    p.addprevious(_paragraph('备注：'+note))
                                    used.extend((batch_source,plan_source))
                                else:
                                    errors.append('仅插入原表，天数、组别、途径和剂量未能唯一关联，备注留空')
                            continue
                        # Finish decoding one source before attaching any of its pages.
                        pictures = list(_images(path,source,rows))
                        if not pictures:
                            raise ValueError('无可提取图片，请提供对应 PDF')
                        if not all(doc._extension(data) for data,_,_ in pictures):
                            raise ValueError('不支持的图片格式，需提供 PNG、JPEG 或 PDF')
                        for i,(data,caption,note) in enumerate(pictures):
                            ext = doc._extension(data)
                            number += 1
                            while f'rPk{number}' in ids or f'word/media/pk{number}.{ext}' in book.NameToInfo:
                                number += 1
                            name = f'media/pk{number}.{ext}'
                            added['word/'+name] = data
                            if not any(d.get('Extension')==ext for d in types):
                                ET.SubElement(types,CT+'Default',Extension=ext,
                                              ContentType='image/jpeg' if ext=='jpg' else 'image/png')
                            ET.SubElement(rels,REL+'Relationship',Id=f'rPk{number}',Type=R[1:-1]+'/image',Target=name)
                            if caption:
                                p.addprevious(_paragraph(caption))
                            # Reserve room for the appendix heading above its first page.
                            start = not used and not i and mode=='pages'
                            size = (bounds[0],round(bounds[1]*0.82)) if start else bounds
                            p.addprevious(_graphic(data,size,number,mode=='pages' and not start))
                            if note:
                                p.addprevious(_paragraph(note))
                            if key=='附录E':
                                group = _figure_group(path,caption,note,batch)
                                if group:
                                    p.addprevious(_paragraph(group))
                                    if batch_source not in used:
                                        used.append(batch_source)
                                elif not errors:
                                    errors.append('图片缺少明确天数或无法唯一对应组别，相关组别留空')
                        used.append(f'{path} · {len(pictures)} ' + ('页' if path.lower().endswith('.pdf') else '图'))
                except (ValueError, OSError, KeyError, IndexError, RuntimeError) as exc:
                    errors.append(f'{_LABELS.get(role,role)} · {exc}')
                    if role=='protocol_pdf':
                        break
            if used:
                origins[key] = '，'.join(used)
                if key=='附录D':
                    errors.append('图片按原序插入，未识别组内、组间及末组含义')
            if errors or not used:
                issues[key] = '；'.join(errors) or '未配置附录来源'
            if p.find(W+'pPr/'+W+'sectPr') is not None:
                for t in p.iter(W+'t'):
                    t.text = ''
            else:
                p.getparent().remove(p)
        for name,root in ((MAIN,main),(RELS,rels),(TYPES,types)):
            added[name] = ET.tostring(root,encoding='utf-8',xml_declaration=True,standalone=True)
        out = BytesIO()
        with ZipFile(out,'w',compression=ZIP_DEFLATED,compresslevel=2) as target:
            for name in book.namelist():
                if name not in added:
                    target.writestr(name,book.read(name))
            for name,data in added.items():
                target.writestr(name,data)
        return out.getvalue(),origins,issues
