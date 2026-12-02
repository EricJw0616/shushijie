from contextlib import ExitStack
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import page_review
import source_review
import store
from understanding import supported_source


class PageSourceEditsTests(unittest.TestCase):
    def setUp(self):
        self.native_context = page_review._context
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.code = 'T08'
        self.record = {'book': '样书', 'original_job': 'original-import', 'source_pages': 6,
                       'source_page_issues': {'review': [2], 'no_text': [3]}}
        self.book = {'book': '样书', 'source_version': 'archived-source'}
        self.pdf = self.root / 'original.pdf'
        self.pdf.write_bytes(b'original fixture')
        self.folder = self.root / self.code
        self.folder.mkdir()
        self.rows = [
            {'id': 'p1', 'source_page': 1, '篇': '第一章', '篇序': 1, '文本': '上一页。'},
            {'id': 'p2', 'source_page': 2, '篇': '第一章', '篇序': 1, '文本': '原文第一句。这里有待核字〔待核字〕。保留最后一句。',
             'source_layout_suspect': True, 'source_layout_issue': 'formula_or_encoding'},
            {'id': 'p4', 'source_page': 4, '篇': '第一章', '篇序': 1, '文本': '下一页。'},
        ]
        self.segment_file = self.folder / 'segments.jsonl'
        self.write_rows()
        for replacement in (
            patch.object(store, 'DATA', str(self.root)),
            patch.object(store, 'LIBFILE', str(self.root / 'library.json')),
            patch.object(store.E, 'OUT', str(self.root)),
            patch.object(store, 'get_record', return_value=self.record),
            patch.object(store, 'load_library', return_value={'books': {self.code: self.record}}),
            patch.object(store.E, 'book_json', return_value=self.book),
            patch.object(store, 'original_pdf', return_value=str(self.pdf)),
            patch.object(store, 'library_rows', return_value=[{'code': self.code, 'book': '样书'}]),
            patch.object(page_review, 'project_source', side_effect=lambda code, record, book, rows: (rows, {}), create=True),
            patch.object(page_review, '_context', side_effect=self.context),
        ):
            stack.enter_context(replacement)

    def write_rows(self):
        self.segment_file.write_text(
            '\n'.join(json.dumps(row, ensure_ascii=False) for row in self.rows), encoding='utf-8')

    def context(self, code, page, saved=None):
        if saved is None:
            saved = store.read_json(page_review._path(code), {})
        source = page_review._source(self.record, self.book)
        previous = saved.get(str(page), {})
        item = {'page': page, 'groups': page_review._groups(self.record, page),
                'pdf_url': f'/source#page={page}', 'revision': page_review._hash([source, page, previous]),
                'status': page_review._review_status(previous), 'can_insert_text': page == 3,
                'source_patch': {'anchor': 'p2', 'before': '〔待核字〕'} if page == 2 else None}
        return item, source, previous

    def change(self, page, action='accepted', **fields):
        revision = self.context(self.code, page)[0]['revision']
        return page_review.save({'code': self.code, 'page': page, 'action': action,
                                 'revision': revision, **fields})

    def test_focused_correction_reaches_reading_search_and_generation_source(self):
        artifact = self.folder / 'understanding.json'
        artifact.write_text('{"ts": "first-generation"}', encoding='utf-8')
        markers = {'affected': {'file': 'understanding.json', 'generation': 'first-generation'}}
        patch_fields = {'role': 'body', 'confirmed': True, 'patch': {'anchor': 'p2', 'before': '〔待核字〕'}}
        with patch.object(page_review, 'derivative_markers', return_value=markers):
            self.change(2, text='嵇', **patch_fields)
        after = store.source_rows(self.code)
        self.assertEqual(after[1]['文本'], '原文第一句。这里有待核字嵇。保留最后一句。')
        self.assertEqual(after[1]['source_page'], 2)
        self.assertTrue(supported_source(after[1]))
        self.assertEqual(store.get_segment_at(self.code, 'p2')['items'][1]['文本'], after[1]['文本'])
        self.assertEqual([hit['anchor'] for hit in store.search('嵇', 'segments')['segments']], ['p2'])
        self.assertIn('〔待核字〕', store._seg_rows(self.code)[0][1]['文本'])
        changed = {'id': 'affected'}
        untouched = {'id': 'other'}
        source_review.mark_derivatives_stale(self.code, after, [changed, untouched])
        self.assertTrue(changed['stale'])
        self.assertNotIn('stale', untouched)
        self.change(2, 'pending')
        self.assertEqual(store.source_rows(self.code), after)
        self.pdf.write_bytes(b'replacement file')
        self.assertEqual(store.source_rows(self.code)[1], self.rows[1])

    def test_correction_rejects_wrong_excerpt_and_stops_replaying_after_source_changes(self):
        fields = {'role': 'body', 'confirmed': True, 'text': '嵇'}
        with self.assertRaisesRegex(ValueError, '系统定位的文字'):
            self.change(2, **fields, patch={'anchor': 'p2', 'before': self.rows[1]['文本']})
        with self.assertRaisesRegex(ValueError, '一个原字'):
            self.change(2, **{**fields, 'text': '前缀嵇后缀'}, patch={'anchor': 'p2', 'before': '〔待核字〕'})
        self.assertEqual(store.source_rows(self.code), self.rows)
        with patch.object(page_review, 'derivative_markers', return_value={}):
            self.change(2, **fields, patch={'anchor': 'p2', 'before': '〔待核字〕'})
        self.rows[1]['文本'] = '更新过的正文。'
        self.write_rows()
        self.assertEqual(store.source_rows(self.code), self.rows)

    def test_checked_missing_page_is_inserted_in_order_only_once(self):
        title = '通识理论篇'
        self.change(3, role='title', text=title, confirmed=True)
        after = store.source_rows(self.code)
        self.assertEqual([row['source_page'] for row in after], [1, 2, 3, 4])
        self.assertEqual(after[2]['文本'], title)
        self.assertEqual(after[2]['篇'], '第一章')
        self.rows[2]['文本'] = title + '下一页。'
        self.write_rows()
        self.assertEqual(store.source_rows(self.code), self.rows)

    def test_single_title_requires_actual_pdf_match_before_insertion(self):
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen import canvas

        title = '通识理论篇'
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        original = canvas.Canvas(str(self.pdf), pagesize=(600, 800))
        for number in range(1, 5):
            original.setFont('STSong-Light', 20)
            original.drawCentredString(300, 450, title if number == 3 else '普通正文。')
            original.showPage()
        original.save()
        with patch.object(page_review, '_context', self.native_context), patch.object(
                page_review, '_layout', return_value={'lines': [{'t': title, 'k': 'body'}]}):
            item = page_review.get(self.code, 3)
            self.assertEqual(item['allowed_text_roles'], ['title'])
            body = {'code': self.code, 'page': 3, 'action': 'accepted', 'confirmed': True,
                    'role': 'title', 'revision': item['revision']}
            with self.assertRaisesRegex(ValueError, '不一致'):
                page_review.save({**body, 'text': '另一个标题'})
            saved = page_review.save({**body, 'text': title})
            self.assertTrue(saved['applied_to_source'])
            self.assertEqual(store.source_rows(self.code)[2]['文本'], title)
