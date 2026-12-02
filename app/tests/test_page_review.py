from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import page_review
import page_review_evidence
import source_review
import store


class PageReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.record = {'book': '样书', 'source_pages': 30, 'original_job': 'pdf-original',
                       'source_page_issues': {'no_text': [2, 9], 'layout_review': [18], 'blank': [20]}}
        self.book = {'source_version': 'source-a'}
        self.layout = root / '样书.layout.jsonl'
        self.rows = []
        for p in (patch.object(store, 'DATA', str(root)), patch.object(store.E, 'RAW', str(root)),
                  patch.object(store, 'get_record', return_value=self.record),
                  patch.object(store.E, 'book_json', return_value=self.book),
                  patch.object(store, 'base_source_rows', side_effect=lambda code: self.rows),
                  patch.object(store, 'original_pdf', return_value=str(root / 'original.pdf'))):
            p.start()
            self.addCleanup(p.stop)
        self.set_layout(
            {'page': 9, 'lines': [{'t': '通识理论篇', 'k': 'body'}]},
            {'page': 18, 'lines': [{'t': '错(cid:123)位', 'k': 'body'}]},
        )

    def set_layout(self, *rows):
        self.layout.write_text('\n'.join(json.dumps(row, ensure_ascii=False) for row in rows), encoding='utf-8')

    def change(self, page, action, **fields):
        item = page_review.get('B70', page)
        return page_review.save({'code': 'B70', 'page': page, 'revision': item['revision'],
                                 'action': action, **fields})

    def alerts(self):
        reviews = page_review.for_book('B70', self.record, self.book)
        return source_review.book_alerts(self.record, self.book, {}, {'items': [], 'pending': 0}, reviews)

    def test_legacy_title_record_without_effective_source_edit_remains_pending(self):
        item = page_review.get('B70', '9')
        self.assertEqual(item['suggested_role'], 'title')
        self.assertEqual(item['text'], '通识理论篇')
        self.assertEqual([(option['role'], option['text']) for option in item['candidates']], [('title', '通识理论篇')])
        self.assertEqual(item['status'], 'pending')
        store.write_json(page_review._path('B70'), {'9': {
            'source': page_review._source(self.record, self.book), 'groups': ['no_text'],
            'status': 'accepted', 'role': 'title', 'text': '没有写入正文的旧核对文字'}})
        self.assertEqual(page_review.get('B70', 9)['status'], 'pending')
        self.assertEqual(item['pdf_url'], '/api/book/source?code=B70#page=9')
        self.assertEqual(self.alerts()['page_pending'], 3)
        self.assertEqual(self.record['source_page_issues']['no_text'], [2, 9])

    def test_ignore_and_restore_update_count_and_reject_outdated_form(self):
        old = page_review.get('B70', 2)
        self.change(2, 'ignored')
        self.assertEqual(self.alerts()['page_pending'], 2)
        with self.assertRaises(source_review.SourceChanged):
            page_review.save({'code': 'B70', 'page': 2, 'revision': old['revision'], 'action': 'pending'})
        self.assertEqual(self.change(2, 'pending')['status'], 'pending')
        self.assertEqual(self.alerts()['page_pending'], 3)

    def test_changed_source_restores_pending_without_using_bad_text(self):
        self.change(9, 'ignored')
        self.book['source_version'] = 'source-b'
        self.assertEqual(self.alerts()['page_pending'], 3)
        self.assertEqual(page_review.get('B70', 18)['text'], '')
        with self.assertRaisesRegex(ValueError, '乱码'):
            self.change(18, 'accepted', role='body', text='坏(cid:123)字')
        with self.assertRaises(source_review.SourceChanged):
            page_review.get('B70', 20)

    def test_ignored_table_can_be_previewed_without_saving_or_changing_status(self):
        saved = self.change(18, 'ignored')
        table = {'title': '训练安排', 'rows': [['强度', '训练'], ['高', '长时']],
                 'merges': [], 'column_widths': [40, 60]}
        request = {'code': 'B70', 'page': 18, 'revision': saved['revision'], 'rotation': 90}
        with patch.object(page_review.page_tables, 'read', return_value=table) as extract:
            self.assertEqual(page_review.table_preview(request)['table'], table)
            extract.assert_called_once_with(store.original_pdf('B70'), 18, 90)
            with self.assertRaises(source_review.SourceChanged):
                page_review.table_preview({**request, 'revision': 'obsolete'})
        self.assertEqual(page_review.get('B70', 18), saved)
        self.assertNotIn('table', saved)

    def test_table_is_saved_separately_with_original_page_and_merged_cells(self):
        table = {'title': '训练安排', 'rows': [['强度', '训练'], ['高', '长时'], ['', '短时']],
                 'merges': [{'row': 1, 'col': 0, 'row_span': 2, 'col_span': 1}]}
        with self.assertRaisesRegex(ValueError, '对照原页'):
            self.change(18, 'accepted', role='table', table=table, rotation=90)
        saved = self.change(18, 'accepted', role='table', confirmed=True, table=table, rotation=90)
        self.assertEqual(saved['table'], table)
        self.assertEqual(saved['rotation'], 90)
        self.assertEqual(saved['text'], '')
        self.assertEqual(self.alerts()['page_pending'], 2)
        reopened = self.change(18, 'pending')
        self.assertEqual(reopened['table'], table)
        self.assertEqual(self.alerts()['page_pending'], 3)

    def test_mixed_partial_retains_verified_body_and_blocks_unanchored_supplement(self):
        self.set_layout({'page': 18, 'column_order': 'partial', 'lines': [
            {'k': 'body', 'column_verified': True, 't': '已经核对的正文。'},
            {'k': 'caption', 't': '图2.2 结构图'},
            {'k': 'column_pending', 't': '未核栏与图字'},
        ]})
        item = page_review.get('B70', 18)
        self.assertTrue(item['partial'])
        self.assertEqual(item['retained_text'], '已经核对的正文。')
        self.assertEqual(item['text'], '')
        self.assertEqual(item['candidates'], [])
        self.assertIn('没有可靠候选', item['suggestion_note'])
        ignored = self.change(18, 'ignored')
        self.assertEqual(ignored['retained_text'], item['retained_text'])
        self.change(18, 'pending')
        Path(store.original_pdf('B70')).write_bytes(b'test source bytes')
        with self.assertRaisesRegex(ValueError, '系统定位'):
            self.change(18, 'accepted', role='body', text='手工补录原文。', confirmed=True)

    def test_partial_page_offers_confirmed_layout_table_without_copying_unresolved_cells(self):
        self.set_layout({'page': 18, 'column_order': 'partial', 'lines': [
            {'k': 'body', 't': '表前正文。'}, {'k': 'column_pending', 't': '不可直接复制的表格文字'},
        ], 'tables': [{'bounds': [40, 50, 230, 300], 'rows': [['标题', '数字']]}]})
        with patch.object(page_review.page_tables, 'suggested_rotation', return_value=90):
            item = page_review.get('B70', 18)
        self.assertEqual(item['retained_text'], '表前正文。')
        self.assertEqual(item['suggested_role'], 'table')
        self.assertEqual(item['text'], '')
        self.assertEqual([(option['role'], option['text'], option['rotation']) for option in item['candidates']],
                         [('table', '', 90)])

    def test_replaced_layout_or_original_rejects_inflight_review(self):
        original = Path(store.original_pdf('B70'))
        original.write_bytes(b'original PDF')
        for change in ('layout', 'original'):
            with self.subTest(change=change):
                item = page_review.get('B70', 18)
                if change == 'layout':
                    self.set_layout({'page': 18, 'column_order': 'unresolved', 'lines': [
                        {'k': 'body', 't': '旧提取中的未验证文字。'},
                    ]})
                else:
                    original.write_bytes(b'replacement PDF')
                with self.assertRaises(source_review.SourceChanged):
                    page_review.save({'code': 'B70', 'page': 18, 'revision': item['revision'], 'action': 'ignored'})
                current = page_review.get('B70', 18)
                self.assertEqual(current['candidates'], [])
                self.assertEqual(current['text'], '')

    def test_ordinary_body_page_auto_resolves_and_missing_excerpt_gets_a_stable_source_row(self):
        lines = ('正文保留同一个物理页及其前后顺序。', '这页的第二句也可以重新用于检索。')
        proof = {'w': 400, 'h': 600, 'footnotes': ('① 版次核对资料。',), 'lines': tuple(
            {'t': text, 'x0': 60, 'top': 170 + i * 20, 'x1': 320, 'bottom': 186 + i * 20}
            for i, text in enumerate(lines))}
        self.rows = [{'id': f'original-{n}', 'source_page': n, '篇': '正文', '文本': text}
                     for n, text in ((8, '上一页。'), (9, ''.join(lines)), (10, '下一页。'),
                                     (17, '待恢复页之前。'), (19, '待恢复页之后。'))]
        Path(store.original_pdf('B70')).write_bytes(b'fixture PDF')
        with patch.object(page_review_evidence, '_prose_proofs', return_value={9: proof, 18: proof}):
            rows = store.source_rows_before_page_review('B70', self.record, self.book)
            self.assertEqual([row['source_page'] for row in rows], [8, 9, 10, 17, 18, 19])
            self.assertEqual(rows[1], self.rows[1])
            self.assertEqual(rows[4]['文本'], ''.join(lines))
            self.assertEqual(rows[4]['source_page_footnotes'], ['① 版次核对资料。'])
            summary, _, _ = page_review.book_status('B70', self.record, self.book)
            self.assertEqual(page_review.count_pages(self.record, summary),
                             {'total': 3, 'pending': 1, 'automatically_resolved': 2})
            self.assertEqual(page_review.get('B70', 18)['status'], 'resolved')
            self.assertEqual(page_review.get('B70', 18)['current_text'], ''.join(lines))

    def test_single_unreadable_character_is_focused_and_neighboring_prose_is_readable(self):
        self.rows = [{'id': f'original-{n}', 'source_page': n, '篇': '正文', '文本': text}
                     for n, text in ((17, '上一页。'), (19, '下一页。'))]
        Path(store.original_pdf('B70')).write_bytes(b'fixture PDF')
        lines = ('已经核对第一段完整原文。', '请核对名字中的甲\ue001乙。', '其余文字可正常使用。')
        proof = {'w': 400, 'h': 600, 'footnotes': (), 'lines': tuple(
            {'t': text, 'x0': 60, 'top': 100 + i * 30, 'x1': 240, 'bottom': 120 + i * 30}
            for i, text in enumerate(lines))}
        with patch.object(page_review_evidence, '_prose_proofs', return_value={18: proof}):
            item = page_review.get('B70', 18)
            self.assertTrue(item['can_confirm_body'])
            self.assertEqual(item['status'], 'pending')
            self.assertEqual(item['text'], '〔待核字〕')
            self.assertEqual(item['source_patch']['before'], '〔待核字〕')
            self.assertIn('第一段', item['current_text'])
            self.assertIn('其余文字', item['current_text'])
            self.assertNotIn('待核字', item['current_text'])
            self.assertEqual(item['suspected_spans'], [{'kind': 'unreadable', 'current_text': '',
                                                        'original_text': '请核对名字中的甲〔待核字〕乙。',
                                                        'bounds': [.15, .21667, .6, .25]}])

    def test_new_upload_derivatives_read_recovered_text_before_library_registration(self):
        original = Path(store.original_pdf('B70')).with_name('new-upload.pdf')
        original.write_bytes(b'new PDF')
        self.rows = [{'id': 'stable', 'source_page': 9, '篇': '正文',
                      '文本': '原来的正文在中间遗漏并且还有足够的后文。'}]
        full_text = '原来的正文在中间遗漏一段文字并且还有足够的后文。'
        proof = {'w': 400, 'h': 600, 'footnotes': (), 'lines': ({'t': full_text},)}
        job = {'kind': 'upload', 'source_format': 'pdf', 'source_path': str(original), 'book_code': 'B70',
               'source_page_issues': {'no_text': [9]}}
        with patch.object(store, 'load_library', return_value={'books': {}}), \
                patch.object(page_review_evidence, '_prose_proofs', return_value={9: proof}) as verify:
            self.assertEqual(store.source_rows('B70'), self.rows)
            result = store.source_rows('B70', upload_job=job)
            self.assertEqual(result[0]['id'], 'stable')
            self.assertEqual(result[0]['文本'], full_text)
            self.assertEqual(verify.call_args.args[0][0], str(original))
            self.assertEqual(store.source_rows('B70', upload_job=dict(job, book_code='B71')), self.rows)
