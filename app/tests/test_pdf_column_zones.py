"""Whole-page reading order with independently verified tables and short columns."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_bridge
import atlas
import pdf_column_verify as verify


class ColumnZoneTests(unittest.TestCase):
    def make_page(self, reversed_blocks=False):
        from reportlab.pdfgen.canvas import Canvas

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'short-columns.pdf'
        pdf = Canvas(str(path), pagesize=(600, 800))
        for top, label in [(650, 'Upper'), (350, 'Lower')]:
            for x, side in ((335, 'right'), (70, 'left')) if reversed_blocks else ((70, 'left'), (335, 'right')):
                for i in range(3):
                    pdf.drawString(x, top - i * 20, f'{label} {side} paragraph {i} ends here!')
            if label == 'Lower':
                continue
            for x in (65, 220, 375, 530):
                pdf.line(x, 430, x, 490)
            for y in (430, 460, 490):
                pdf.line(65, y, 530, y)
            for i in range(2):
                for j in range(3):
                    pdf.drawString(75 + j * 155, 470 - i * 30, f'Cell-{i}-{j}')
        pdf.save()
        return path

    def test_native_order_and_every_grid_cell_agree(self):
        pdf = self.make_page()
        historical = verify.verify_pages(pdf, [1], prefer_paragraphs=True)[1]
        self.assertTrue(historical['native_flow'])
        self.assertEqual(historical['table_count'], 1)
        self.assertEqual(historical['covered_lines'], 12)
        sheet, = atlas.layout_pdf(pdf)
        verify.apply_reading_order(pdf, [sheet])
        self.assertEqual(sheet['column_order'], 'verified')
        self.assertEqual(sheet['tables'][0]['rows'][1], ['Cell-1-0', 'Cell-1-1', 'Cell-1-2'])
        self.assertNotIn('_cells', sheet['tables'][0])
        body = [row['t'] for row in sheet['lines'] if row['k'] == 'body']
        self.assertEqual(body, [f'{zone} {side} paragraph {i} ends here!'
                                for zone in ('Upper', 'Lower') for side in ('left', 'right') for i in range(3)])

    def test_four_illustrations_share_one_caption_and_never_enter_body_text(self):
        from PIL import Image
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen.canvas import Canvas

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'panels.pdf'
        pdf = Canvas(str(path), pagesize=(620, 820))
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        pdf.setFont('STSong-Light', 11)
        prose = [f'步骤{n}：双足保持平行，调整好身体姿势后继续练习。' for n in range(1, 6)]
        for index, line in enumerate(prose):
            pdf.drawString(65, 610 - index * 19, line)
        img = ImageReader(Image.new('RGB', (40, 82), 'gray'))
        for index, letter in enumerate('abcd'):
            x = 353 + 52 * index
            pdf.drawImage(img, x, 530, 42, 82)
            pdf.drawCentredString(x + 21, 520, letter)
        pdf.drawCentredString(452, 501, '图3-2　动作示意图')
        pdf.save()
        sheet, = atlas.layout_pdf(path)
        verify.apply_reading_order(path, [sheet])
        self.assertEqual(sheet['column_order'], 'verified')
        self.assertEqual([r['t'] for r in sheet['lines'] if r['k'] == 'body'], prose)
        self.assertEqual(set('abcd') | {'图3-2　动作示意图'},
                         {r['t'] for r in sheet['lines'] if r['k'] == 'caption'})
        self.assertEqual(verify.verify_pages(path, [1])[1]['covered_lines'], len(prose))

    def test_wrong_table_cell_or_wrong_source_sequence_cannot_pass(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                pdf = self.make_page(reversed_blocks=reverse)
                sheet, = atlas.layout_pdf(pdf)
                if not reverse:
                    sheet['tables'][0]['rows'][0][2] = 'Cell-1-2'
                verify.apply_reading_order(pdf, [sheet])
                self.assertNotEqual(sheet.get('column_order'), 'verified')


if __name__ == '__main__':
    unittest.main()
