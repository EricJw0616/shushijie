import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'app'))
sys.path.insert(0, str(ROOT / 'platform' / 'engine'))

import atlas
import chapterless_source
import store
import understanding


PROSE = '我把读到的文字和手中的原书逐句比较，这样能准确找到完整的书中段落。'
SECOND = '后续工作使用已经定位的句子，保留原来的用词和标点。'
RUNNING_HEAD = '本册的章名'
BOOK = {'book': '无编号的随笔', '篇数': 0, '结构模式': 'flat',
        '结构审计': {'结构待复核': True, '受影响篇序': [0]}}


def archived_row(anchor, text, page, **flags):
    return {'id': anchor, '文本': text, '篇': '前置', '篇序': 0, 'source_page': page,
            'source_structure_suspect': True, **flags}


class ChapterlessSourceTests(unittest.TestCase):
    def test_only_exact_original_body_paragraphs_clear_chapter_gate(self):
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen import canvas

        with tempfile.TemporaryDirectory() as temp:
            folder = pathlib.Path(temp)
            pdf, layout_path = folder / 'original.pdf', folder / 'book.layout.jsonl'
            pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
            drawing = canvas.Canvas(str(pdf), pagesize=(600, 800))
            for page in range(3):
                drawing.setFont('STSong-Light', 12)
                drawing.drawString(60, 760, RUNNING_HEAD)
                drawing.drawString(60, 660, PROSE)
                drawing.drawString(60, 637, SECOND)
                drawing.showPage()
            drawing.save()
            layout = atlas.layout_pdf(str(pdf))
            layout[2]['ocr'] = {'status': 'review'}
            layout_path.write_text('\n'.join(json.dumps(sheet, ensure_ascii=False) for sheet in layout))
            both = PROSE + SECOND
            rows = [
                archived_row('a', both, 1),
                archived_row('b', RUNNING_HEAD + both, 1),
                archived_row('c', both.replace('用词', '词语'), 1),
                archived_row('d', both, 2),
                archived_row('e', both, 3),
                archived_row('f', both, 1, source_layout_suspect=True),
                archived_row('g', both, 1, source_issue='bad_encoding'),
            ]
            roles = {'roles': [{'status': 'found', 'role': 'body', 'spans': [{'from': 1, 'to': 3}]},
                               {'status': 'found', 'role': 'copyright', 'spans': [{'from': 2, 'to': 2}]}]}
            with patch('pages.classify_pages', return_value=roles):
                verified = chapterless_source.project(rows, BOOK, str(pdf), str(layout_path))
            body = verified[0]
            self.assertTrue(understanding.supported_source(body))
            self.assertEqual((body['id'], body['source_page'], body['文本']), ('a', 1, both))
            self.assertEqual((body['篇'], body['篇序'], body['source_kind']), ('正文', 0, 'body'))
            self.assertTrue(body['source_chapter_unresolved'])
            self.assertEqual(body['source_method'], 'pdf_native_page')
            self.assertEqual(verified[1:], rows[1:])
            self.assertTrue(rows[0]['source_structure_suspect'])

    def test_ocr_body_requires_matching_original_and_contiguous_confident_lane(self):
        from PIL import Image
        from reportlab.pdfgen import canvas
        from pdf_ocr import source_fingerprint

        with tempfile.TemporaryDirectory() as temp:
            folder = pathlib.Path(temp)
            pdf, layout_path = folder / 'scan.pdf', folder / 'scan.layout.jsonl'
            image = folder / 'scan.png'
            Image.new('RGB', (200, 300), (235, 235, 235)).save(image)
            drawing = canvas.Canvas(str(pdf), pagesize=(600, 800))
            for _ in range(5):
                drawing.drawImage(str(image), 0, 0, width=600, height=800)
                drawing.showPage()
            drawing.save()
            digest = source_fingerprint(pdf)
            rows, layout = [], []
            for page in range(1, 6):
                lines = [
                    {'t': RUNNING_HEAD, 'k': 'body', 'col': 0, 'x0': 80, 'x1': 140, 'top': 40,
                     'bottom': 50, 'ocr_score': .98},
                    {'t': PROSE, 'k': 'body', 'col': 0, 'x0': 65, 'x1': 500, 'top': 100,
                     'bottom': 116, 'ocr_score': .98},
                    {'t': SECOND, 'k': 'body', 'col': 0, 'x0': 65, 'x1': 440, 'top': 122,
                     'bottom': 138, 'ocr_score': .98},
                ]
                status = 'review' if page == 5 else 'body'
                if page == 2:
                    lines[-1]['ocr_score'] = .86
                if page == 4:
                    lines[-1].update(top=100, bottom=116)
                layout.append({'page': page, 'w': 600, 'h': 800, 'picture_dominant': True, 'lines': lines,
                               'ocr': {'status': status, 'source_fingerprint': 'different' if page == 3 else digest}})
                rows.append(archived_row(str(page), RUNNING_HEAD + PROSE + SECOND, page,
                                         source_method='ocr', source_ocr_status=status))
            layout_path.write_text('\n'.join(json.dumps(sheet, ensure_ascii=False) for sheet in layout), encoding='utf-8')
            roles = {'roles': [{'status': 'found', 'role': 'body', 'spans': [{'from': 1, 'to': 5}]}]}
            with patch('pages.classify_pages', return_value=roles):
                projected = chapterless_source.project(rows, BOOK, str(pdf), str(layout_path))
            self.assertEqual(projected[1:], rows[1:])
            self.assertTrue(understanding.supported_source(projected[0]))
            self.assertEqual(projected[0]['文本'], PROSE + SECOND)
            for key in ('id', 'source_page', 'source_method', 'source_ocr_status', '篇序'):
                self.assertEqual(projected[0][key], rows[0][key])

    def test_known_structure_failure_is_not_reclassified_as_chapterless(self):
        book = dict(BOOK, 结构审计={**BOOK['结构审计'], '目录残留段': [{'锚点': 'x'}]})
        rows = [archived_row('x', PROSE, 1)]
        with patch.object(chapterless_source, '_proven_pages') as verify:
            self.assertIs(chapterless_source.project(rows, book, '/original.pdf', '/layout.jsonl'), rows)
        verify.assert_not_called()

    def test_first_upload_can_use_original_before_registry_upsert(self):
        book_code = 'T01'
        upload = {'kind': 'upload', 'book_code': book_code, 'source_format': 'pdf',
                  'source_path': '/validated-original.pdf'}
        rows = [archived_row('x', PROSE, 1)]
        with patch.object(store.E, 'book_json', return_value=BOOK), \
                patch.object(store, 'base_source_rows', return_value=rows), \
                patch.object(store, 'load_library') as load_library, \
                patch.object(chapterless_source, 'project', return_value=[]) as proof:
            self.assertEqual(store.source_rows(book_code, upload_job=upload), [])
        load_library.assert_not_called()
        self.assertEqual(proof.call_args.args[:3], (rows, BOOK, upload['source_path']))
