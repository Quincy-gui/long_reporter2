"""Department library on disk. A run receives only one project's relative paths."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
from uuid import uuid4

from . import blank_template, config, docx_engine as doc, matching, ocr
from . import pk_assets, pk_groups, pk_values, sources, workflow
from .pk_paths import matches

RULES = Path(__file__).with_name('pk_rules.json')
FORMATS = {'.docx','.xlsx','.pptx','.pdf','.png','.jpg','.jpeg'}
ID = re.compile(r'[0-9a-f]{32}')


def validate_path(path):
    if (not isinstance(path,str) or not 0 < len(path) <= 1024 or
            re.search(r'[:\\\x00-\x1f]',path) or
            any(p in ('','.','..') for p in path.split('/')) or
            PurePosixPath(path).suffix.lower() not in FORMATS):
        raise ValueError('资料路径必须是项目文件夹内的相对路径。')


def read_bundle(stream, length, size):
    """Read a UTF-8 folder manifest followed by the declared binary files in order."""
    if not 0 < size <= 2*1024**2 or not size <= length <= 512*1024**2:
        raise ValueError('请检查项目清单，单次资料上限为 512 MB。')
    rows = json.loads(stream.read(size).decode('utf-8'))
    if not isinstance(rows,list) or not rows:
        raise ValueError('请选择包含本项目资料的文件夹。')
    sizes = {}
    remaining = length-size
    for row in rows:
        if not isinstance(row,dict):
            raise ValueError('项目清单格式不正确。')
        name, n = row['path'],row['size']
        validate_path(name)
        if name in sizes or type(n) is not int or not 0 < n <= 128*1024**2:
            raise ValueError('同路径文件重复、为空或超过 128 MB。')
        sizes[name] = n
        remaining -= n
    if remaining:
        raise ValueError('项目清单与资料大小不匹配。')
    files = {}
    for name,n in sizes.items():
        files[name] = stream.read(n)
        if len(files[name]) != n:
            raise ValueError('项目文件接收不完整。')
    return files


def _folder(root, kind, uid):
    if not ID.fullmatch(uid):
        raise ValueError('无效的模板或出稿编号。')
    p = root / kind / uid
    if not p.is_dir() or not p.resolve().is_relative_to(root.resolve()):
        raise ValueError('本机没有找到对应的模板或出稿。')
    return p


def _write(path, data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')


def _rules(path):
    try:
        data = json.loads(path.read_bytes(),object_pairs_hook=config._unique)
        if (data['department'],data['topic']) != ('TSP','PK'):
            raise ValueError('请使用本部门和课题的映射规则。')
        for key in ('sources','fields','assets','tables'):
            if not isinstance(data[key],dict):
                raise ValueError('规则内容缺少有效的 '+key)
        for spec in data['sources'].values():
            for tag in ['folder','file','exclude']:
                re.compile(spec.get(tag,'') if tag != 'file' else spec[tag],re.I)
        return data
    except (KeyError,TypeError,AttributeError,ValueError,OSError,re.error) as exc:
        raise ValueError('请检查本机 PK 映射文件的格式、部门和来源定义。') from exc


def catalog(root):
    return [json.loads(f.read_bytes()) for f in sorted((root/'templates').glob('*/template.json'),
            key=lambda p:p.stat().st_mtime_ns,reverse=True)]


def _slots(chapters):
    for ch in chapters:
        for b in ch['blocks']:
            if b['kind']=='text':
                for key in matching.SLOT.findall(b['text']):
                    yield key.strip()


def create(root, name, raw):
    name = workflow.check_name(name,80)
    rules = _rules(RULES)
    master, warnings = blank_template.build(raw,rules)
    slots = list(dict.fromkeys(_slots(doc.scan(master)['chapters'])))
    if not slots:
        raise ValueError('没有找到可填位置。请检查参考 Word 是否包含“标题”“专题代号”等可编辑文字或标准 PK 章节。')
    uid = uuid4().hex
    path = root/'templates'/uid
    path.mkdir(parents=True)
    (path/'blank.docx').write_bytes(master)
    (path/'mapping.json').write_bytes(RULES.read_bytes())
    data = dict(id=uid, name=name, created=datetime.now().isoformat(timespec='seconds'),
                reference=sha256(raw).hexdigest(), keys=slots, warnings=warnings)
    _write(path/'template.json',data)
    return data


def download(root, uid, action):
    kind, name = {'export':('reports','report.docx'),'template':('templates','blank.docx')}[action]
    return (_folder(root,kind,uid)/name).read_bytes()


def _documents(rules, keys, files, assets, ocr_options):
    """Scan only files serving textual targets. Appendix-only PDFs never enter OCR."""
    specs = [pk_values.spec_for(k,rules) for k in keys]
    roles = {s['source'] for s in specs if s.get('source')}
    roles.update(s['requires'] for s in specs if s.get('requires'))
    if assets.intersection(('附录A1','附录A2','附录A3','附录E')):
        roles.update(('protocol','batch'))
    if any(s.get('amend') for s in specs):
        roles.add('amendment')
    if roles:
        roles.add('bw_ind')
    documents, errors = {}, {}
    paths = set()
    certificate = None
    for role in roles:
        candidates = [p for p in files if matches(p,rules['sources'][role])]
        if role=='certificate' and len(candidates)==1 and (ocr_options or {}).get('enabled'):
            certificate = candidates[0]
        paths.update(pk_values._paths(candidates,role))
    for path in sorted(paths):
        raw = files[path]
        try:
            ext = PurePosixPath(path).suffix.lower()
            docs = [] if ext in ('.png','.jpeg','.jpg') else workflow.parse_source(
                PurePosixPath(path).name,raw,sha256(raw).hexdigest())['items']
            if path == certificate and not any(d['kind']=='text' for d in docs):
                if ext=='.pdf' and sum(d.get('asset','').startswith('page:') for d in docs)==1:
                    image = sources.read_image(path,raw,'page:1')
                elif ext in ('.png','.jpeg','.jpg'):
                    image = raw
                else:
                    raise ValueError('仅自动识别单页合格证。')
                text = ocr.recognize(image,ocr_options)
                docs = [dict(kind='text',location='第 1 页 · OCR',text=text)]
            if not any(x['kind']=='text' and not x.get('review') for x in docs):
                raise ValueError('没有明确文字')
            documents[path] = docs
        except (ValueError, OSError):
            documents[path] = []
            errors[path] = '无可用文字或文件格式异常'
    return documents, errors


def _targets(template):
    """Use live XML references so cloned rows and split Word runs stay addressable."""
    for part,root in template.roots.items():
        for _,p,segments in doc._paragraphs(root,template.warnings):
            for nodes in segments:
                if isinstance(nodes,list):
                    text = ''.join(n.text or '' for n in nodes)
                    if '{{' in text:
                        yield part, p, nodes, text


def _fill(master, rules, files, llm, ocr_options=None):
    with doc._archive(master) as book:
        template = doc._Template(book)
        for part in template.parts:
            root = template.roots[part] = doc._xml(book,part)
            doc._check_part(root,template.warnings)
        def positions():
            targets = list(_targets(template))
            keys = dict.fromkeys(k.strip() for *_,text in targets for k in matching.SLOT.findall(text))
            return targets,keys
        targets,keys = positions()
        assets = {k for k in keys if k in rules['assets']}
        fields = [k for k in keys if k not in assets]
        documents, errors = _documents(rules,fields,files,assets,ocr_options)
        group_notes = {}
        if any(k.startswith('表2.') for k in fields):
            changed,group_notes = pk_groups.align(template.roots[doc.MAIN],rules,documents)
            if changed:
                template.updates[doc.MAIN] = template.roots[doc.MAIN]
                targets,keys = positions()
                fields = [k for k in keys if k not in assets]
        conflicts = set()
        values, origins, issues = pk_values.resolve(rules,fields,documents,llm,conflicts=conflicts)
        issues.update(group_notes)
        for part,p,nodes,text in targets:
            def replace(match):
                key = match[1].strip()
                if key in assets:
                    if part==doc.MAIN and text.strip()==match[0] and p.getparent().tag==doc.W+'body':
                        return '{{'+key+'}}'
                    issues[key]='附录标记应在正文独立成段'
                    return ''
                value = values.get(key,'')
                if '{{' in value or '}}' in value:
                    issues[key]='来源中含有未解析的模板标记'
                    return ''
                return re.sub(r'[\x00-\x1f]+',' ',value)
            if doc._replace_text(nodes,matching.SLOT.sub(replace,text)):
                template.updates[part]=template.roots[part]
        raw = template.export()
    if assets:
        raw, extra, gaps = pk_assets.render(raw,rules,files,documents,conflicts=conflicts)
        origins.update(extra)
        issues.update(gaps)
        for key in assets-origins.keys()-issues.keys():
            issues[key]='未找到独立的附录插入位置'
    return raw, origins, issues, errors


def generate(root, tid, files, llm=None, ocr_options=None):
    folder = _folder(root,'templates',tid)
    master = (folder/'blank.docx').read_bytes()
    info = json.loads((folder/'template.json').read_bytes())
    rules = _rules(folder/'mapping.json')
    selected, digests = {}, {}
    master_hash = sha256(master).hexdigest()
    for name,data in files.items():
        validate_path(name)
        if PurePosixPath(name).name.startswith('~$') or not any(matches(name,s) for s in rules['sources'].values()):
            continue
        digest = sha256(data).hexdigest()
        if digest in (info['reference'],master_hash):
            continue
        selected[name] = data
        digests[name] = digest
    raw, origins, issues, errors = _fill(master,rules,selected,llm,ocr_options)
    result = dict(id=uuid4().hex, template=tid, name=info['name'], sources=origins,
                  issues=issues, unreadable=errors, matched=len(selected), total=len(files),
                  created=datetime.now().isoformat(timespec='seconds'))
    out=root/'reports'/result['id']
    out.mkdir(parents=True)
    (out/'report.docx').write_bytes(raw)
    _write(out/'trace.json',dict(**result, files=digests, templateHash=master_hash,
                                  mapping=rules, reportHash=sha256(raw).hexdigest()))
    return result
