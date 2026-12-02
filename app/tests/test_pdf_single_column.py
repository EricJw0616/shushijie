"""An old PDF reader's detached numbers must not be treated as another column."""
import copy
from pathlib import Path
import re
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_bridge
import atlas
from pdf_single_column import verify_prose_pages, verify_single_column_pages


class SingleColumnProofTests(unittest.TestCase):
    def source(self, twin=False):
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen.canvas import Canvas

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'book.pdf'
        canvas = Canvas(str(path), pagesize=(500, 700))
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        canvas.setFont('STSong-Light', 12)
        for i in range(9):
            text = '研究团队在%d年记录了植物样本的数量' % (2010 + i)
            if twin:
                canvas.drawString(50, 560 - i * 25, text)
                canvas.drawString(285, 560 - i * 25, '隔壁栏是另一种植物的记录。')
            else:
                canvas.drawString(50, 560 - i * 25, text + '，并做了详细的比较和说明。')
        canvas.save()
        sheet = atlas.layout_pdf(path)[0]
        old = dict(sheet, lines=[])
        for row in sheet['lines']:
            match = re.search(r'20[0-9]{2}', row['t'])
            if not match:
                old['lines'].append(dict(row))
                continue
            # Keep the printed glyphs, but simulate the displaced numeral
            # fragment saved separately by the former reader.
            old['lines'].append(dict(row, t=row['t'][:match.start()] + row['t'][match.end():]))
            left = row['x0'] + pdfmetrics.stringWidth(row['t'][:match.start()], 'STSong-Light', 12)
            right = left + pdfmetrics.stringWidth(match.group(), 'STSong-Light', 12)
            old['lines'].append(dict(row, t=match.group(), x0=left, x1=right, k='header'))
        return path, old

    def test_numbers_return_to_the_original_sentence(self):
        path, old = self.source()
        proof = verify_single_column_pages(path, {1: old})[1]
        self.assertTrue(proof['archive_aligned'])
        self.assertTrue(proof['verified_single_column'])
        text = ''.join(''.join(b) for b in proof['bands'])
        self.assertIn('研究团队在2010年记录', text)
        self.assertIn('研究团队在2018年记录', text)
        self.assertEqual(proof['total_lines'], 9)

        missing = copy.deepcopy(old)
        missing['lines'].pop(1)
        self.assertEqual(verify_single_column_pages(path, {1: missing}), {})
        swapped = copy.deepcopy(old)
        swapped['lines'][0]['t'] = swapped['lines'][0]['t'].replace('研究', '究研')
        self.assertEqual(verify_single_column_pages(path, {1: swapped}), {})
        self.assertEqual(verify_single_column_pages(path, {1: {'page': 1, 'lines': 'x'}}), {})

    def test_row_major_drawing_does_not_certify_real_parallel_columns(self):
        path, old = self.source(twin=True)
        self.assertEqual(verify_single_column_pages(path, {1: old}), {})
        self.assertEqual(verify_prose_pages(path, (1,)), {})
        path.write_bytes(b'Invalid PDF')
        self.assertEqual(verify_single_column_pages(path, {1: old}), {})

    def test_two_pdf_readers_agree_on_physical_prose_order_and_digits(self):
        path, _ = self.source()
        proof = verify_prose_pages(path, (1,))[1]
        self.assertEqual(len(proof['lines']), 9)
        self.assertIn('在2010年记录', proof['lines'][0]['t'])
        self.assertIn('在2018年记录', proof['lines'][-1]['t'])
