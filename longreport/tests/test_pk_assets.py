"""Offline, synthetic attachment order and DOCX integrity checks."""
from io import BytesIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import pypdfium2 as pdfium
from PIL import Image

from longreport import docx_engine as doc, pk_assets, sources
from longreport.tests.test_sources import links, NS, package, picture, spreadsheet
from longreport.tests.test_workflow import word
from longreport.tests.test_pk_values import table, parsed


RULES = json.loads(Path(pk_assets.__file__).with_name('pk_rules.json').read_bytes())


def pdf(*widths):
    buf = BytesIO()
    with pdfium.PdfDocument.new() as book:
        for width in widths:
            book.new_page(width, 80).close()
        book.save(buf)
    return buf.getvalue()


def read(data):
    with ZipFile(BytesIO(data)) as book:
        xml = doc._xml(book, doc.MAIN)
        links = sources._links(book, doc.MAIN)
        sizes = []
        for node in xml.iter(doc.A+'blip'):
            with Image.open(BytesIO(book.read(links[node.get(doc.R+'embed')]))) as image:
                sizes.append(image.size)
        return ''.join(xml.itertext()), sizes, xml


class Appendices(unittest.TestCase):
    def test_pages_use_source_role_then_numeric_amendment_then_page(self):
        files = {
            '方案/方案变更10.pdf':pdf(78),
            '方案/方案变更2.pdf':pdf(77),
            '方案/试验方案.pdf':pdf(45,50),
            'CoA/受试药.pdf':pdf(61),
            'CoA/对照品.pdf':pdf(35,40),
            '方案/作废方案变更1.pdf':pdf(62),
        }
        with patch.object(sources,'_pdf',wraps=sources._pdf) as opened:
            output, origins, issues = pk_assets.render(word('正文','{{附录G}}','{{附录H}}'), RULES, files)
        self.assertEqual(opened.call_count,5)
        self.assertEqual(issues,{})
        self.assertEqual(set(origins),{'附录G','附录H'})
        text, sizes, root = read(output)
        self.assertEqual(text,'正文')
        self.assertEqual(sizes,[(w*3,240) for w in (35,40,61,45,50,77,78)])
        extents = list(root.iter('{*}extent'))
        self.assertEqual(len(extents),len(sizes))
        for item,(w,h) in zip(extents,sizes):
            self.assertAlmostEqual(int(item.get('cx')) / int(item.get('cy')),w/h,places=5)
        self.assertEqual(len({n.get('id') for n in root.iter('{*}docPr')}),7)
        self.assertEqual(sum(b['kind']=='image' for c in doc.scan(output)['chapters'] for b in c['blocks']),7)

    def test_failures_local_and_no_unused_render(self):
        files = {'方案/试验方案.pdf':pdf(50),'CoA/对照品.pdf':b'damaged',
                 '方案/方案变更甲.pdf':pdf(51),'方案/方案变更乙.pdf':pdf(52)}
        with patch.object(sources,'_render',wraps=sources._render) as render:
            output, _, issues = pk_assets.render(word('{{附录G}}','{{附录H}}','正文'),RULES,files)
        self.assertEqual(render.call_count,1)
        self.assertEqual(set(issues),{'附录G','附录H'})
        self.assertEqual(read(output)[:2],('正文',[(150,240)]))
        plain = word('只含正文')
        self.assertEqual(pk_assets.render(plain,RULES,files),(plain,{},{}))

    def test_duplicate_protocol_or_orphan_amendment(self):
        for files in ({'方案/试验方案1.pdf':pdf(50),'方案/试验方案2.pdf':pdf(77)},
                      {'方案/试验方案变更1.pdf':pdf(33)}):
            output, origins, issues = pk_assets.render(word('{{附录H}}'),RULES,files)
            self.assertIn('附录H',issues)
            self.assertFalse(origins)
            self.assertEqual(read(output)[:2],('',[]))

    def test_table_and_page_in_one_project(self):
        data = spreadsheet('')
        files = {'Data Summary/PK Conc.xlsx':data, 'Data Summary/PK Conc.pdf':pdf(66)}
        output, origins, issues = pk_assets.render(word('{{附录B}}','{{附录D}}'),RULES,files)
        text, sizes, root = read(output)
        self.assertNotIn('{{',text)
        self.assertIn('AUC0-t',text)
        self.assertEqual(len(list(root.iter(doc.W+'tbl'))),1)
        self.assertEqual(sizes,[(198,240)])
        self.assertIn('PK Conc.xlsx',origins['附录B'])
        self.assertIn('附录B',issues)  # Missing PK Param.

    def test_never_guess_native_excel_chart_or_conflicting_certificates(self):
        files = {'Data Summary/PK Conc.xlsx':spreadsheet(''),
                 'CoA/对照品1.pdf':pdf(30),'CoA/对照品2.pdf':pdf(60)}
        output, origins, issues = pk_assets.render(word('{{附录G}}','{{附录D}}'),RULES,files)
        self.assertEqual(set(issues),{'附录G','附录D'})
        self.assertFalse(origins)
        self.assertEqual(read(output)[:2],('',[]))

    def test_excel_embedded_images_follow_drawing_order_not_zip_order(self):
        parts = {
            'xl/workbook.xml': f'<workbook {NS}><sheets><sheet name="PK Conc" r:id="id1"/></sheets></workbook>',
            'xl/_rels/workbook.xml.rels': links('worksheets/sheet1.xml'),
            'xl/worksheets/sheet1.xml': f'<worksheet {NS}><drawing r:id="id1"/></worksheet>',
            'xl/worksheets/_rels/sheet1.xml.rels': links('../drawings/drawing1.xml'),
            'xl/drawings/_rels/drawing1.xml.rels': links('../media/first.png','../media/last.jpeg'),
            'xl/media/last.jpeg': picture('JPEG'),
            'xl/media/first.png': picture(),
        }
        pic = '<twoCellAnchor><pic><blipFill><a:blip r:embed="id{}"/></blipFill></pic></twoCellAnchor>'
        drawing = f'<wsDr {NS.replace("urn:drawing",doc.A[1:-1])}>{pic.format(1)}{pic.format(2)}</wsDr>'
        path = 'xl/drawings/drawing1.xml'
        parts[path] = drawing
        output, origins, issues = pk_assets.render(word('{{附录D}}'), RULES, {'PK Conc.xlsx':package(parts)})
        self.assertEqual(sorted(origins),['附录D'])
        self.assertIn('组间',issues['附录D'])
        with ZipFile(BytesIO(output)) as book:
            root = doc._xml(book, doc.MAIN)
            targets = sources._links(book,doc.MAIN)
            blobs = [book.read(targets[node.get(doc.R+'embed')]) for node in root.iter(doc.A+'blip')]
        self.assertEqual(blobs,[picture(),picture('JPEG')])
        parts[path] = drawing.replace(pic.format(2),'<twoCellAnchor><chart/></twoCellAnchor>')
        output, origins, issues = pk_assets.render(word('{{附录D}}'), RULES, {'PK Conc.xlsx':package(parts)})
        self.assertFalse(origins)
        self.assertIn('PDF',issues['附录D'])
        self.assertEqual(read(output)[:2],('',[]))

    def test_table_uses_existing_rows_and_distinguishes_a_sections(self):
        data = spreadsheet('')
        rows = sources.scan('table.xlsx',data)['items']
        filename = '项目/Provantis/BW.xlsx'
        with patch.object(sources,'scan',side_effect=AssertionError('no second scan')):
            output, origins, issues = pk_assets.render(word('{{附录A1}}'),RULES,{filename:data},{filename:rows})
        self.assertIn('表 A1 体重',read(output)[0])
        self.assertIn('天数',issues['附录A1'])
        self.assertIn('BW.xlsx',origins['附录A1'])

    def test_numbered_image_set_requires_unambiguous_source_order(self):
        paths = {'色谱图10.png':picture(), '色谱图2.jpg':picture('JPEG')}
        output, origins, issues = pk_assets.render(word('{{附录E}}'), RULES, paths)
        self.assertEqual(len(read(output)[1]),2)
        self.assertLess(origins['附录E'].index('色谱图2'),origins['附录E'].index('色谱图10'))
        self.assertIn('组别',issues['附录E'])
        paths['色谱图02.png'] = picture()
        output, origins, issues = pk_assets.render(word('{{附录E}}'), RULES, paths)
        self.assertFalse(origins)
        self.assertIn('附录E',issues)
        self.assertEqual(read(output)[:2],('',[]))

    def test_day_notes_join_by_named_keys_and_refuse_conflicting_batch(self):
        paths = {'Provantis/CO.docx':table(['Day','Observation'],['Day 2','A'],['Day 1','B']),
                 'Batch Summary.docx':table(['Group','Day'],['G1','1'],['G2','2']),
                 '方案/试验方案.docx':table(['组别','给药方式','给药剂量'],
                                             ['第2组','方式乙','原文乙'],['第1组','方式甲','原文甲'])}
        template = word('{{附录A2}}')
        output, origins, issues = pk_assets.render(template,RULES,paths,parsed(**paths))
        self.assertFalse(issues)
        text = read(output)[0]
        self.assertIn('Day 2，G2，方式乙，原文乙',text)
        self.assertIn('Day 1，G1，方式甲，原文甲',text)
        self.assertIn('Batch Summary',origins['附录A2'])
        self.assertIn('试验方案',origins['附录A2'])
        paths['Batch Summary.docx'] = table(['Group','Day'],['G1','1'],['G2','1'],['G2','2'])
        output, _, issues = pk_assets.render(template,RULES,paths,parsed(**paths))
        self.assertIn('附录A2',issues)
        self.assertNotIn('方式乙',read(output)[0])
        self.assertIn('Observation',read(output)[0])

    def test_chromatogram_requires_explicit_day_and_unique_group(self):
        batch = {'Batch Summary.docx':table(['组别','日程'],['G9','第2天'])}
        files = {**batch,'色谱图 Day 2.png':picture()}
        output, origins, issues = pk_assets.render(word('{{附录E}}'),RULES,files,parsed(**batch))
        self.assertFalse(issues)
        self.assertIn('Batch Summary',origins['附录E'])
        self.assertIn('G9',read(output)[0])
        output, _, issues = pk_assets.render(word('{{附录E}}'),RULES,
                                             {**batch,'色谱图 Day 3.png':picture()},parsed(**batch))
        self.assertIn('附录E',issues)
        self.assertNotIn('G9',read(output)[0])
        output, _, issues = pk_assets.render(word('{{附录E}}'),RULES,
                                             {**batch,'色谱图 Group 8 Day 2.png':picture()},parsed(**batch))
        self.assertIn('附录E',issues)
        self.assertNotIn('G9',read(output)[0])
