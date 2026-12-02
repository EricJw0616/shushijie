"""Editor decisions apply to the current paragraph, never clear unrelated source defects."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import assets_service as assets
import column_evidence as columns
import column_review as review
import source_review
import store


class ColumnReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pdf = self.root / 'original.pdf'
        self.pdf.write_bytes(b'original')
        out = self.root / 'T01'
        out.mkdir()
        self.raw = out / 'segments.jsonl'
        self.rows = [{'id': 'T01-01-P0%d' % idx, '篇': '训练', '篇序': 1, '段': idx, '文本': text, 'source_page': 2}
                     for idx, text in enumerate(('左栏串上右侧的文字。', '下一段也串上了右侧。', '这段不涉及错序。'), start=1)]
        self.raw.write_text('\n'.join(json.dumps(row) for row in self.rows))
        self.book = {'code': 'T01', 'book': '测试教材'}
        self.native = {'id': 'pdf-native-2', 'source_method': 'pdf_native_columns', 'source_page': 2,
                       '文本': '自动整理出的一段。', '篇': '训练'}
        self.projected = [self.native] + [dict(row, source_layout_issue='mixed_columns', source_layout_suspect=True)
                                          for row in self.rows[:2]] + [self.rows[2]]
        self.summary = {'partial': [2], 'resolved': [], 'unresolved': [], 'anchors': {2: self.rows[0]['id']}}
        for mock in (patch.object(store, 'DATA', tmp.name), patch.object(store.E, 'OUT', tmp.name),
                     patch.object(store.E, 'RAW', tmp.name), patch.object(store, 'LIBFILE', str(self.root / 'lib.json')),
                     patch.object(store.E, 'book_json', return_value=self.book),
                     patch.object(store, 'get_record', return_value=self.book),
                     patch.object(store, 'library_rows', return_value=[self.book]),
                     patch.object(assets, 'REVIEW_FILE', str(self.root / 'asset_reviews.json')),
                     patch.object(store, 'editor_flags', return_value={}),
                     patch.object(store, 'marketing_flags', return_value={}),
                     patch.object(store, 'original_pdf', return_value=str(self.pdf)),
                     patch.object(source_review, '_pdf', return_value={'pages': 5}),
                     patch.object(columns, '_project', return_value=(self.projected, self.summary))):
            mock.start()
            self.addCleanup(mock.stop)
        self.addCleanup(store._SEG_CACHE.clear)

    def act(self, segment, action, **extra):
        return review.save({'code': 'T01', 'page': 2, 'anchor': segment['anchor'], 'revision': segment['revision'],
                            'action': action, **extra})

    def summary_now(self):
        return columns.review_summary('T01', self.book['book'])

    def test_only_marked_preview_links_are_bound_to_the_original_at_lookup(self):
        self.assertNotIn('version=', review.get('T01', 2)['preview_url'])
        stamp = columns._pdf_stamp(self.pdf)
        def located(path, layout, stamps, page, segments):
            for seg in segments:
                seg['locations'] = [{'start': 0, 'end': 1}]
            # The image request must receive the version used to locate these marks.
            self.pdf.write_bytes(b'new PDF')
        with patch.object(review.column_locations, 'attach', side_effect=located):
            item = review.get('T01', 2)
        self.assertIn('version=' + source_review._hash(stamp), item['preview_url'])

    def test_ignore_restore_revision_and_source_availability(self):
        first, second = review.get('T01', 2)['segments']
        self.assertEqual(self.summary_now()['pending_previews'], {2: first['original_text']})
        item = self.act(first, 'ignored')
        self.assertEqual(item['segments'][0]['status'], 'ignored')
        self.assertEqual(self.summary_now()['anchors'][2], second['anchor'])
        self.assertEqual(self.summary_now()['pending_previews'], {2: second['original_text']})
        self.assertEqual(self.summary_now()['segment_counts'][2], {'pending': 1, 'ignored': 1, 'confirmed': 0})
        self.assertNotIn(first['anchor'], store._seg_texts('T01'))
        with self.assertRaises(source_review.SourceChanged):
            self.act(first, 'confirmed', text='修订过的原文。', confirmed=True)
        item = self.act(second, 'ignored')
        self.assertEqual(self.summary_now()['handled'], [2])
        self.assertEqual(self.summary_now()['pending_previews'], {})
        self.assertEqual(self.summary_now()['partial'], [])
        self.act(item['segments'][0], 'pending')
        self.assertEqual(self.summary_now()['pending_previews'], {2: first['original_text']})
        self.assertEqual(self.summary_now()['partial'], [2])
        self.pdf.write_bytes(b'changed-source')
        self.assertEqual(self.summary_now()['segment_counts'][2]['pending'], 2)
        with self.assertRaises(source_review.SourceChanged):
            self.act(item['segments'][1], 'pending')

    def test_preview_shortens_only_the_displayed_text(self):
        text = '此处是左栏正文。\n  ' * 14
        self.projected[1]['文本'] = text
        compact = ' '.join(text.split())
        self.assertEqual(self.summary_now()['pending_previews'][2], compact[:64] + '…')
        self.assertEqual(review.get('T01', 2)['segments'][0]['original_text'], text)

    def test_correct_changes_reader_and_only_linked_material(self):
        original_bytes = self.raw.read_bytes()
        item = review.get('T01', 2)
        first, second = item['segments']
        self.assertIn(self.native['id'], [row['anchor'] for row in item['verified_segments']])
        self.assertEqual(first['text'], self.rows[0]['文本'])
        for invalid in ({'text': '按左栏阅读的完整句子。'}, {'confirmed': True, 'text': first['text']},
                        {'confirmed': True, 'text': '(cid:111)乱码'}):
            with self.assertRaises(ValueError):
                self.act(first, 'confirmed', **invalid)
        before = assets._source_version_rows(store.source_rows('T01'))
        corrected = '教练应先说明训练目标，再安排分组。'
        with patch.object(assets, 'all_assets', return_value=[]):
            item = self.act(first, 'confirmed', text=corrected, confirmed=True)
        after = store.source_rows('T01')
        lookup = {row['id']: row for row in after}
        self.assertEqual(item['segments'][0]['original_text'], self.rows[0]['文本'])
        self.assertEqual(lookup[first['anchor']]['文本'], corrected)
        self.assertNotIn('source_layout_suspect', lookup[first['anchor']])
        self.assertEqual(store._seg_texts('T01')[first['anchor']], corrected)
        self.assertEqual(self.raw.read_bytes(), original_bytes)
        self.assertEqual(assets._source_version_rows(after), before)
        base = assets.digest(before)
        self.assertEqual(assets._column_version(base, [{'anchor': second['anchor']}], lookup), base)
        self.assertNotEqual(assets._column_version(base, [{'anchor': first['anchor']}], lookup), base)
        self.assertEqual(self.summary_now()['segment_counts'][2]['pending'], 1)
        self.assertTrue(lookup[second['anchor']]['source_layout_suspect'])

    def test_rejects_a_line_fragment_as_a_replacement_paragraph(self):
        self.projected[1]['文本'] = '表1-2-2 一般体能训练与专项体能训练的区别关节灵活性、身体稳定性、动作控制和高质量的'
        first = review.get('T01', 2)['segments'][0]
        with self.assertRaisesRegex(ValueError, '没有完整的句末'):
            self.act(first, 'confirmed', text='关节灵活性、身体稳定性、动作控制和高质量的', confirmed=True)
        self.assertFalse(Path(review._path('T01')).exists())

    def test_generated_materials_and_other_approvals_follow_only_their_sources(self):
        originals = [self.rows[0], self.rows[2]]
        und = {'ts': 'first', 'quotes': [{'seg': r['id'], 'quote': r['文本']} for r in originals]}
        store.write_json(self.root / 'T01/understanding.json', und)
        def quotes():
            return {a['evidence'][0]['anchor']: a for a in assets.all_assets('T01') if a['kind'] == 'quote'}
        previous = quotes()
        good = previous[self.rows[2]['id']]
        store.write_json(assets.REVIEW_FILE, {good['id']: {'status': 'approved', 'revision': 'human-revision',
                         'source_revision': good['source_revision'], 'updated_at': store.now()}})
        first = review.get('T01', 2)['segments'][0]
        corrected = '教练应清楚说明训练目标。'
        item = self.act(first, 'confirmed', text=corrected, confirmed=True)
        after = quotes()
        self.assertTrue(after[first['anchor']]['stale'])
        self.assertFalse(after[first['anchor']]['evidence_valid'])
        self.assertEqual(after[good['evidence'][0]['anchor']]['revision'], 'human-revision')
        self.assertEqual(after[good['evidence'][0]['anchor']]['status'], 'approved')
        und['ts'] = 'rerun'
        und['quotes'][0]['quote'] = corrected
        store.write_json(self.root / 'T01/understanding.json', und)
        regenerated = quotes()[first['anchor']]
        self.assertFalse(regenerated['stale'])
        self.assertTrue(regenerated['evidence_valid'])
        self.assertEqual(store.get_segment_at('T01', first['anchor'])['column_review_status'], 'confirmed')
        item = self.act(item['segments'][0], 'pending')
        self.assertEqual(item['segments'][0]['text'], corrected)
        self.assertFalse(quotes()[first['anchor']]['evidence_valid'])

    def test_competing_updates_merge_different_pages_and_reject_stale_same_segment(self):
        third = dict(self.projected[1], id='T01-02-P01', source_page=3)
        self.projected.append(third)
        self.summary['partial'].append(3)
        self.summary['anchors'][3] = third['id']
        def ignore(seg):
            return review.save(dict(code='T01', page=seg[0], anchor=seg[1]['anchor'],
                                    revision=seg[1]['revision'], action='ignored'))
        first = (2, review.get('T01', 2)['segments'][0])
        other = (3, review.get('T01', 3)['segments'][0])
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(ignore, [first, other]))
        self.assertEqual(self.summary_now()['segment_counts'][2]['ignored'], 1)
        self.assertIn(3, self.summary_now()['handled'])
        second = (2, review.get('T01', 2)['segments'][1])
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(ignore, second) for _ in range(2)]
        self.assertEqual(sum(isinstance(task.exception(), source_review.SourceChanged) for task in attempts), 1)
        self.assertEqual(self.summary_now()['handled'], [2, 3])

    def test_resolved_pages_are_read_only_and_missing_original_does_not_unlock_text(self):
        with patch.object(source_review, '_pdf', return_value=None):
            first = review.get('T01', 2)['segments'][0]
            self.assertFalse(first['can_confirm'])
            with self.assertRaises(ValueError):
                self.act(first, 'confirmed', text='原件已失。', confirmed=True)
            self.act(first, 'ignored')
        self.summary.update(partial=[], resolved=[2], anchors={})
        del self.projected[1:3]
        item = review.get('T01', 2)
        self.assertEqual(item['group'], 'resolved')
        self.assertFalse(item['segments'])
        self.assertFalse(item['page_review'])
        self.assertEqual(item['verified_segments'][0]['anchor'], self.native['id'])

    def test_modern_page_with_no_legacy_segments_uses_page_decision(self):
        self.book['source_page_issues'] = {'layout_review': [2]}
        self.projected[:] = [self.native]
        self.summary['anchors'] = {}
        self.assertTrue(review.get('T01', 2)['page_review'])

    def test_only_the_formula_is_saved_ignored_or_reopened(self):
        row = dict(self.projected[1], id='pdf-column-2-' + 'e' * 24, 文本='BMI=W/H',
                   source_formula_box=[.1, .2, .45, .25], source_formula_marks=['2'])
        self.projected[:] = [self.native, row]
        self.summary.update(anchors={2: row['id']}, partial=[2], unresolved=[])
        segment = review.get('T01', 2)['segments'][0]
        self.assertEqual(segment['issue_kind'], 'formula')
        self.assertTrue(segment['can_confirm'])
        self.assertEqual(segment['locations'][0]['box'], row['source_formula_box'])
        self.assertIn('2', segment['reason'])
        with self.assertRaises(ValueError):
            self.act(segment, 'confirmed', confirmed=True, text='BMI=W/H')
        ignored = self.act(segment, 'ignored')['segments'][0]
        self.assertEqual(ignored['status'], 'ignored')
        self.assertEqual(self.summary_now()['handled'], [2])
        restored = self.act(ignored, 'pending')['segments'][0]
        self.assertEqual(restored['status'], 'pending')
        with patch.object(assets, 'all_assets', return_value=[]):
            self.act(restored, 'confirmed', confirmed=True, text='BMI=W/H²')
        self.assertEqual(store._seg_texts('T01')[row['id']], 'BMI=W/H²')
        self.assertEqual(row['文本'], 'BMI=W/H')
