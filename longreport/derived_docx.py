"""Build a fresh DOCX from approved labels and the old document's layout only."""
from io import BytesIO
import re
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree as ET

from . import docx_engine as doc, matching
from .docx_engine import A, CT, MAIN, R, TYPES, W

REVIEW = '{{待填写}}'
WP = '{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}'
PIC = '{http://schemas.openxmlformats.org/drawingml/2006/picture}'
REL = '{http://schemas.openxmlformats.org/package/2006/relationships}'
NS = {k: v[1:-1] for k, v in dict(w=W, r=R, wp=WP, a=A, pic=PIC).items()}
STYLES = 'word/styles.xml'
RELS = 'word/_rels/document.xml.rels'
CONTENT = 'application/vnd.openxmlformats-officedocument.wordprocessingml.'


def valid(value, field=False):
    return (isinstance(value, str) and 0 < len(value.strip()) <= (70 if field else 160)
            and not re.search(r'[\x00-\x1f{}｛｝]', value)
            and (not field or (matching.key(value) != '待填写' and not re.search('[:：=＝]', value))))


def _plain(p, hidden):
    """Do not propose labels from hidden text, revisions, links or field results."""
    if any(c.tag not in (W+'pPr', W+'r', W+'bookmarkStart', W+'bookmarkEnd', W+'proofErr') for c in p):
        return ''
    if any(c.tag not in (W+'rPr', W+'t') for r in p.findall(W+'r') for c in r):
        return ''
    if next(p.iter(W+'vanish', W+'webHidden', W+'specVanish'), None) is not None or (
            hidden and any(n.get(W+'val') in hidden for n in p.iter(W+'pStyle', W+'rStyle'))):
        return ''
    return ''.join(n.text or '' for n in p.findall(W+'r/'+W+'t')).strip()


def _suggest(text):
    # Reject likely identifiers and result sentences even on a heading line.
    return not re.search(r'[。！？；]|高于|低于|结果显示|显著|(?:[a-z]+\d{3,}|[a-z]+[-_][a-z0-9_-]+)|'
                         r'\d+(?:\.\d+)?\s*(?:%|mg|ng|ml|μg)|\d{4,}', text, re.I)


def _label(p, styles, hidden):
    text = _plain(p, hidden)
    slot = matching.SLOT.fullmatch(text)
    separator = '：'
    if slot:
        label = slot[1].strip()
    else:
        if (p.getparent().tag != W+'body' or doc.NOTE.match(text)
                or doc._role(p, text, styles) != 'paragraph'):
            return None
        pair = matching.PAIR.fullmatch(text)
        if not pair:
            return None
        slot = matching.SLOT.fullmatch(pair[3].strip())
        label = (slot[1] if slot else pair[1]).strip()
        if re.fullmatch(r' *[:：=] *', pair[2]):
            separator = pair[2]
    return (label, separator) if valid(label, True) and _suggest(label) else None


def _check(root):
    if next(root.iter(W+'object', W+'pict', W+'txbxContent', W+'sdt', W+'altChunk',
                      '{*}AlternateContent', WP+'anchor', '{*}oMath'), None) is not None:
        raise ValueError('借用版式前请先将浮动图、公式、文本框、控件或嵌入对象转为普通段落或嵌入式图片。')
    for drawing in root.iter(W+'drawing'):
        extent = drawing.find(WP+'inline/'+WP+'extent')
        if (extent is None or drawing.find('.//'+PIC+'pic') is None
                or len(drawing.findall('.//'+A+'blip')) != 1
                or not all(re.fullmatch('[1-9][0-9]{0,11}', extent.get(k, '')) for k in ('cx','cy'))):
            raise ValueError('无法安全借用图表或组合图的图框，请转成普通嵌入式图片。')


class _Source:
    """Index section boundaries and field locations without reading media parts."""
    def __init__(self, book):
        body = doc._xml(book, MAIN).find(W+'body')
        if body is None:
            raise ValueError('缺少 Word 正文。')
        _check(body)
        self.styles = doc._xml(book, STYLES) if STYLES in book.NameToInfo else ET.Element(W+'styles')
        styles = doc._styles(self.styles)
        self.named_styles = {s.get(W+'styleId'):s for s in self.styles.findall(W+'style')
                             if s.get(W+'styleId') and s.get(W+'type','paragraph') in ('paragraph','table','character')}
        hidden = {key for key, s in self.named_styles.items()
                  if next(s.iter(W+'vanish', W+'webHidden', W+'specVanish'), None) is not None}
        if hidden:
            bases = {k:base.get(W+'val') for k,s in self.named_styles.items()
                     if (base := s.find(W+'basedOn')) is not None}
            while inherited := {k for k, base in bases.items() if base in hidden} - hidden:
                hidden.update(inherited)
        self.hidden = hidden
        self.sect = body.find(W+'sectPr')
        self.rows, self.parts, self.labels = [], {}, {}
        for node in body:
            if node.tag not in (W+'p', W+'tbl'):
                continue
            heading = node.tag == W+'p' and doc._role(node, '', styles) == 'heading'
            if heading or not self.rows:
                i = len(self.rows)+1
                title = _plain(node, hidden) if heading else '封面与前言'
                if not valid(title) or not _suggest(title) or re.search('[:：=]', title):
                    title = f'章节 {i}'
                row = dict(id=i, title=title, heading=heading, fields=[], tables=0, images=0, paragraphs=0)
                self.rows.append(row)
                self.parts[i] = (node if heading else None, [])
                if heading:
                    if node.find('.//'+W+'drawing') is not None:
                        raise ValueError('请先把标题中的配图移到独立段落。')
                    continue
            self.parts[i][1].append(node)
            row['tables'] += sum(1 for _ in node.iter(W+'tbl'))
            row['images'] += sum(1 for _ in node.iter(W+'drawing'))
            for p in node.iter(W+'p'):
                row['paragraphs'] += 1
                if field := _label(p, styles, hidden):
                    self.labels[p] = field
                    label = field[0]
                    if label not in row['fields']:
                        row['fields'].append(label)
        if not self.rows:
            raise ValueError('没有可借用的正文段落或表格。')
        if len(self.rows) == 1 and not self.rows[0]['heading']:
            self.rows[0]['title'] = '正文'

    def outline_level(self, heading):
        ref = heading.find(W+'pPr/'+W+'pStyle') if heading is not None else None
        seen = set()
        while ref is not None and (key := ref.get(W+'val')) not in seen:
            seen.add(key)
            style = self.named_styles.get(key)
            if style is None:
                break
            level = style.find(W+'pPr/'+W+'outlineLvl')
            if level is not None and level.get(W+'val','9') in '012345678':
                return level.get(W+'val')
            name = style.find(W+'name')
            if name is not None and (m := re.fullmatch(r'(?:heading|标题)\s*([1-9])', name.get(W+'val',''), re.I)):
                return str(int(m[1])-1)
            ref = style.find(W+'basedOn')
        return '0'


def inspect(raw):
    with doc._archive(raw) as book:
        return _Source(book).rows


# Reconstruct formatting elements. Never clone a source subtree: even a pPr
# may contain comments, tracked changes, section links and original XML text.
_FORMAT = {W+name for name in """
    docDefaults rPrDefault pPrDefault pPr rPr pStyle rStyle basedOn
    keepNext keepLines pageBreakBefore widowControl pBdr tabs tab spacing ind
    contextualSpacing jc outlineLvl snapToGrid textAlignment rFonts b bCs i iCs
    caps smallCaps strike dstrike color kern position sz szCs highlight u vertAlign
    tblPr tblGrid gridCol tblStyle tblW tblInd tblBorders tblLayout tblCellMar tblLook
    tblStylePr trPr trHeight tblHeader cantSplit tcPr tcW gridSpan hMerge vMerge
    tcBorders tcMar noWrap vAlign top left bottom right insideH insideV shd
    sectPr pgSz pgMar pgBorders cols col docGrid titlePg type
""".split()}
_ATTRS = {W+name for name in """
    val type w h before after line lineRule left right firstLine hanging start end
    beforeLines afterLines pos leader space sz color fill hRule orient top bottom
    header footer gutter num equalWidth linePitch charSpace sep firstRow lastRow firstColumn lastColumn noHBand noVBand
""".split()}
_STYLEREF = {W+s for s in ('pStyle','rStyle','tblStyle','basedOn')}
_VALUE = re.compile(r'-?\d+|[A-Fa-f0-9]{6}|auto|nil|none|on|off|true|false|wholeTable|'
                    r'left|center|right|both|distribute|top|bottom|middle|start|end|'
                    r'baseline|superscript|subscript|single|double|thick|dashed|dotted|'
                    r'clear|solid|exact|atLeast|pct|dxa|fixed|autofit|restart|continue|'
                    r'landscape|portrait|continuous|nextPage|evenPage|oddPage|firstRow|lastRow|'
                    r'firstCol|lastCol|band[12](?:Horz|Vert)|lines|linesAndChars|decimal|dot|hyphen')
_FONTS = {'Arial', 'Calibri', 'Calibri Light', 'Times New Roman', 'Cambria', 'Aptos',
          'Courier New', 'Verdana', 'Tahoma', 'Segoe UI', 'SimSun', 'SimHei', 'Microsoft YaHei',
          '宋体', '黑体', '楷体', '仿宋', '微软雅黑', '等线', '新宋体', '方正小标宋简体'}


def _theme_fonts(book):
    """Resolve only allowed Latin faces. Do not copy theme XML or its metadata."""
    name = 'word/theme/theme1.xml'
    if name not in book.NameToInfo:
        return {}
    root = doc._xml(book, name)
    faces = {}
    for kind in ('major', 'minor'):
        latin = root.find('a:themeElements/a:fontScheme/a:'+kind+'Font/a:latin', NS)
        if latin is not None and latin.get('typeface') in _FONTS:
            faces[kind+'Ascii'] = faces[kind+'HAnsi'] = latin.get('typeface')
    return faces


def _relationships():
    return ET.Element(REL+'Relationships', nsmap={None:REL[1:-1]})


def _rel(root, kind, target):
    key = f'rId{len(root)+1}'
    ET.SubElement(root, REL+'Relationship', Id=key, Type=R[1:-1]+'/'+kind, Target=target)
    return key


class _Package:
    def __init__(self, book, source):
        self.book, self.source = book, source
        self.review_slots = {}
        self.theme_fonts = _theme_fonts(book)
        self.parts, self.style_ids, self.headers = {}, {}, {}
        self.types = ET.Element(CT+'Types', nsmap={None:CT[1:-1]})
        for ext, kind in [('rels','application/vnd.openxmlformats-package.relationships+xml'),
                          ('xml','application/xml'), ('png','image/png')]:
            ET.SubElement(self.types, CT+'Default', Extension=ext, ContentType=kind)
        self.parts[TYPES] = self.types
        self.parts['_rels/.rels'] = _relationships()
        _rel(self.parts['_rels/.rels'], 'officeDocument', MAIN)
        self.parts[RELS] = self.rels = _relationships()
        self.document = ET.Element(W+'document', nsmap=NS)
        self._part(MAIN, 'document.main', self.document)
        self.body = ET.SubElement(self.document, W+'body')

    def _part(self, name, kind, root):
        ET.SubElement(self.types, CT+'Override', PartName='/'+name, ContentType=CONTENT+kind+'+xml')
        self.parts[name] = root

    def _style_id(self, key):
        return self.style_ids.setdefault(key, f'S{len(self.style_ids)+1}')

    def _format(self, parent, old):
        if old is None or old.tag not in _FORMAT:
            return
        new = ET.SubElement(parent, old.tag)
        for attr, value in old.items():
            if old.tag in _STYLEREF and attr == W+'val':
                new.set(attr, self._style_id(value))
            elif old.tag == W+'rFonts' and attr in {W+'ascii', W+'eastAsia', W+'hAnsi', W+'cs'}:
                if value in _FONTS:
                    new.set(attr, value)
            elif attr in _ATTRS and _VALUE.fullmatch(value):
                new.set(attr, value)
        if old.tag == W+'rFonts' and self.theme_fonts:
            for attr in (W+'ascii', W+'hAnsi'):
                face = self.theme_fonts.get(old.get(attr+'Theme'))
                if face and attr not in old.attrib:
                    new.set(attr, face)
        for child in old:
            if old.tag == W+'sectPr' and child.tag in (W+'headerReference', W+'footerReference'):
                self._header_footer(new, child)
            else:
                self._format(new, child)

    def _styles(self):
        root = ET.Element(W+'styles', nsmap={'w':NS['w']})
        self._format(root, self.source.styles.find(W+'docDefaults'))
        original = self.source.named_styles
        for key, node in original.items():
            if node.get(W+'default') == '1':
                self._style_id(key)
        done = set()
        while pending := self.style_ids.keys() - done:
            for key in sorted(pending):
                done.add(key)
                old = original.get(key)
                if old is None:
                    continue
                style = ET.SubElement(root, W+'style')
                style.set(W+'type', old.get(W+'type','paragraph'))
                style.set(W+'styleId', self.style_ids[key])
                if old.get(W+'default') == '1':
                    style.set(W+'default', '1')
                ET.SubElement(style, W+'name').set(W+'val', self.style_ids[key])
                for child in old:
                    self._format(style, child)
        self._part(STYLES, 'styles', root)
        _rel(self.rels, 'styles', 'styles.xml')

    def _header_footer(self, parent, ref):
        kind, tag = ('header','hdr') if ref.tag == W+'headerReference' else ('footer','ftr')
        old_id = ref.get(R+'id')
        if old_id not in self.headers:
            rel = next((n for n in doc._xml(self.book, RELS) if n.get('Id') == old_id), None)
            if (rel is None or rel.get('TargetMode') == 'External'
                    or not re.fullmatch(kind+r'\d*\.xml', rel.get('Target',''))):
                raise ValueError('请先整理页眉、页脚的引用关系。')
            original = doc._xml(self.book, 'word/'+rel.get('Target'))
            _check(original)
            if original.find('.//'+W+'sectPr') is not None:
                raise ValueError('页眉或页脚中不能包含分节。')
            root = ET.Element(W+tag, nsmap=NS)
            for child in original:
                self._block(root, child, set(), header=True)
            name = f'{kind}{len(self.headers)+1}.xml'
            self._part('word/'+name, kind, root)
            self.headers[old_id] = _rel(self.rels, kind, name)
        new = ET.SubElement(parent, ref.tag)
        new.set(R+'id', self.headers[old_id])
        mode = ref.get(W+'type')
        new.set(W+'type', mode if mode in ('first','even') else 'default')

    def _picture(self, parent, drawing):
        extent = drawing.find(WP+'inline/'+WP+'extent')
        cx, cy = extent.get('cx'), extent.get('cy')
        i = len(self.rels)+1
        name = f'media/frame{i}.png'
        self.parts['word/'+name] = doc.BLANK
        link = _rel(self.rels, 'image', name)
        run = ET.SubElement(parent, W+'r')
        inline = ET.SubElement(ET.SubElement(run, W+'drawing'), WP+'inline')
        ET.SubElement(inline, WP+'extent', cx=cx, cy=cy)
        ET.SubElement(inline, WP+'docPr', id=str(i), name=f'Frame {i}')
        graphic = ET.SubElement(inline, A+'graphic')
        pic = ET.SubElement(ET.SubElement(graphic, A+'graphicData', uri=NS['pic']), PIC+'pic')
        props = ET.SubElement(pic, PIC+'nvPicPr')
        ET.SubElement(props, PIC+'cNvPr', id=str(i), name=f'Frame {i}')
        ET.SubElement(props, PIC+'cNvPicPr')
        fill = ET.SubElement(pic, PIC+'blipFill')
        ET.SubElement(fill, A+'blip').set(R+'embed', link)
        ET.SubElement(ET.SubElement(fill, A+'stretch'), A+'fillRect')
        shape = ET.SubElement(pic, PIC+'spPr')
        xfrm = ET.SubElement(shape, A+'xfrm')
        ET.SubElement(xfrm, A+'off', x='0', y='0')
        ET.SubElement(xfrm, A+'ext', cx=cx, cy=cy)
        ET.SubElement(ET.SubElement(shape, A+'prstGeom', prst='rect'), A+'avLst')

    def _run(self, parent, text, old=None):
        run = ET.SubElement(parent, W+'r')
        if old is not None:
            self._format(run, old.find(W+'rPr'))
        node = ET.SubElement(run, W+'t')
        node.text = text
        if text != text.strip():
            node.set(doc.SPACE, 'preserve')

    def _field(self, p, label, runs, separator='：'):
        if p.getparent().tag == W+'body':
            self._run(p, label+separator, runs[0] if runs else None)
        self._run(p, '{{'+label+'}}', runs[-1] if runs else None)

    def _block(self, parent, old, fields, header=False):
        if old.tag in (W+'tbl', W+'tr', W+'tc'):
            node = ET.SubElement(parent, old.tag)
            for child in old:
                self._block(node, child, fields, header)
            return
        if old.tag != W+'p':
            self._format(parent, old)
            return
        p = ET.SubElement(parent, W+'p')
        self._format(p, old.find(W+'pPr'))
        if field := self.source.labels.get(old):
            label, separator = field
            if label in fields:
                self._field(p, label, old.findall(W+'r'), separator)
            return
        if not header:
            self.review_slots[p] = old
        written = False
        for child in old.iter(W+'t', W+'br', W+'drawing', W+'instrText', W+'footnoteReference', W+'endnoteReference'):
            if child.tag == W+'drawing' and not header:
                self._picture(p, child)
            elif child.tag == W+'br':
                br = ET.SubElement(ET.SubElement(p, W+'r'), W+'br')
                mode = child.get(W+'type')
                if mode in ('page', 'column'):
                    br.set(W+'type', mode)
            elif not written and (child.tag != W+'t' or (child.text or '').strip()):
                self._run(p, REVIEW, child.getparent())
                written = True

    def chapter(self, row):
        i, title, fields = row['id'], row['title'], row['fields']
        heading, nodes = self.source.parts[i] if i else (None, [])
        p = ET.SubElement(self.body, W+'p')
        if heading is None:
            heading = next((h for h, _ in self.source.parts.values() if h is not None), None)
        if heading is not None:
            self._format(p, heading.find(W+'pPr'))
        props = p.find(W+'pPr')
        if props is None:
            props = ET.SubElement(p, W+'pPr')
        if props.find(W+'outlineLvl') is None:
            outline = ET.Element(W+'outlineLvl')
            outline.set(W+'val', self.source.outline_level(heading))
            following = next((n for n in props if n.tag in (W+'rPr', W+'sectPr')), None)
            props.insert(props.index(following) if following is not None else len(props), outline)
        self._run(p, title, heading.find(W+'r') if heading is not None else None)
        enabled = set(fields)
        for node in nodes:
            self._block(self.body, node, enabled)
        original = self.source.rows[i-1]['fields'] if i else ()
        for field in fields:
            if field not in original:
                self._field(ET.SubElement(self.body, W+'p'), field, [])

    def export(self):
        self._format(self.body, self.source.sect)
        self._styles()
        stream = BytesIO()
        with ZipFile(stream, 'w', ZIP_DEFLATED) as out:
            for name, part in self.parts.items():
                if not isinstance(part, bytes):
                    part = ET.tostring(part, encoding='UTF-8', xml_declaration=True, standalone=True)
                out.writestr(name, part)
        return stream.getvalue()


def build(raw, sections, *, visible=None):
    with doc._archive(raw) as book:
        source = _Source(book)
        package = _Package(book, source)
        if not sections:
            raise ValueError('请至少保留一章。')
        seen = set()
        for row in sections:
            i, fields = row.get('id'), row.get('fields')
            if type(i) is not int or (i and (i in seen or i not in source.parts)):
                raise ValueError('章节编号无效或重复。')
            seen.add(i)
            if not valid(row.get('title')) or not isinstance(fields, list) or not all(valid(f, True) for f in fields):
                raise ValueError('请核对章节标题和字段名。')
            package.chapter(row)
        if visible is not None:
            # In-memory only. Use the actual rebuilt paragraph numbers after add/drop/reorder.
            for number, p in enumerate(package.body.iter(W+'p'), 1):
                old = package.review_slots.get(p)
                if old is not None:
                    visible[number] = _plain(old, source.hidden)
        return package.export()
