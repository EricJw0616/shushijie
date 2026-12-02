"""A detached exponent must not discard unrelated columns, table notes or list items."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_bridge
import atlas
import pdf_column_verify as verify


class TableColumnFormulaTests(unittest.TestCase):
    def make_page(self):
        from reportlab.pdfgen.canvas import Canvas

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'table-and-exponents.pdf'
        pdf = Canvas(str(path), pagesize=(600, 800))
        for x, label in ((70, 'left'), (330, 'right')):
            pdf.drawString(x, 714, 'Instructions')
            for i in range(1, 4):
                pdf.drawString(x, 714 - i * 18, f'{i}. The {label} instruction number {i}!')
        for y in (598, 623, 648):
            pdf.line(65, y, 536, y)
        for x in (65, 220, 375, 536):
            pdf.line(x, 598, x, 648)
        for j, y in enumerate((632, 607)):
            for i, x in enumerate((75, 230, 385)):
                pdf.drawString(x, y, f'Cell-{j}-{i}')
        pdf.drawString(70, 570, 'Left heading')
        x = 70
        for value, raised in [('Value = a / b', False), ('2', True), (' (m', False), ('2', True), (').', False)]:
            size = 7 if raised else 12
            pdf.setFont('Helvetica', size)
            pdf.drawString(x, 545 + (5.5 if raised else 0), value)
            x += pdf.stringWidth(value, 'Helvetica', size)
        pdf.drawString(70, 521, 'Left text following the formula!')
        pdf.drawString(330, 570, 'Right heading')
        pdf.drawString(330, 545, 'Words in the other column on this line!')
        pdf.drawString(330, 521, 'Right text following the formula!')
        pdf.save()
        return path

    def test_both_raised_digits_follow_their_own_bases(self):
        path = self.make_page()
        sheet, = atlas.layout_pdf(path)
        verify.apply_reading_order(path, [sheet])
        self.assertEqual(sheet['column_order'], 'verified')
        body = [r['t'] for r in sheet['lines'] if r['k'] == 'body']
        self.assertEqual(body[:8], [t for s in ('left', 'right') for t in (
            'Instructions', *(f'{i}. The {s} instruction number {i}!' for i in range(1, 4)))])
        formula, = [r for r in sheet['lines'] if r.get('source_text')]
        self.assertEqual(formula['t'].replace(' ', ''), 'Value=a/b²(m²).')
        self.assertIn('2', formula['source_text'])
        proof = verify.verify_pages(path, [1])[1]
        self.assertTrue(proof['full_coverage'])
        self.assertEqual([tuple(b) for b in proof['bands'][:8]], [(t,) for t in body[:8]])
        self.assertEqual(proof['review_regions'], [])

    def test_mismatching_exponent_quarantines_only_the_formula(self):
        path = self.make_page()
        sheet, = atlas.layout_pdf(path)
        mark = next(r for r in sheet['lines'] if r['t'] in ('2', '22'))
        mark['t'] = '3' + mark['t'][1:]
        verify.apply_reading_order(path, [sheet])
        self.assertTrue(sheet['column_review_partition'])
        self.assertEqual(sheet['column_order'], 'partial')
        region, = sheet['column_review_regions']
        self.assertEqual(region['kind'], 'formula')
        self.assertLess(region['box'][2], sheet['w'] / 2)
        blocked, = [r for r in sheet['lines'] if r['k'] == 'column_pending']
        self.assertIn('Value', blocked['t'])
        body = [r['t'] for r in sheet['lines'] if r['k'] == 'body']
        self.assertFalse(any('Value' in r for r in body))
        for side in ('left', 'right'):
            for n in range(1, 4):
                self.assertIn(f'{n}. The {side} instruction number {n}!', body)
        self.assertIn('Words in the other column on this line!', body)


if __name__ == '__main__':
    unittest.main()
