"""Independent font and figure evidence for retaining the text around a diagram."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_bridge
import atlas
import pdf_column_verify as verify


class EncodedFigureTests(unittest.TestCase):
    def setUp(self):
        from reportlab.pdfbase import cidfonts, pdfmetrics
        from reportlab.pdfgen.canvas import Canvas

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'layers.pdf'
        pdf = Canvas(str(self.path), pagesize=(600, 800))
        pdfmetrics.registerFont(cidfonts.UnicodeCIDFont('STSong-Light'))
        pdf.setFont('STSong-Light', 11)
        pdf.drawCentredString(300, 700, '表1-1　训练比较')
        for x in (60, 220, 380, 540):
            pdf.line(x, 635, x, 690)
        for y in (635, 660, 690):
            pdf.line(60, y, 540, y)
        for i in range(2):
            for j in range(3):
                pdf.drawString(70 + 160 * j, 670 - 24 * i, f'项目{i}{j}')

        # The figure alone uses an Identity-H font without a Unicode map.
        font = deepcopy(cidfonts.CIDFontInfo['STSong-Light'])
        font['Encoding'] = '/Identity-H'
        descendant = font['DescendantFonts'][0]
        descendant['CIDSystemInfo']['Ordering'] = '(Identity)'
        descendant['DW'] = 1000
        descendant.pop('W', None)
        resource = pdf._doc.Reference(cidfonts.structToPDF(font), 'FLayers')
        pdf._doc.idToObject['BasicFonts'].dict['FLayers'] = resource
        pdf.drawString(70, 604, '第一段先说明训练项目的安排。')
        for i in range(3):
            width, y = 75 + 35 * i, 538 - 35 * i
            pdf.setFillColorRGB(.85, .9, 1)
            pdf.rect(173 - width / 2, y, width, 31, stroke=0, fill=1)
            pdf.setFillColorRGB(0, 0, 0)
            pdf.addLiteral(f'BT /FLayers 9 Tf 1 0 0 1 151 {y + 10} Tm <0320047a30f6> Tj ET')
        pdf.drawCentredString(173, 450, '图1-1　分层示意图')
        pdf.drawString(92, 425, '训练项目所要求的基本能力包括力量、')
        pdf.drawString(325, 604, '耐力和协调能力。')
        pdf.drawString(347, 584, '其他项目可以另行选取。')
        pdf.save()

    def test_illustration_and_table_remain_separate_from_the_authored_paragraph(self):
        history = verify.verify_pages(self.path, [1], prefer_paragraphs=True)[1]
        self.assertTrue(history['full_coverage'])
        self.assertIn('训练项目所要求的基本能力包括力量、耐力和协调能力。',
                      [''.join(band) for band in history['bands']])
        sheet, = atlas.layout_pdf(self.path)
        verify.apply_reading_order(self.path, [sheet])
        self.assertEqual(sheet['column_order'], 'verified')
        self.assertEqual(sheet['tables'][0]['title'], '表1-1　训练比较')
        self.assertEqual(sheet['figure_encodings'], history['figure_encodings'])
        figure, = sheet['figure_encodings']
        self.assertEqual(figure['caption'], '图1-1　分层示意图')
        self.assertEqual(figure['box'], [100.5, 231., 245.5, 332.])
        self.assertEqual(len(figure['lines']), 3)
        self.assertTrue(all(row['t'] == '(cid:800)(cid:1146)(cid:12534)' for row in figure['lines']))
        self.assertFalse(any('(cid:' in row['t'] for row in sheet['lines']))
        self.assertEqual([row['t'] for row in sheet['lines'] if row['k'] == 'caption'],
                         ['表1-1　训练比较', '图1-1　分层示意图'])

    def test_mismatched_glyph_or_unverified_panel_blocks_the_figure_assignment(self):
        for fault in ('wrong_glyph', 'wrong_box', 'readable_body'):
            with self.subTest(fault=fault):
                sheet, = atlas.layout_pdf(self.path)
                row = next(row for row in sheet['lines'] if '(cid:' in row['t'])
                if fault == 'wrong_glyph':
                    row['t'] = row['t'].replace('800', '801')
                elif fault == 'wrong_box':
                    original = sheet['_artwork'][-2]
                    sheet['_artwork'][-2] = (70, 266, 276, 297)
                    sheet['_figure_primitives'] = [sheet['_artwork'][-2] if box == original else box
                                                   for box in sheet['_figure_primitives']]
                else:
                    row['t'] = '图内同时有一段可读正文。'
                verify.apply_reading_order(self.path, [sheet])
                self.assertFalse(sheet.get('figure_encodings'))
                self.assertNotEqual(sheet.get('column_order'), 'verified')
