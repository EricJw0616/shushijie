"""An illustration credit inserted into a sentence must remain traced to its page."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_bridge
import atlas
import pdf_column_verify
import pdf_side_captions
import wash


class SideCaptionTests(unittest.TestCase):
    def book(self, picture=True, terminal=False):
        from PIL import Image
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen.canvas import Canvas

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'source.pdf'
        pdf = Canvas(str(path), pagesize=(500, 690))
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        pdf.setFont('STSong-Light', 12)
        if picture:
            pdf.drawImage(ImageReader(Image.new('RGB', (80, 80), 'green')), 270, 380, 145, 146)
        for i, text in enumerate(['首次考察开始以前', '这段文字绕过右图', '当天的访问结束以后', '代表团回到了驻地']):
            pdf.drawString(65, 430 - i * 20, text)
        pdf.setFont('STSong-Light', 9)
        pdf.drawString(280, 370, '采访现场（资料馆供图）')
        pdf.setFont('STSong-Light', 12)
        if terminal:
            pdf.showPage()
            pdf.setFont('STSong-Light', 12)
            pdf.drawString(65, 600, '下一页记载了后续行程。')
        else:
            pdf.drawString(65, 350, '原著随后记录了另一天的行程。')
        pdf.save()
        sheets = atlas.layout_pdf(path)
        layout = path.with_suffix('.jsonl')
        layout.write_text('\n'.join(json.dumps(sheet, ensure_ascii=False) for sheet in sheets), encoding='utf-8')
        return path, layout, sheets[0]

    def test_upload_and_stored_unpaged_sentence(self):
        path, layout, sheet = self.book()
        proof = pdf_column_verify.verify_pages(path, [1], prefer_paragraphs=True)[1]
        self.assertTrue(proof['full_coverage'])
        self.assertEqual([r['t'] for r in proof['captions']], ['采访现场（资料馆供图）'])
        pdf_column_verify.apply_reading_order(path, [sheet])
        self.assertEqual(sheet['column_order'], 'verified')
        self.assertEqual(len([r for r in sheet['lines'] if r['k'] == 'caption']), 1)
        self.assertNotIn('供图', atlas.pages_to_text([sheet]))

        caption = '采访现场（资料馆供图）'
        row = {'id': 'old', '文本': '123当天的访问结束以后' + caption + '代表团回到了驻地。'}
        fixed = pdf_side_captions.repair_side_caption_rows(path, layout, [row])[0]
        self.assertEqual(fixed['文本'], '123当天的访问结束以后代表团回到了驻地。')
        self.assertEqual(fixed['字数'], len(wash.HAN.findall(fixed['文本'])))
        self.assertEqual(fixed['id'], row['id'])
        self.assertEqual(fixed['source_caption_corrections'][0]['page'], 1)
        self.assertEqual(fixed['source_caption_corrections'][0]['text'], caption)
        self.assertNotIn('source_page', fixed)

        protected = [dict(row, source_review='confirmed'), dict(row, source_page=2),
                     dict(row, 文本='这里讨论“采访现场（资料馆供图）”的含义。')]
        self.assertEqual(pdf_side_captions.repair_side_caption_rows(path, layout, protected), protected)
        self.assertEqual(pdf_side_captions.repair_side_caption_rows(path, layout, [fixed]), [fixed])

    def test_page_end_uses_next_original_page_to_restore_old_unpaged_text(self):
        path, layout, _ = self.book(terminal=True)
        row = {'文本': '代表团回到了驻地采访现场（资料馆供图）下一页记载了后续行程。'}
        repaired = pdf_side_captions.repair_side_caption_rows(path, layout, [row])[0]
        self.assertEqual(repaired['文本'], '代表团回到了驻地下一页记载了后续行程。')
        self.assertEqual(repaired['source_caption_corrections'][0]['page'], 1)
        wrong = dict(row, 文本=row['文本'].replace('下一页记载了', '编者又补充了'))
        self.assertEqual(pdf_side_captions.repair_side_caption_rows(path, layout, [wrong]), [wrong])

    def test_caption_like_note_without_image_and_unreadable_source(self):
        path, layout, sheet = self.book(picture=False)
        proof = pdf_column_verify.verify_pages(path, [1], prefer_paragraphs=True).get(1, {})
        self.assertFalse(proof.get('side_caption_groups'))
        rows = [{'id': 'x', '文本': '当天的访问结束以后采访现场（资料馆供图）代表团回到了驻地'}]
        self.assertEqual(pdf_side_captions.repair_side_caption_rows(path, layout, rows), rows)
        path.write_bytes(b'Not a PDF')
        self.assertEqual(pdf_side_captions.repair_side_caption_rows(path, layout, rows), rows)
        layout.unlink()
        self.assertEqual(pdf_side_captions.repair_side_caption_rows(path, layout, rows), rows)
