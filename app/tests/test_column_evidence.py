"""Only quotations that demonstrably join parallel prose are restricted."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import column_evidence
import inventory_decisions


class ColumnEvidenceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        raw = patch.object(column_evidence.E, 'RAW', folder.name)
        raw.start()
        self.addCleanup(raw.stop)
        self.layout = Path(folder.name, '测试书.layout.jsonl')
        self.rows = []
        for i in range(10):
            for side, x in [('左', 40), ('右', 320)]:
                self.rows.append(dict(x0=x, x1=x+230, top=40+15*i, k='body', col=0,
                                      t=f'{side}侧第{i}行的正文内容位于{side}栏第{i}行'))
        self.page = dict(page=2, w=600, h=800, lines=self.rows)
        self.layout.write_text(json.dumps(self.page))
        self.segment = {'书': '测试书', 'source_page': 2, '文本': ''.join(r['t'] for r in self.rows)}
        self.mixed = self.rows[2]['t'][-5:] + self.rows[3]['t'][:7]
        self.card = {'id': 'T01-C1', '原文': self.mixed}

    def test_join_from_separate_columns_is_blocked_even_when_found_in_stored_text(self):
        self.assertIn('PDF 第 2 页', inventory_decisions.card_problem('T01', self.card, self.segment))
        self.assertFalse(inventory_decisions.card_decision('T01', self.card, self.segment, {})['can_confirm'])
        self.assertFalse(column_evidence.mixed_columns('测试书', self.segment, self.rows[0]['t']))
        same_column = self.rows[0]['t'][-5:] + self.rows[2]['t'][:7]
        self.assertFalse(column_evidence.mixed_columns('测试书', self.segment, same_column))

    def test_former_flat_import_is_retained_for_review_and_removed_from_evidence(self):
        import store

        library_file = self.layout.parent / 'library.json'
        book = {'book': '测试书', 'source_format': 'pdf', 'source_note': '版面读取采用整页文字，复杂页面请核对原文'}
        store.write_json(library_file, {'books': {'T01': book}})
        row = dict(self.segment, id='T01-01-P01', 篇='正文', source_page=None)
        with patch.object(store, 'LIBFILE', str(library_file)), \
                patch.object(store, 'chapter_rows', return_value=[row]):
            self.assertEqual(store.source_rows('T01')[0]['source_layout_issue'], 'unverified_pdf_layout')
            self.assertEqual(store._seg_texts('T01'), {})
            self.assertNotIn('source_layout_suspect', row)

    def test_right_column_joined_to_next_left_line_despite_marginal_folio(self):
        right, following_left = self.rows[3], self.rows[4]
        self.rows.insert(4, dict(x0=573, x1=587, top=60, k='body', col=0, t='02'))
        self.layout.write_text(json.dumps(self.page))
        passage = right['t'][-7:] + following_left['t'][:9]
        self.assertIn('相邻栏', column_evidence.mixed_columns('测试书', self.segment, passage))
        # The stored phrase may contain normalized punctuation farther along.
        self.assertIn('相邻栏', column_evidence.mixed_columns('测试书', self.segment, passage + '，另句。'))

    def test_structured_table_and_properly_ordered_page_are_left_alone(self):
        self.page['tables'] = [{'bounds': [0, 0, 600, 800]}]
        self.layout.write_text(json.dumps(self.page))
        self.assertFalse(column_evidence.mixed_columns('测试书', self.segment, self.mixed))
        self.page.pop('tables')
        for line in self.rows:
            line['col'] = int(line['x0'] > 300)
        self.layout.write_text(json.dumps(self.page))
        self.assertFalse(column_evidence.mixed_columns('测试书', self.segment, self.mixed))

    def test_native_passage_stays_with_its_physical_column_and_resolves(self):
        import atlas

        self.addCleanup(column_evidence._native_columns.cache_clear)
        layout = dict(self.page, lines=[dict(line, col=int(line['x0'] > 300), t=line['t'] + '。')
                                        for line in self.rows])
        fingerprint = (1, 2, 3)
        with patch.object(atlas, 'layout_pdf', return_value=[layout]), \
                patch.object(column_evidence, '_stamp', return_value=fingerprint), \
                patch.object(column_evidence.store, 'original_pdf', return_value='example.pdf'):
            native = column_evidence._native_columns('example.pdf', fingerprint, 2)
            self.assertTrue(native)
            self.assertTrue(all(('左' in row['文本']) != ('右' in row['文本']) for row in native))
            selected = native[-1]
            self.layout.unlink()
            located = column_evidence.native_context('T01', selected['id'], radius=0)
            self.assertEqual(located['source_page'], 2)
            self.assertEqual(located['items'][0]['文本'], selected['文本'])
            self.assertIsNone(column_evidence.native_context('T01', 'pdf-column-2-' + '0' * 24))

    def test_historical_native_link_uses_current_page_and_never_republishes_interleaved_prose(self):
        import store

        old = 'pdf-column-2-' + 'a' * 24
        rows = [dict(id='new', 篇='正文', 段=1, source_page=2, 文本='左栏的完整句子。')]
        prior = {'source_page': 2, 'items': [{'文本': '左栏的右栏的'}]}
        with patch.object(store, '_seg_rows', return_value=([], {}, {})), \
                patch.object(store, 'source_rows', return_value=rows), \
                patch.object(store, 'original_pdf', return_value='original.pdf'), \
                patch.object(column_evidence, 'native_context', return_value=prior):
            link = store.get_segment_at('T01', old)
            self.assertEqual(link['found_by'], 'historical_pdf_page')
            self.assertEqual(link['items'][0]['文本'], rows[0]['文本'])
            prior['items'][0]['文本'] = '完整句子。'
            self.assertEqual(store.get_segment_at('T01', old)['seg_id'], 'new')
            self.assertNotEqual(store.get_segment_at('T01', old)['found_by'], 'historical_pdf_page')

    def test_adjacent_pdf_pages_keep_their_own_links_for_unfinished_prose(self):
        import store

        rows = [dict(source_page=page, 篇='训练', source_method='pdf_native_columns', 文本=text)
                for page, text in enumerate(('恢复一般安排在训练或比赛结束后', '的整理活动。整理活动帮助运动员', '缓解疲劳。'), 1)]
        self.assertEqual(store.column_adjacent_reading_pages(rows, {'resolved': [1, 2, 3]}, 2),
                         {'previous': 1, 'next': 3})
        self.assertEqual(store.column_adjacent_reading_pages(rows, {'resolved': [1, 3]}, 2), {})
        rows[-1]['文本'] = '2.3 新小节'
        self.assertEqual(store.column_adjacent_reading_pages(rows, {'resolved': [1, 2, 3]}, 2),
                         {'previous': 1})

    def test_unreadable_native_text_is_never_skipped_then_joined(self):
        import atlas

        self.addCleanup(column_evidence._native_columns.cache_clear)
        layout = dict(self.page, lines=[dict(line, col=int(line['x0'] > 300)) for line in self.rows])
        layout['lines'][3]['t'] = '\ufffd'
        fingerprint = (1, 2, 4)
        with patch.object(atlas, 'layout_pdf', return_value=[layout]), \
                patch.object(column_evidence, '_stamp', return_value=fingerprint):
            self.assertEqual(column_evidence._native_columns('bad.pdf', fingerprint, 2), ())

    def test_reader_and_search_share_corrected_body_without_changing_old_segment(self):
        import os
        import pdf_column_verify
        import store

        root = self.layout.parent
        raw_pdf = root / 'upload.pdf'
        raw_pdf.touch()
        for line in self.rows:
            line['top'] = 40 + ((line['top'] - 40) // 15) * 22
        self.layout.write_text(json.dumps(self.page))
        chapter = {'id': 'T01-01-P01', '篇': '正文', '篇序': 1, **self.segment}
        folder = root / 'T01'
        folder.mkdir()
        (folder / 'segments.jsonl').write_text(json.dumps(chapter), encoding='utf-8')
        raw = (folder / 'segments.jsonl').read_bytes()
        self.addCleanup(store._SEG_CACHE.clear)
        bands = tuple(tuple(line['t'] for line in self.rows[side::2]) for side in (0, 1))
        proof = {2: {'full_coverage': True, 'bands': bands}}
        with patch.object(store.E, 'OUT', str(root)), \
                patch.object(store.E, 'book_json', return_value={'book': '测试书'}), \
                patch.object(store, 'original_pdf', return_value=str(raw_pdf)), \
                patch.object(pdf_column_verify, 'verify_pages', return_value=proof), \
                patch.object(store, 'library_rows', return_value=[{'code': 'T01', 'book': '测试书'}]):
            rows = store.get_segments('T01', '正文')['items']
            self.assertEqual(len(rows), 2)
            lookup = self.rows[2]['t'][-6:] + self.rows[4]['t'][:8]
            self.assertIn(lookup, rows[0]['文本'])
            hits = store.search(lookup, 'segments')['segments']
            self.assertEqual(hits[0]['anchor'], rows[0]['id'])
            self.assertEqual(store.search(self.mixed, 'segments')['segments'], [])
            pin = store.get_segment_at('T01', chapter['id'])
            self.assertEqual((pin['found_by'], pin['source_page']), ('historical_pdf_page', 2))
            self.assertEqual(store.get_segment_at('T01', hits[0]['anchor'])['items'][0]['文本'], rows[0]['文本'])
            future = self.layout.stat().st_mtime_ns + 1_000_000_000
            os.utime(raw_pdf, ns=(future, future))
            self.assertTrue(store.get_segments('T01')['items'][0]['source_layout_suspect'])
            self.assertEqual(store.search(lookup, 'segments')['segments'], [])
        self.assertEqual((folder / 'segments.jsonl').read_bytes(), raw)

    def test_auto_check_enables_only_clean_passages_and_keeps_the_unresolved_anchor(self):
        import pdf_column_verify

        pdf = self.layout.parent / 'original.pdf'
        pdf.touch()
        for line in self.rows:
            line['t'] += '。'
        self.layout.write_text(json.dumps(self.page))
        row = {'id': 'T01-01-P01', '篇': '正文', '篇序': 1, **self.segment,
               '文本': ''.join(line['t'] for line in self.rows)}
        bands = tuple(tuple(line['t'] for line in self.rows[side::2]) for side in (0, 1))
        proof = {'full_coverage': False, 'bands': bands}
        with patch.object(column_evidence.store, 'original_pdf', return_value=str(pdf)), \
                patch.object(pdf_column_verify, 'verify_pages', return_value={2: proof}) as verify:
            current = column_evidence.source_rows('T01', '测试书', [row])
            summary = column_evidence.review_summary('T01', '测试书', [row])
            verify.assert_called_once_with(str(pdf), (2,))
        self.assertEqual(summary, {'resolved': [], 'partial': [2], 'unresolved': [], 'anchors': {2: row['id']},
                                   'pending_previews': {2: row['文本'][:64] + '…'},
                                   'handled': [], 'segment_counts': {2: {'pending': 1, 'confirmed': 0, 'ignored': 0}}})
        self.assertEqual(current[-1]['id'], row['id'])
        self.assertEqual(current[-1]['source_layout_issue'], 'mixed_columns')
        self.assertTrue(all(p['source_partial_page'] for p in current[:-1]))
        self.assertTrue(all(('左' in p['文本']) != ('右' in p['文本']) for p in current[:-1]))
        self.assertTrue(all(self.rows[0]['t'] not in p['文本'] for p in current[:-1]))
        self.assertNotIn('source_layout_suspect', row)

    def test_automatic_full_check_preserves_numbers_and_rejects_unrelated_pdf(self):
        proof = {'full_coverage': True, 'bands': (('2023', '20年数据。'), ('右侧原文保持分开。',))}
        rows = column_evidence._verified_rows(2, proof, partial=False)
        self.assertEqual([row['文本'] for row in rows], ['2023\n20年数据。', '右侧原文保持分开。'])
        unrelated = {'bands': (tuple(f'这些是另一份原件的有效对照行{i}' for i in range(8)),)}
        self.assertFalse(column_evidence._proof_matches_layout(unrelated, column_evidence._page_runs(self.page)))
