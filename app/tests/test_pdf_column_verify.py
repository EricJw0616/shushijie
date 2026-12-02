"""Two native readers must agree on the geometry and the literal prose."""
from contextlib import closing
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_bridge
import atlas
import pdf_column_verify as verify


class PDFColumnVerificationTests(unittest.TestCase):
    def make_pdf(self, table=False, heading_last=False, split_band=False):
        from reportlab.pdfgen import canvas

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'columns.pdf'
        pdf = canvas.Canvas(str(path), pagesize=(600, 800))
        pdf.drawString(215, 730, 'Full width source heading')
        for index in range(6):
            y = 680 - 21 * index
            pdf.drawString(66, y, '17' if index == 1 else f'Left proof 2023, row {index}.')
            pdf.drawString(330, y, f'Right source paragraph, row {index}.')
        if split_band:
            pdf.drawString(215, 627, 'Full width source divider')
        if table:
            pdf.drawString(66, 535, 'Old cell wording 340')
            pdf.drawString(330, 535, 'Other cell wording 820')
            for index in range(6):
                y = 483 - 21 * index
                pdf.drawString(66, y, f'Left after table, line {index}.')
                pdf.drawString(330, y, f'Right after table, line {index}.')
        if heading_last:
            pdf.drawString(66, 705, 'Left source notes')
            pdf.drawString(330, 705, 'Right source notes')
        pdf.showPage()
        pdf.drawString(66, 680, 'Another physical page is not part of the request.')
        if split_band:
            pdf.showPage()
            for index in range(6):
                y = 680 - 21 * index
                pdf.drawString(66, y, f'A. Key {index}')
                pdf.drawString(330, y, f'B. Key {index}')
        pdf.save()
        return path

    def make_mixed_page(self, obstacle=''):
        from reportlab.pdfgen import canvas

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'mixed.pdf'
        pdf = canvas.Canvas(str(path), pagesize=(600, 800))
        for index in range(6):
            pdf.drawString(66, 700 - 21 * index, f'Left numbered observations {index}')
            pdf.drawString(355, 700 - 21 * index, f'Right numbered questions {index}')
        pdf.drawString(95, 450, 'Document the results and compare the performance of the revised cabinet with')
        pdf.drawString(70, 430, 'the previous version and keep a record of the observations from 12 careful trials using')
        pdf.drawString(70, 385 if obstacle == 'line gap' else 410,
                       'the approved checklist' + ('' if obstacle == 'no ending' else '!'))
        pdf.drawString(80, 250, 'Lower diagram annotation 340')
        pdf.drawString(416, 250, 'Lower diagram annotation 820')
        if obstacle == 'figure':
            pdf.rect(75, 420, 300, 6)
        if obstacle == 'same baseline':
            pdf.drawString(465, 410, 'Nearby dimension 53')
        pdf.save()
        return path

    def make_illustrated_page(self, *, artwork=True, boxed_text=False):
        from PIL import Image, ImageDraw
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen import canvas

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / 'figure.pdf'
        pdf = canvas.Canvas(str(path), pagesize=(600, 800))
        if artwork:
            image = Image.new('RGB', (45, 145), 'white')
            ImageDraw.Draw(image).rectangle((5, 5, 39, 139), outline='black')
            pdf.drawImage(ImageReader(image), 412, 250, 45, 145)
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        pdf.setFont('STSong-Light', 12)
        for row, text in enumerate(('正文第一行完整说明图纸的准确度和设计信息',
                                    '正文第二行提供绘图时的清晰步骤与实验依据',
                                    '正文最后一行介绍执行之前要考虑的多个问题')):
            pdf.drawString(60, 375 - 22 * row, text)
        pdf.drawString(423, 333, '20cm')
        pdf.drawString(423, 270, '先检查，' if boxed_text else '点位甲')
        pdf.drawString(60, 235, '这个操作需要先检查全部材料并且按照正确顺序排列所有原件')
        pdf.setFont('STSong-Light', 10)
        pdf.drawString(399, 235, '图2.1　示例结构图')
        pdf.save()
        return path

    def make_paired_figures(self, captions=2, continuous_columns=False):
        from PIL import Image
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen import canvas

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'paired-figures.pdf'
        pdf = canvas.Canvas(str(path), pagesize=(600, 800))
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        pdf.setFont('STSong-Light', 11)
        def draw_upper(side, x):
            for row in range(6):
                pdf.drawString(x, 700 - row * 20, f'上方第{side}栏第{row}行正文记录读者需要的信息。')

        def draw_figure(side, x):
            pdf.drawImage(ImageReader(Image.new('RGB', (40, 40), 'gray')), x, 320, 218, 170)
            pdf.drawString(x + 75, 380, str(17 + side))
            if side < captions:
                pdf.drawCentredString(x + 109, 304, f'图2.{side + 1}　结构示意图')

        def draw_lower(side, x):
            for row in range(3):
                pdf.drawString(x, 260 - row * 20, f'下方第{side}栏第{row}行正文记录读者需要的信息。')

        columns = ((0, 61), (1, 320))
        regions = (draw_upper, draw_figure, draw_lower)
        if continuous_columns:
            for side, x in columns:
                for draw in regions:
                    draw(side, x)
        else:
            for draw in regions:
                for side, x in columns:
                    draw(side, x)
        pdf.save()
        return path

    def test_two_independently_captioned_figures_split_the_columns_into_reading_zones(self):
        pdf = self.make_paired_figures()
        sheet = atlas.layout_pdf(pdf)[0]
        verify.apply_reading_order(pdf, [sheet])
        self.assertEqual(sheet['column_order'], 'verified')
        body = [line for line in sheet['lines'] if line['k'] == 'body']
        self.assertEqual([body[i]['t'][:4] for i in (0, 6, 12, 15)],
                         ['上方第0', '上方第1', '下方第0', '下方第1'])
        self.assertEqual(len(body), 18)
        historical = verify.verify_pages(pdf, [1])[1]
        self.assertTrue(historical['full_coverage'])
        self.assertEqual([len(block) for block in historical['bands']], [6, 6, 3, 3])
        self.assertEqual({line['t'] for line in sheet['lines'] if line['k'] == 'caption'},
                         {'17', '18', '图2.1　结构示意图', '图2.2　结构示意图'})

    def test_figure_geometry_alone_does_not_prove_cross_column_reading_order(self):
        pdf = self.make_paired_figures(continuous_columns=True)
        sheet = atlas.layout_pdf(pdf)[0]
        verify.apply_reading_order(pdf, [sheet])
        self.assertEqual(sheet['column_order'], 'unresolved')
        self.assertNotIn(1, verify.verify_pages(pdf, [1]))

    def test_second_figure_without_verified_caption_does_not_create_a_boundary(self):
        pdf = self.make_paired_figures(captions=1)
        sheet = atlas.layout_pdf(pdf)[0]
        verify._apply_figure_roles(pdf, [sheet])
        self.assertNotIn('_paired_figures', sheet)

    def test_numeric_mismatch_in_lower_block_or_figure_keeps_the_page_open(self):
        for target in ('下方第1栏第2行', '18'):
            with self.subTest(target=target):
                pdf = self.make_paired_figures()
                sheet = atlas.layout_pdf(pdf)[0]
                line = next(line for line in sheet['lines'] if line['t'].startswith(target))
                line['t'] = line['t'].replace('2', '9') if target != '18' else '19'
                verify.apply_reading_order(pdf, [sheet])
                self.assertNotEqual(sheet['column_order'], 'verified')
                self.assertNotIn(line['t'], [line['t'] for line in sheet['lines'] if line['k'] == 'body'])

    def test_whole_prose_page_keeps_columns_and_numeric_lines_separate(self):
        pdf = self.make_pdf()
        found = verify.verify_pages(pdf, [1, 1, None, True])
        self.assertEqual(set(found), {1})
        proof = found[1]
        self.assertTrue(proof['full_coverage'])
        self.assertEqual(proof['covered_lines'], 13)
        header, left, right = proof['bands']
        self.assertEqual(header, ('Full width source heading',))
        self.assertEqual(left[1], '17')
        self.assertEqual(left[-1], 'Left proof 2023, row 5.')
        self.assertTrue(all(line.startswith('Right') for line in right))

    def test_uses_physical_order_when_headings_were_painted_last(self):
        from pypdfium2 import PdfDocument

        pdf = self.make_pdf(heading_last=True)
        with closing(PdfDocument(pdf)) as document, closing(document[0]) as page:
            with closing(page.get_textpage()) as text_page:
                native = text_page.get_text_bounded(65, 545, 210, 718)
        self.assertLess(native.index('Left proof'), native.index('Left source notes'))
        proof = verify.verify_pages(pdf, [1])[1]
        self.assertTrue(proof['full_coverage'])
        self.assertEqual(proof['covered_lines'], 15)
        _, left, right = proof['bands']
        self.assertEqual(left[:3], ('Left source notes', 'Left proof 2023, row 0.', '17'))
        self.assertEqual(right[:2], ('Right source notes', 'Right source paragraph, row 0.'))

    def test_disordered_band_requires_distinct_line_locations_and_exact_digits(self):
        pdf = self.make_pdf(heading_last=True)
        for error in ('overlap', 'reordered digits'):
            with self.subTest(error=error):
                sheet = atlas.layout_pdf(pdf, page_numbers={1})[0]
                altered = next(line for line in sheet['lines'] if line['t'] == 'Left proof 2023, row 2.')
                if error == 'overlap':
                    numeral = next(line for line in sheet['lines'] if line['t'] == '17')
                    altered['top'] = numeral['top'] + 1
                else:
                    altered['t'] = altered['t'].replace('2023', '2302')
                with patch.object(atlas, 'layout_pdf', return_value=[sheet]):
                    proof = verify.verify_pages(pdf, [1])[1]
                self.assertFalse(proof['full_coverage'])
                self.assertFalse(any(text.startswith('Left') or text == '17'
                                     for band in proof['bands'] for text in band))

    def test_interleaved_rows_without_a_provable_band_stay_out_of_body(self):
        pdf = self.make_pdf(split_band=True)
        sheets = atlas.layout_pdf(pdf)
        mixed, ordinary, choices = sheets
        self.assertIsNone(verify._candidate(mixed))
        self.assertIsNotNone(verify.interleaved_runs(mixed))
        self.assertIsNone(verify.interleaved_runs(choices))
        verify.apply_reading_order(pdf, sheets)
        self.assertEqual(mixed['column_order'], 'unresolved')
        self.assertNotIn('column_order', ordinary)
        self.assertNotIn('column_order', choices)
        self.assertTrue(any(line['k'] == 'column_pending' and 'Left proof' in line['t']
                            for line in mixed['lines']))
        body = atlas.pages_to_text(sheets)
        self.assertNotIn('Left proof', body)
        self.assertIn('Another physical page', body)
        self.assertIn('A. Key 5', body)
        verify.apply_reading_order(pdf, sheets)
        self.assertEqual(mixed['column_order'], 'unresolved')

    def test_changed_digits_stop_the_whole_affected_band(self):
        pdf = self.make_pdf()
        sheet = atlas.layout_pdf(pdf, page_numbers={1})[0]
        altered = next(line for line in sheet['lines'] if 'Left proof 2023, row 2.' in line['t'])
        altered['t'] = altered['t'].replace('2023', '2033')
        with patch.object(atlas, 'layout_pdf', return_value=[sheet]) as native:
            proof = verify.verify_pages(pdf, [1])[1]
        native.assert_called_once_with(pdf, page_numbers={1})
        self.assertFalse(proof['full_coverage'])
        self.assertEqual(proof['covered_lines'], 7)
        self.assertFalse(any('Left' in line or line == '17' for band in proof['bands'] for line in band))
        self.assertTrue(any(band[-1] == 'Right source paragraph, row 5.' for band in proof['bands']))

    def test_a_known_table_cannot_be_flattened_into_recovered_prose(self):
        pdf = self.make_pdf(table=True)
        sheet = atlas.layout_pdf(pdf, page_numbers={1})[0]
        sheet['tables'] = [{'bounds': [60, 245, 552, 284], 'rows': [['340', '820']]}]
        with patch.object(atlas, 'layout_pdf', return_value=[sheet]):
            proof = verify.verify_pages(pdf, [1])[1]
        self.assertEqual(proof['table_count'], 1)
        self.assertFalse(proof['full_coverage'])
        self.assertTrue(any('Left after table, line 5.' in band for band in proof['bands']))
        self.assertFalse(any('cell wording' in line for band in proof['bands'] for line in band))

    def test_reported_vertical_order_is_not_automatically_changed(self):
        pdf = self.make_pdf()
        sheet = atlas.layout_pdf(pdf, page_numbers={1})[0]
        sheet['layout_review'] = 'vertical_text_order'
        with patch.object(atlas, 'layout_pdf', return_value=[sheet]):
            self.assertEqual(verify.verify_pages(pdf, [1]), {})

    def test_mixed_page_retains_exact_complete_paragraph_but_not_diagram_or_lists(self):
        pdf = self.make_mixed_page()
        sheet = atlas.layout_pdf(pdf)[0]
        verify.apply_reading_order(pdf, [sheet])
        self.assertEqual(sheet['column_order'], 'partial')
        body = [line for line in sheet['lines'] if line['k'] == 'body']
        self.assertEqual(len(body), 3)
        self.assertTrue(all(line['column_verified'] and line['col'] == 0 for line in body))
        self.assertEqual(body[-1]['t'], 'the approved checklist!')
        self.assertIn('Lower diagram annotation 340', {line['t'] for line in sheet['lines']
                                                       if line['k'] == 'column_pending'})

    def test_isolated_paragraph_rejects_obstacles_incomplete_or_unmatched_text(self):
        for obstacle in ('figure', 'table', 'same baseline', 'line gap', 'no ending', 'changed number'):
            with self.subTest(obstacle=obstacle):
                pdf = self.make_mixed_page(obstacle)
                sheet = atlas.layout_pdf(pdf)[0]
                if obstacle == 'changed number':
                    line = next(line for line in sheet['lines'] if '12 careful trials' in line['t'])
                    line['t'] = line['t'].replace('12 careful trials', '21 careful trials')
                if obstacle == 'table':
                    sheet['tables'] = [{'bounds': [75, 376, 375, 382]}]
                verify.apply_reading_order(pdf, [sheet])
                self.assertEqual(sheet['column_order'], 'unresolved')
                self.assertFalse(any(line['k'] == 'body' for line in sheet['lines']))

    def test_illustration_labels_and_same_baseline_caption_separate_from_prose(self):
        pdf = self.make_illustrated_page()
        sheet = atlas.layout_pdf(pdf)[0]
        self.assertTrue(any('所有原件图2.1' in line['t'] for line in sheet['lines']))
        verify.apply_reading_order(pdf, [sheet])
        self.assertEqual({line['t'] for line in sheet['lines'] if line['k'] == 'caption'},
                         {'20cm', '点位甲', '图2.1　示例结构图'})
        self.assertTrue(atlas.pages_to_text([sheet]).endswith('排列所有原件'))
        self.assertNotIn('20cm', atlas.pages_to_text([sheet]))

    def test_caption_wording_alone_and_artwork_with_sentence_text_do_not_hide_prose(self):
        for case in ('no artwork', 'boxed text', 'geometry mismatch'):
            with self.subTest(case=case):
                pdf = self.make_illustrated_page(artwork=case != 'no artwork', boxed_text=case == 'boxed text')
                sheet = atlas.layout_pdf(pdf)[0]
                if case == 'geometry mismatch':
                    sheet['w'] += 20
                original = atlas.pages_to_text([sheet])
                verify.apply_reading_order(pdf, [sheet])
                self.assertEqual(atlas.pages_to_text([sheet]), original)

    def test_unmatched_illustration_digits_remain_pending_without_polluting_prose(self):
        pdf = self.make_illustrated_page()
        sheet = atlas.layout_pdf(pdf)[0]
        number = next(line for line in sheet['lines'] if line['t'] == '20cm')
        number['t'] = '21cm'
        verify.apply_reading_order(pdf, [sheet])
        self.assertEqual(sheet['column_order'], 'partial')
        self.assertIn('21cm', {line['t'] for line in sheet['lines'] if line['k'] == 'column_pending'})
        self.assertTrue(atlas.pages_to_text([sheet]).endswith('排列所有原件'))
