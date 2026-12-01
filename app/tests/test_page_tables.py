from io import BytesIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image
from reportlab.pdfgen import canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import page_tables
import pdf_source_preview
import store


class PageTableTests(unittest.TestCase):
    def test_rotating_a_native_table_recovers_order_and_rowspan(self):
        with TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'landscape-table.pdf')
            writer = canvas.Canvas(path, pagesize=(380, 480))
            writer.translate(340, 60)
            writer.rotate(90)
            for x in (0, 100, 220):
                writer.line(x, 0, x, 120)
            for y in (0, 40, 80, 120):
                writer.line(100 if y == 40 else 0, y, 220, y)
            for x, y, text in ((8, 103, 'Intensity band'), (108, 103, 'Training method'),
                               (8, 49, 'High intensity'), (108, 55, 'Long intervals'),
                               (108, 15, 'Short intervals')):
                writer.drawString(x, y, text)
            writer.save()
            with self.assertRaisesRegex(ValueError, '方向'):
                page_tables.read(path, 1, 0)
            extracted = page_tables.read(path, 1, 90)
            self.assertEqual(extracted['rows'], [['Intensity band', 'Training method'],
                                                 ['High intensity', 'Long intervals'], ['', 'Short intervals']])
            self.assertEqual(extracted['merges'], [{'row': 1, 'col': 0, 'row_span': 2, 'col_span': 1}])
            self.assertAlmostEqual(extracted['column_widths'][0], 100 * 100 / 220)
            self.assertAlmostEqual(sum(extracted['column_widths']), 100)
            with patch.object(store, 'original_pdf', return_value=path):
                with Image.open(BytesIO(pdf_source_preview.render('B70', 1))) as original, \
                     Image.open(BytesIO(pdf_source_preview.render('B70', 1, 90))) as rotated:
                    self.assertEqual(rotated.size, original.size[::-1])
                with self.assertRaises(ValueError):
                    pdf_source_preview.render('B70', 1, 17)

    def test_merge_cannot_hide_supplied_text(self):
        with self.assertRaisesRegex(ValueError, '覆盖'):
            page_tables.validate({'rows': [['标题', '数值'], ['另一段文字', '40']],
                                  'merges': [{'row': 0, 'col': 0, 'row_span': 2, 'col_span': 1}]})

    def test_tagged_text_joins_wrapping_and_keeps_independent_entries(self):
        marks = {1: 0, 2: 1, 3: 1, 4: 2, 5: 3}
        runs = ((1, '有球练习', 8, 32), (2, '第一组进', 8, 36), (3, '攻', 8, 14),
                (4, '或休息20', 8, 34), (5, 'min', 8, 19))
        chars = [{'mcid': mark, 'text': text, 'x0': left, 'x1': right} for mark, text, left, right in runs]
        text = '有球练习\n第一组进\n攻\n或休息20\nmin'
        self.assertEqual(page_tables._reading_text(chars, marks, text, 80), '有球练习\n第一组进攻\n或休息20min')
        self.assertEqual(page_tables._reading_text(chars, {}, text, 80), text)


if __name__ == '__main__':
    unittest.main()
