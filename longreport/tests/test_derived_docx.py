"""A derived template contains approved labels, blank frames and no project data."""
from io import BytesIO
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree as ET

from longreport import derived_docx as derive, docx_engine as doc, matching
from longreport.tests.test_docx import MAIN, NS, PIC, R, REL, blocks, contents, image, sample
from longreport.tests.test_template_alignment import p, section, table

W = doc.W


class DerivedDocx(unittest.TestCase):
    def test_latin_theme_faces_become_explicit_without_copying_theme_or_overriding_fonts(self):
        theme = (f'<a:theme {NS} name="SECRET"><a:themeElements><a:fontScheme>'
                 '<a:majorFont><a:latin typeface="Calibri"/></a:majorFont>'
                 '<a:minorFont><a:latin typeface="Cambria"/></a:minorFont>'
                 '</a:fontScheme></a:themeElements></a:theme>')
        styles = (f'<w:styles {NS}><w:style w:styleId="study"><w:name w:val="标题 1"/>'
                  '<w:rPr><w:rFonts w:asciiTheme="majorHAnsi" w:hAnsiTheme="majorHAnsi"/>'
                  '<w:sz w:val="28"/></w:rPr></w:style></w:styles>')
        body = section('标题') + ('<w:p><w:r><w:rPr><w:rFonts w:asciiTheme="minorAscii" w:ascii="Arial" '
                                'w:hAnsiTheme="minorHAnsi"/></w:rPr><w:t>旧内容</w:t></w:r></w:p>')
        for minor, expected in [('Cambria','Cambria'),('SECRET',None)]:
            raw = sample(body, {derive.STYLES: styles, 'word/theme/theme1.xml': theme.replace('Cambria',minor)})
            parts = contents(derive.build(raw, derive.inspect(raw)))
            self.assertNotIn('word/theme/theme1.xml', parts)
            self.assertNotIn(b'SECRET', b''.join(parts.values()))
            heading = ET.fromstring(parts[derive.STYLES]).find('.//'+W+'rFonts')
            self.assertEqual(dict(heading.attrib), {W+'ascii':'Calibri', W+'hAnsi':'Calibri'})
            run = ET.fromstring(parts[MAIN]).find('.//'+W+'rFonts')
            self.assertEqual((run.get(W+'ascii'), run.get(W+'hAnsi')), ('Arial',expected))

    def test_field_separator_and_spaces_survive_render_without_old_context(self):
        raw = sample(section('复核', 'Cmax = 12 μg/mL', '编号: OLD', '批次 ：  OLD'))
        draft = derive.build(raw, derive.inspect(raw))
        chapters = doc.scan(draft)['chapters']
        matching.prepare(chapters)
        items = chapters[0]['blocks'][1:]
        self.assertEqual([b['prefix'] for b in items], ['Cmax = ', '编号: ', '批次 ：  '])
        values = ['15 μg/mL','NEW','B']
        result = doc.render(draft, {b['id']:b['prefix']+v for b,v in zip(items,values)})
        self.assertEqual([b['text'] for b in blocks(result)], ['复核','Cmax = 15 μg/mL','编号: NEW','批次 ：  B'])
        texts = ET.fromstring(contents(result)[MAIN]).findall('.//'+W+'t')
        self.assertTrue(all(n.get(doc.SPACE)=='preserve' for n in texts[1::2]))

    def test_plan_reorders_drops_and_adds_without_reusing_values(self):
        raw = sample(section('概况','项目编号：old-101','原地点：旧场所','历史分析结论。')
                     + section('已删除','原数据：old-102') + section('附录','{{记录编号}}'))
        original = derive.inspect(raw)
        self.assertEqual(original[0], dict(id=1, title='概况', heading=True, fields=['项目编号','原地点'],
                                           tables=0, images=0, paragraphs=3))
        self.assertEqual(original[2]['fields'], ['记录编号'])
        selected = [original[2], dict(id=1, title='新概况', fields=['项目编号','报告日期']),
                    dict(id=0, title='新增', fields=['地点'])]
        draft = derive.build(raw, selected)
        self.assertEqual([b['text'] for b in blocks(draft)],
                         ['附录','记录编号：{{记录编号}}','新概况','项目编号：{{项目编号}}',
                          derive.REVIEW,'报告日期：{{报告日期}}','新增','地点：{{地点}}'])
        self.assertEqual([r['title'] for r in derive.inspect(draft)], ['附录','新概况','新增'])
        chapters = doc.scan(draft)['chapters']
        matching.prepare(chapters)
        index = matching.Index([dict(id='new', kind='text', text='项目编号：NEW-201')])
        matching.generate(chapters[1]['blocks'], index)
        field = chapters[1]['blocks'][1]
        self.assertEqual((field['value'], field['source']), ('项目编号：NEW-201','new'))

    def test_rebuild_removes_metadata_hidden_text_links_old_styles_and_custom_parts(self):
        body = (section('历史 OLD-120','项目编号：SECRET')
                + '<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>SECRET：1</w:t></w:r></w:p>'
                  '<w:p><w:hyperlink r:id="old"><w:r><w:t>SECRET：2</w:t></w:r></w:hyperlink></w:p>'
                  '<w:p><w:del w:author="SECRET"><w:r><w:delText>SECRET</w:delText></w:r></w:del>'
                  '<w:ins w:author="SECRET"><w:r><w:t>SECRET：3</w:t></w:r></w:ins></w:p>'
                  '<w:p><w:pPr><w:pPrChange w:author="SECRET"/></w:pPr><w:r><w:instrText>'
                  'REF SECRET</w:instrText><w:t>SECRET</w:t></w:r></w:p>')
        styles = f'<w:styles {NS}><w:style w:styleId="SECRET"><w:name w:val="标题 1"/>' \
                 '<w:rPr><w:b/><w:rFonts w:ascii="SECRET"/></w:rPr></w:style></w:styles>'
        raw = sample(body.replace('study','SECRET'), {
            'word/styles.xml':styles, 'word/comments.xml':'SECRET', 'word/embeddings/SECRET.bin':'SECRET',
            'docProps/core.xml':'SECRET', 'word/footnotes.xml':'SECRET','customXml/item.xml':'SECRET'
        }, f'<Relationship Id="old" Type="{R}/hyperlink" TargetMode="External" Target="https://SECRET"/>')
        buf = BytesIO(raw)
        with ZipFile(buf, 'a') as book:
            book.comment = b'SECRET'
        rows = derive.inspect(buf.getvalue())
        self.assertEqual(rows[0]['title'], '章节 1')
        self.assertEqual(rows[0]['fields'], ['项目编号'])
        draft = derive.build(buf.getvalue(), rows)
        with ZipFile(BytesIO(draft)) as book:
            self.assertFalse(book.comment)
        parts = contents(draft)
        self.assertEqual(set(parts), {MAIN, doc.TYPES, '_rels/.rels', derive.RELS, derive.STYLES})
        for name, part in parts.items():
            for old in (b'SECRET', b'OLD-120', b'TargetMode', b'vanish', b'author='):
                self.assertNotIn(old, part, name)
        self.assertIn(b'<w:b/>', parts[derive.STYLES])
        self.assertEqual(doc.scan(draft)['warnings'], [])

    def test_tables_image_geometry_captions_notes_and_replacement_are_independent(self):
        grid = table(['组别','结果'], ['旧组','旧值'], ['旧组2','{{项目编号}}'])
        grid = grid.replace('<w:tbl>', '<w:tbl><w:tblGrid><w:gridCol w:w="4200"/>'
                            '<w:gridCol w:w="1200"/></w:tblGrid>')
        pic = PIC.replace('<a:graphic>', '<wp:docPr id="5" name="SECRET" descr="SECRET"/><a:graphic>')
        raw = sample(section('图表') + grid + (f'<w:p>{pic}</w:p>'+p('图 1 SECRET')+p('注：SECRET'))*2)
        reads = []
        original = ZipFile.read
        def track(book, name, *args, **kwargs):
            reads.append(name)
            return original(book, name, *args, **kwargs)
        with patch.object(ZipFile, 'read', track):
            plan = derive.inspect(raw)
            draft = derive.build(raw, plan)
        self.assertNotIn('word/media/old.png', reads)
        self.assertEqual((plan[0]['fields'], plan[0]['tables'], plan[0]['images']), (['项目编号'],1,2))
        parts = contents(draft)
        self.assertEqual([v for k,v in parts.items() if '/media/' in k], [doc.BLANK]*2)
        root = ET.fromstring(parts[MAIN])
        self.assertEqual([n.get(W+'w') for n in root.iter(W+'gridCol')], ['4200','1200'])
        self.assertEqual([n.get('cy') for n in root.iter(derive.WP+'extent')], ['600','600'])
        self.assertNotIn(b'SECRET',parts[MAIN])
        text = [b['text'] for b in blocks(draft) if b['kind']=='text']
        self.assertEqual(text, ['图表']+[derive.REVIEW]*5+['{{项目编号}}']+[derive.REVIEW]*4)
        a,b = [x['id'] for x in blocks(draft) if x['kind']=='image']
        result = doc.render(draft, {a:image(111)})
        self.assertEqual(doc.read_image(result,a), image(111))
        self.assertEqual(doc.read_image(result,b), doc.BLANK)

    def test_linked_header_footer_are_review_slots_without_the_old_links(self):
        raw = sample(section('概况'))
        main = contents(raw)[MAIN].decode().replace('<w:sectPr>', '<w:sectPr>'
            '<w:headerReference r:id="oldH" w:type="default"/><w:footerReference r:id="oldF" w:type="default"/>')
        rels = (f'<Relationship Id="oldH" Type="{R}/header" Target="header1.xml"/>'
                f'<Relationship Id="oldF" Type="{R}/footer" Target="footer1.xml"/>')
        raw = sample('', {MAIN:main}, rels)
        draft = derive.build(raw, derive.inspect(raw))
        self.assertEqual([b['text'] for b in blocks(draft)], ['概况',derive.REVIEW,derive.REVIEW])
        parts = contents(draft)
        links = {n.get('Id'):n.get('Target') for n in ET.fromstring(parts[derive.RELS]).iter('{'+REL+'}Relationship')}
        for tag in ('headerReference','footerReference'):
            ref = ET.fromstring(parts[MAIN]).find('.//'+W+tag)
            self.assertIn('word/'+links[ref.get(doc.R+'id')], parts)

    def test_inherited_hidden_style_is_not_a_label_and_heading_level_survives(self):
        styles = (f'<w:styles {NS}><w:style w:styleId="base"><w:name w:val="标题 2"/></w:style>'
                  '<w:style w:styleId="study"><w:basedOn w:val="base"/></w:style>'
                  '<w:style w:styleId="secret"><w:rPr><w:vanish/></w:rPr></w:style>'
                  '<w:style w:styleId="hidden"><w:basedOn w:val="secret"/></w:style>'
                  '<w:style w:styleId="normal" w:default="1" w:type="paragraph"/>'
                  '<w:style w:styleId="list" w:default="1" w:type="numbering"/></w:styles>')
        raw = sample(section('项目概况') + '<w:p><w:pPr><w:pStyle w:val="hidden"/></w:pPr>'
                     '<w:r><w:t>SECRET：42</w:t></w:r></w:p>', {derive.STYLES:styles})
        plan = derive.inspect(raw)
        self.assertEqual(plan[0]['fields'], [])
        draft = derive.build(raw, plan)
        parts = contents(draft)
        self.assertNotIn(b'SECRET', parts[MAIN])
        self.assertEqual(ET.fromstring(parts[MAIN]).find('.//'+W+'outlineLvl').get(W+'val'), '1')
        styles = ET.fromstring(parts[derive.STYLES])
        self.assertEqual(len([s for s in styles if s.get(W+'default')=='1']), 1)

    def test_preserves_explicit_page_breaks_fonts_and_label_value_run_boundaries(self):
        raw = sample(section('标题') + '<w:p><w:pPr><w:pageBreakBefore/></w:pPr><w:r><w:rPr><w:b/>'
                     '<w:rFonts w:ascii="Arial" w:eastAsia="宋体"/></w:rPr><w:t>编号：</w:t></w:r>'
                     '<w:r><w:rPr><w:color w:val="174C83"/></w:rPr><w:t>old</w:t></w:r></w:p>'
                     '<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
        draft = derive.build(raw, derive.inspect(raw))
        updated = doc.render(draft, {blocks(draft)[1]['id']:'编号：NEW-102'})
        root = ET.fromstring(contents(updated)[MAIN])
        self.assertEqual(root.find('.//'+W+'pgSz').get(W+'h'), '15000')
        self.assertIsNotNone(root.find('.//'+W+'pageBreakBefore'))
        self.assertEqual(root.find('.//'+W+'br').get(W+'type'), 'page')
        label, value = root.findall('.//'+W+'p')[1].findall(W+'r')
        self.assertEqual(label.find('.//'+W+'rFonts').get(W+'eastAsia'), '宋体')
        self.assertEqual(value.find('.//'+W+'color').get(W+'val'), '174C83')
        self.assertEqual(value.find(W+'t').text, 'NEW-102')

    def test_unstyled_body_gets_approved_heading_and_bad_inputs_stop(self):
        raw = sample(p('项目编号：A'))
        self.assertFalse(derive.inspect(raw)[0]['heading'])
        row = dict(id=1, title='新标题', fields=[])
        self.assertEqual([b['text'] for b in blocks(derive.build(raw,[row]))], ['新标题'])
        for rows in ([], [row, row], [dict(row,id=-1)], [dict(row,title='{{隐藏}}')],
                     [dict(row,fields=['待填写'])], [dict(row,fields=['编号：A'])]):
            with self.assertRaises(ValueError):
                derive.build(raw, rows)
        for body in ('<w:p><w:r><w:drawing/></w:r></w:p>', '<w:sdt/>', '<w:p><w:r><w:pict/></w:r></w:p>'):
            with self.assertRaises(ValueError):
                derive.inspect(sample(body))
