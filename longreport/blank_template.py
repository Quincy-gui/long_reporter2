"""Create a clean TSP Word master. Only approved text and formatting cross the package boundary."""
import re
from types import SimpleNamespace

from lxml import etree as ET

from . import derived_docx as clean, docx_engine as doc
from .docx_engine import W, R, MAIN


_HEADINGS = {
    '封面', '目录', '表目录', '图目录', '附录目录', '签字页', '签署页', '签名页',
    '试验日程', '实验日程', '定义与缩写', '定义和缩写', '缩写与定义', '试验总结', '实验总结',
    '研究目的', '试验目的', '信息总结表', '信息汇总表', '试验信息总结表',
    '试验设计', '实验设计', '结果和讨论', '结果与讨论', '结论', '参考文献', '附录',
}
_EXCLUDED = {'结果和讨论','结果与讨论','结论','参考文献','定义与缩写','定义和缩写','缩写与定义'}
_TABLES = ['动物信息表', '给药信息', '溶媒信息', '制剂状态', '受试物信息', '药代动力学样品采集']
_APPENDICES = ['体重、笼旁观察和详细临床观察', '药代动力学结果和参数', '制剂分析结果',
               '血药浓度-时间曲线', '代表性色谱图', '生物分析方法', '分析证书', '试验方案及方案变更']
_SIGN = {'姓名', '签字', '签名', '签字人', '人名', '专题负责人', '试验负责人', '审核人', '批准人',
         '日期', '签字日期', '研究完成日期', '委托方', '委托单位', '研究完成时间'}
_ALIASES = {
    '专题名称': '标题', '专题题目': '标题', '报告标题': '标题', '试验名称': '标题',
    '专题编号': '专题代号', '研究编号': '专题代号', '试验编号': '专题代号',
    '实验日程': '试验日程', '试验目的': '研究目的', '目的': '研究目的', '受试物': '化合物名称',
    '动物种属': '种类/品系', '种属/品系': '种类/品系', '溶媒信息': '溶媒',
    '每组动物数': '每组动物数量', '饲料信息': '饲料', '垫料信息': '垫料',
    '进食饮水情况': '进食饮水', '动物体重': '体重', '编号': '动物编号',
    'GLP/NonGLP': 'GLP/Non-GLP',
}
_HEADERS = {'项目', '内容', '信息', '描述', '详情', '参数', '试验信息', '研究信息', '值', '结果', '组号',
            '项目名称', '序号', '组别', '分组', '名称', '试验项目', '动物信息', '指标', '试验内容'}
_FIXED = re.compile(r'[\u4e00-\u9fff]{2,24}(?:有限公司|研究所|研究院)|'
                    r'(?:研究报告|试验报告|总结报告|保密|机密|内部资料|签字页|固定|页眉|页脚|'
                    r'Confidential|Page|of|第|页|共|[·—\-|/，, ])+', re.I)


def _key(s):
    return re.sub(r'\s+', '', s).rstrip('：:').replace('／', '/').casefold()


def _text(node):
    # Ignore whole hidden runs, field instructions, deleted text and text boxes.
    parts = []
    for run in node.iter(W+'r'):
        if next(run.iterancestors(W+'del', W+'moveFrom', W+'txbxContent'), None) is not None:
            continue
        if next(run.iter(W+'vanish', W+'webHidden', W+'specVanish'), None) is not None:
            continue
        parts.extend(t.text or '' for t in run.findall(W+'t'))
    return ''.join(parts).strip()


def _slot(key):
    return '{{'+key+'}}'


def _word_field(p, code):
    def control(kind):
        f = ET.SubElement(ET.SubElement(p, W+'r'), W+'fldChar')
        f.set(W+'fldCharType', kind)
        return f
    control('begin').set(W+'dirty', 'true')
    instr = ET.SubElement(ET.SubElement(p, W+'r'), W+'instrText')
    instr.set(doc.SPACE, 'preserve')
    instr.text = ' '+code+' '
    control('separate')
    control('end')


def _row_label(s):
    # A first cell can itself be a subject identifier. Keep only known label families.
    return bool(re.fullmatch(
        r'(?:第?\d+组|第?[一二三四五六七八九十]+组|(?:G|Group)\s*\d+|'
        r'(?:动物|给药|采集|采样|样品|取样|受试物|制剂|溶媒|保存|储存|检测|分析|处理|饲养|'
        r'试验|品种|品系|年龄|性别|纯度|规格|产地|来源|供应|生产|颜色|状态|外观|剂量|剂型|'
        r'浓度|途径|时间|频率|批号|数量|重量|体积|分子|有效期|贮藏|贮存|备注|说明|对照组)'
        r'[\u4e00-\u9fff/／、]{0,12}(?:[（(][a-zA-Z/%μ·]+[)）])?)', s, re.I))


def _footer_content(p, original, package):
    """Preserve surrounding page text while discarding every field's cached result."""
    page = False
    depth = 0
    for el in original.iter(W+'fldSimple', W+'fldChar', W+'instrText', W+'t', W+'tab'):
        if el.tag == W+'fldChar':
            kind = el.get(W+'fldCharType')
            depth = max(0, depth + (kind=='begin') - (kind=='end'))
        elif el.tag in (W+'fldSimple', W+'instrText'):
            code = el.get(W+'instr', el.text or '')
            match = re.match(r'\s*(PAGE|NUMPAGES|SECTIONPAGES)\b', code, re.I)
            if match:
                _word_field(p, match[1].upper())
                page |= match[1].upper() == 'PAGE'
        elif not depth and next(el.iterancestors(W+'fldSimple'), None) is None:
            if el.tag == W+'tab' and el.getparent().tag == W+'r':
                ET.SubElement(ET.SubElement(p,W+'r'),W+'tab')
            elif _FIXED.fullmatch(el.text or ''):
                package._run(p,el.text,el.getparent())
            elif (el.text or '').strip():
                package.warnings.add('页眉页脚中未识别的文字已清除。')
    return page


class _Master(clean._Package):
    def __init__(self, book, body, fields):
        styles = doc._xml(book, clean.STYLES) if clean.STYLES in book.NameToInfo else ET.Element(W+'styles')
        source = SimpleNamespace(styles=styles, sect=body.find(W+'sectPr'),
                                 named_styles={s.get(W+'styleId'): s for s in styles.findall(W+'style')
                                               if s.get(W+'type','paragraph') in ('paragraph','character','table')})
        super().__init__(book, source)
        self.fields = fields
        self.labels = {_key(a): k for a, k in _ALIASES.items() if k in fields}
        self.labels.update({_key(a): k for k, spec in fields.items() for a in [k, *spec.get('labels', [])]})
        self.warnings = set()
        self.section = '封面'
        self.table_no = 0
        self.pending = ''
        self.appendices = set()
        self.title = False
        self.toc_depth = 0
        self.relations = {r.get('Id'): r.get('Target','') for r in doc._xml(book,clean.RELS)
                          if r.get('TargetMode') != 'External'} if clean.RELS in book.NameToInfo else {}

    def value(self, key, old=''):
        spec = self.fields[key]
        mode = spec.get('mode')
        if mode == 'blank':
            return ''
        if mode == 'fixed':
            return spec['text']
        if mode == 'keep':
            if re.search(r'[{}:：]|\d{4}', old):
                self.warnings.add('固定内容含疑似项目数据，已清空。')
                return ''
            return old
        if key == '标题':
            self.title = True
        return _slot(key)

    def paragraph(self, parent, old=None, text=''):
        p = ET.SubElement(parent, W+'p')
        if old is not None:
            self._format(p, old.find(W+'pPr'))
        if text:
            self._run(p, text, old.find(W+'r') if old is not None else None)
        if old is not None:
            for br in old.findall(W+'r/'+W+'br'):
                if br.get(W+'type') in ('page', 'column'):
                    ET.SubElement(ET.SubElement(p,W+'r'), W+'br').set(W+'type', br.get(W+'type'))
        return p

    def _header_footer(self, parent, ref):
        header = ref.tag == W+'headerReference'
        kind = 'header' if header else 'footer'
        rid = ref.get(R+'id')
        target = self.relations.get(rid, '').removeprefix('/word/')
        if not re.fullmatch(kind+r'\d*\.xml', target) or 'word/'+target not in self.book.NameToInfo:
            self.warnings.add('页眉页脚引用失效，已移除。')
            return
        if rid not in self.headers:
            root = ET.Element(W+('hdr' if header else 'ftr'), nsmap=clean.NS)
            old = doc._xml(self.book, 'word/'+target)
            if old.find('.//'+W+'sectPr') is not None:
                raise ValueError('页眉页脚不能包含分节。')
            page = code = False
            for original in old.iter(W+'p'):
                s = _text(original)
                p = self.paragraph(root, original)
                if not header:
                    page |= _footer_content(p,original,self)
                    continue
                label = re.search('专题代号|专题编号|研究编号|试验编号|项目代号', s)
                if label or re.fullmatch(r'[A-Za-z\d._/-]*\d[A-Za-z\d._/-]*',s):
                    prefix = s[:label.start()].strip() if label else ''
                    self._run(p, (prefix if _FIXED.fullmatch(prefix) else '')+
                              (label[0]+'：' if label else '')+_slot('专题代号'), original.find(W+'r'))
                    code = True
                elif _FIXED.fullmatch(s):
                    self._run(p,s,original.find(W+'r'))
                elif s and not re.fullmatch(r'(?:第|共|页|Page|[\d /，,])+',s,re.I):
                    self.warnings.add('页眉页脚中未识别的文字已清除。')
            if header and not code:
                self.paragraph(root,text=_slot('专题代号'))
            if not header and not page:
                _word_field(self.paragraph(root),'PAGE')
            self._part('word/'+target,kind,root)
            self.headers[rid] = clean._rel(self.rels,kind,target)
        node = ET.SubElement(parent,ref.tag)
        node.set(R+'id',self.headers[rid])
        mode = ref.get(W+'type')
        node.set(W+'type',mode if mode in ('first','even') else 'default')

    def table(self, old):
        number = self.table_no
        summary = self.section in ('信息总结表','信息汇总表','试验信息总结表')
        table = ET.SubElement(self.body,W+'tbl')
        for tag in ('tblPr','tblGrid'):
            self._format(table, old.find(W+tag))
        columns = []
        for i,tr in enumerate(old.findall(W+'tr')):
            cells = tr.findall(W+'tc')
            if not cells:
                continue
            row = ET.SubElement(table,W+'tr')
            self._format(row,tr.find(W+'trPr'))
            values = [_text(c) for c in cells]
            label = values[0].rstrip('：:')
            key = self.labels.get(_key(label))
            is_header = (i == 0 and len(values)>1 and not key and
                         (not label or label in _HEADERS or tr.find(W+'trPr/'+W+'tblHeader') is not None))
            if is_header:
                columns = [v if v in _HEADERS or _row_label(v) or _key(v) in self.labels else '' for v in values]
                if not all(columns[1:]):
                    self.warnings.add('未识别的表头已清空。')
                content = columns
            else:
                is_group = columns and columns[0] in ('组别','组号','分组') and re.fullmatch(r'\d{1,2}',label)
                recognized = bool(key or label in _SIGN or (number and (_row_label(label) or is_group)))
                content = [values[0] if recognized else '']
                for j,v in enumerate(values[1:],1):
                    value = ''
                    if number not in (3,4) and key and j==1 and (len(values)==2 or not number):
                        value = self.value(key,v)
                    elif number in (1,2,5,6) and recognized and label not in _SIGN:
                        col = columns[j] if j<len(columns) else ''
                        if len(values)==2 or col:
                            value = _slot(f'表{number}.{label}'+('.'+col if len(values)>2 else ''))
                        else:
                            self.warnings.add('未识别列名的历史表格单元格已清空。')
                    content.append(value)
                if not recognized and any(values):
                    self.warnings.add('表格中未识别的历史行已清空。')
            for cell,text in zip(cells,content):
                dest = ET.SubElement(row,W+'tc')
                self._format(dest, cell.find(W+'tcPr'))
                self.paragraph(dest,cell.find(W+'p'),text)
        if summary:
            p = self.paragraph(self.body,text='此处为分析部分')
            r = p.find(W+'r')
            props = ET.Element(W+'rPr')
            r.insert(0,props)
            ET.SubElement(props, W+'color').set(W+'val','FF0000')
            self.section='试验总结'
        self.table_no=0

    def flush(self, old=None):
        if self.pending:
            self.paragraph(self.body,old,self.value(self.pending))
            self.pending = ''

    def process(self, old):
        if old.tag == W+'tbl':
            self.flush()
            if not self.toc_depth and self.section != '附录' and self.section not in _EXCLUDED:
                self.table(old)
            return
        if old.tag != W+'p':
            return
        # A complex table of contents spans many paragraphs and may contain nested PAGEREF.
        # Never mistake its cached text for a chapter, figure, or appendix.
        instr = ''.join(t.text or '' for t in old.iter(W+'instrText'))
        simple = ''.join(t.get(W+'instr','') for t in old.iter(W+'fldSimple'))
        if self.toc_depth or re.match(r'\s*TOC\b',instr+simple,re.I):
            if not self.toc_depth:
                caption = re.search(r'\\c\s+"?(图|表|附录|Table|Figure)\b',instr+simple)
                code = ('TOC \\h \\z \\c "'+caption[1]+'"') if caption else r'TOC \o "1-3" \h \z \u'
                _word_field(self.paragraph(self.body,old),code)
            for elem in old.iter(W+'fldChar'):
                kind = elem.get(W+'fldCharType')
                self.toc_depth = max(0,self.toc_depth+(kind=='begin')-(kind=='end'))
            return
        s = _text(old)
        norm = re.sub(r'\s+','',s)
        heading = re.sub(r'^(?:第[一二三四五六七八九十\d]章|[1-8](?:[.．]\d{1,2})*)[、.．:：]?','',norm)
        if heading in _HEADINGS:
            self.flush()
            self.section = heading
            self.table_no = 0
            self.title = False
            self.paragraph(self.body,old,s)
            if heading in ('试验日程','实验日程','研究目的','试验目的'):
                self.pending = self.labels.get(_key(heading),'')
            elif heading in _EXCLUDED:
                self.paragraph(self.body)
            return
        annex = re.match(r'^附录([A-H])',heading)
        if annex:
            self.flush()
            self.section='附录'
            letter=annex[1]
            if letter not in self.appendices:
                self.appendices.add(letter)
                title = _APPENDICES[ord(letter)-ord('A')]
                self.paragraph(self.body,old,s if norm in ('附录'+letter,'附录'+letter+title) else '附录 '+letter+' '+title)
                for key in (('A1','A2','A3') if letter=='A' else (letter,)):
                    self.paragraph(self.body,text=_slot('附录'+key))
            return
        if self.section=='附录':
            if old.find(W+'pPr/'+W+'sectPr') is not None:
                self.paragraph(self.body,old)
            return
        table = re.match(r'^表([1-6])(?!\d)',heading)
        if table and (self.section in ('试验设计','实验设计') or heading[2:].rstrip('表')==_TABLES[int(table[1])-1].rstrip('表')):
            self.flush()
            self.section = '试验设计'
            self.table_no = int(table[1])
            title=_TABLES[self.table_no-1]
            self.paragraph(self.body,old,s if norm in ('表'+table[1],'表'+table[1]+title) else '表'+table[1]+' '+title)
            if self.table_no==1 and '进食饮水' in self.fields:
                self.pending = '进食饮水'
            return
        if self.pending and s:
            self.flush(old)
            return
        text = ''
        if self.section not in _EXCLUDED:
            label,sep,value = re.split(r'([:：])',s,maxsplit=1) if re.search('[:：]',s) else (s,'','')
            key = self.labels.get(_key(label.strip('{}')))
            if key:
                prefix = '' if s.startswith('{{') else label+(sep or '：')
                text = prefix+self.value(key,value.strip())
            elif label in _SIGN:
                text = label+(sep or '：')
            elif not self.title and not sep and self.section in ('封面','签字页','签名页','签署页') and (
                    re.search(r'报告|研究|试验|课题|药代动力学',s)):
                self.title=True
                text = _slot('标题')
            elif s:
                self.warnings.add('未绑定的历史正文与签名已清空。')
        if text or not s or old.find('.//'+W+'sectPr') is not None or old.find('.//'+W+'br') is not None:
            self.paragraph(self.body,old,text)


def build(raw: bytes, rules: dict) -> tuple[bytes, list[str]]:
    """Convert one reference into a reusable DOCX without copying source archive members."""
    with doc._archive(raw) as book:
        body = doc._xml(book,MAIN).find(W+'body')
        if body is None:
            raise ValueError('缺少 Word 正文。')
        package = _Master(book,body,rules['fields'])
        for node in body:
            if node.tag==W+'sdt':
                for part in node.findall(W+'sdtContent/*'):
                    package.process(part)
            else:
                package.process(node)
        package.flush()
        if package.toc_depth:
            raise ValueError('目录域没有结束标记，请在 Word 中修复目录域。')
        return package.export(), sorted(package.warnings)
