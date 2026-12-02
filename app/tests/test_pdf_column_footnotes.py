"""A numbered footer and its raised markers must each match the printed PDF."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_bridge
import atlas
import pdf_column_verify as verify


class ColumnFootnoteTests(unittest.TestCase):
    def make_pdf(self, *, rule=True, number=1, grid=False, body_after=False, broken=False):
        from reportlab.pdfgen.canvas import Canvas

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'columns.pdf'
        pdf = Canvas(str(path), pagesize=(600, 800))
        for i in range(6):
            pdf.setFont('Helvetica', 12)
            y = 382 - i * 32
            if i != 2:
                pdf.drawString(60, y, f'The left column has evidence {i}!')
            else:
                pdf.drawString(60, y, 'Find this evidence')
                x = 60 + pdf.stringWidth('Find this evidence', 'Helvetica', 12)
                pdf.setFont('Helvetica', 7)
                pdf.drawString(x, y + 5, '[1]')
                pdf.setFont('Helvetica', 12)
                pdf.drawString(x + pdf.stringWidth('[1]', 'Helvetica', 7), y, ' in the text!')
        if rule:
            pdf.line(60, 151, 140, 151)
        pdf.setFont('Helvetica', 8)
        pdf.drawString(60, 140, f'[{number}] Author. The original source of this statement from an earlier published study. Volume 24.')
        pdf.drawString(75, 129, 'A second line of the same reference.' if not broken else '(cid:123)')
        if body_after:
            pdf.setFont('Helvetica', 12)
            pdf.drawString(60, 110, 'These final body words may not be discarded!')
        if grid:
            pdf.rect(320, 270, 230, 100)
        pdf.setFont('Helvetica', 12)
        for i in range(6):
            pdf.drawString(320, 382 - i * 32, f'The right column has a different conclusion {i}!')
        pdf.save()
        return path

    def test_upload_and_historical_proof_keep_notes_and_body_separate(self):
        path = self.make_pdf()
        proof = verify.verify_pages(path, [1])[1]
        self.assertTrue(proof['full_coverage'])
        self.assertEqual(len(proof['footnotes']), 2)
        self.assertIn('[1]', proof['archive_lines'])
        sheet = atlas.layout_pdf(path)[0]
        verify.apply_reading_order(path, [sheet])
        self.assertEqual(sheet['column_order'], 'verified')
        text = atlas.pages_to_text([sheet]).replace(' ', '')
        self.assertIn('Findthisevidence[1]inthetext!', text)
        self.assertLess(text.index('evidence5!'), text.index('conclusion0!'))
        self.assertNotIn('published', text)
        notes = [line for line in sheet['lines'] if line['k'] == 'refe']
        self.assertEqual([r['t'] for r in notes], [r['t'] for r in proof['footnotes']])

    def test_ambiguous_footers_and_inset_graphics_do_not_clear_review(self):
        for case in ({'rule': False}, {'number': 2}, {'body_after': True}, {'grid': True}, {'broken': True}):
            with self.subTest(case=case):
                path = self.make_pdf(**case)
                proof = verify.verify_pages(path, [1]).get(1, {})
                self.assertFalse(proof.get('full_coverage'))
                sheet = atlas.layout_pdf(path)[0]
                verify.apply_reading_order(path, [sheet])
                self.assertNotEqual(sheet.get('column_order'), 'verified')
                self.assertFalse(any(r['k'] == 'refe' for r in sheet['lines']))
