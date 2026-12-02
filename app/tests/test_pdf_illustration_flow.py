"""General figure/body partition with different media and column heights."""
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import closing

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_bridge
import atlas
import pdf_column_verify as columns
from pdf_illustration_flow import illustrated_flow, row_painted_prose


class IllustrationFlowTests(unittest.TestCase):
    def drawing(self, sentence_in_box=False):
        from PIL import Image
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen.canvas import Canvas

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'mixed.pdf'
        pdf = Canvas(str(path), pagesize=(600, 800))
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        pdf.setFont('STSong-Light', 11)
        pdf.drawString(65, 700, '左栏先介绍练习动作。')
        # A single shape in one engine, separate fine rules in the other.
        graph = pdf.beginPath()
        for x in (75, 145, 215):
            graph.moveTo(x, 600)
            graph.lineTo(x, 670)
        graph.moveTo(75, 605)
        graph.lineTo(250, 605)
        pdf.drawPath(graph)
        pdf.setFont('STSong-Light', 9)
        pdf.drawString(80, 625, '开始')
        pdf.drawString(170, 625, '终点')
        if sentence_in_box:
            pdf.drawString(78, 642, '这一行是图框之中需要保留下来的完整正文。')
        pdf.drawCentredString(161, 585, '图4-8　练习场地')
        pdf.setFont('STSong-Light', 11)
        pdf.drawString(85, 550, '练习者需要一直向前移动，')
        pdf.drawString(325, 700, '直至抵达对面的终点。')
        pdf.drawString(347, 670, '以下两幅照片共同表示动作过程。')
        bitmap = ImageReader(Image.new('RGB', (20, 20), 'green'))
        pdf.drawImage(bitmap, 325, 555, 84, 87)
        pdf.drawImage(bitmap, 422, 555, 88, 65)
        pdf.setFont('STSong-Light', 9)
        pdf.drawCentredString(418, 540, '图4-9　动作的两个阶段')
        pdf.setFont('STSong-Light', 11)
        pdf.drawString(347, 510, '完成后可继续下一组练习。')
        pdf.save()
        return path

    def test_new_and_historical_proofs_keep_the_column_continuation_and_both_figures(self):
        path = self.drawing()
        proof = columns.verify_pages(path, [1], prefer_paragraphs=True)[1]
        self.assertTrue(proof['full_coverage'])
        self.assertIn('练习者需要一直向前移动，直至抵达对面的终点。', [''.join(b) for b in proof['bands']])
        self.assertEqual([r['caption'] for r in proof['figure_regions']], ['图4-8　练习场地', '图4-9　动作的两个阶段'])
        left, right = proof['figure_regions']
        self.assertEqual(set(left['labels']), {'开始', '终点'})
        self.assertEqual(right['labels'], [])
        self.assertEqual(right['box'], [325., 158., 510., 245.])
        sheet, = atlas.layout_pdf(path)
        columns.apply_reading_order(path, [sheet])
        self.assertEqual(sheet['column_order'], 'verified')
        self.assertEqual(sheet['figure_regions'], proof['figure_regions'])
        self.assertNotIn('_figure_primitives', sheet)
        self.assertEqual([r['t'] for r in sheet['lines'] if r['k'] == 'body'], [line for b in proof['bands'] for line in b])
        self.assertEqual(len([r for r in sheet['lines'] if r['k'] == 'caption']), 2)

    def test_matching_inventory_cannot_hide_moved_labels_or_real_boxed_prose(self):
        import pypdfium2 as pdfium

        for fault in ('exchanged_labels', 'boxed_prose', 'invented_photo'):
            with self.subTest(fault=fault):
                path = self.drawing(sentence_in_box=fault == 'boxed_prose')
                sheet, = atlas.layout_pdf(path)
                if fault == 'exchanged_labels':
                    first, second = (next(r for r in sheet['lines'] if r['t'] == word) for word in ('开始', '终点'))
                    first['t'], second['t'] = second['t'], first['t']
                elif fault == 'invented_photo':
                    # Moving a photograph invalidates its two-reader identity.
                    sheet['_figure_primitives'] = [b for b in sheet['_figure_primitives'] if b[0] < 300]
                with closing(pdfium.PdfDocument(path)) as doc, closing(doc[0]) as page, closing(page.get_textpage()) as txt:
                    self.assertIsNone(illustrated_flow(sheet, page, txt))

    def test_alternately_drawn_columns_require_a_printed_link_and_independent_column_evidence(self):
        text = [
            ['材料先按宽度排放在操作区。', '逐一测量每张纸片的长度。', '尺寸测好以后记录测量日期。',
             '最后将准备好的纸片送入干燥室。'],
            ['送入干燥室后应当关上室门。', '在规定时间之后取出纸片。', '观察每张纸片边缘的变化。',
             '将这次的观察结果记入档案。'],
        ]
        for fault in ('', 'parallel_notes', 'broken_column'):
            with self.subTest(fault=fault):
                sides = [[dict(t=s, top=100. + i * 26, bottom=111. + i * 26, x0=x)
                          for i, s in enumerate(words)] for x, words in zip((60, 320), text)]
                if fault == 'parallel_notes':
                    sides[1][0]['t'] = '另一种纸浆采用不同的温度。'
                painted = ''.join(a['t'] + b['t'] for a, b in zip(*sides))
                native = [''.join(r['t'] for r in side) for side in sides]
                if fault == 'broken_column':
                    native[1] = native[1][1:]
                result = row_painted_prose([], sides, painted, native)
                if fault:
                    self.assertIsNone(result)
                else:
                    self.assertEqual([left[0]['t'] for left, right in result], text[0] + text[1])
