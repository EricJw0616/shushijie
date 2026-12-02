"""Existing PDF imports benefit from new layout proofs while retaining human decisions."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import column_evidence as columns
import column_review
import page_review
import store


class NativeProjectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.pdf = root / 'book.pdf'
        self.pdf.touch()
        self.layout = root / '书.layout.jsonl'
        self.book = '书'
        for mock in (patch.object(store.E, 'RAW', str(root)), patch.object(store, 'DATA', str(root)),
                     patch.object(store, 'original_pdf', return_value=str(self.pdf)),
                     patch.object(store.E, 'book_json', return_value={'book': self.book}),
                     patch.object(store, 'load_library', return_value={'books': {}})):
            mock.start()
            self.addCleanup(mock.stop)
        self.left = ['左边第%d行有可追溯到原版的正文' % i for i in range(8)]
        self.right = ['右边第%d行含可追溯到原版的正文' % i for i in range(8)]
        self.lines = [dict(t=t, top=80 + 18 * i, x0=x, x1=x + 225, col=0, k='body')
                      for i in range(8) for t, x in ((self.left[i], 44), (self.right[i], 320))]
        self.page = dict(page=2, w=600, h=800, lines=self.lines)
        self.raw = {'id': 'T01-01-P01', 'source_page': 2, '篇': '入门', '篇序': 1,
                    '文本': ''.join(line['t'] for line in self.lines)}
        self.proof = {'full_coverage': True, 'native_flow': True, 'prior': None,
                      'bands': (self.left, self.right)}
        mock = patch.object(columns, '_verify_pdf', return_value={2: self.proof})
        mock.start()
        self.addCleanup(mock.stop)

    def test_legacy_mixed_rows_resolved_except_existing_human_correction(self):
        self.layout.write_text(json.dumps(self.page))
        rows = columns.source_rows('T01', self.book, [self.raw])
        summary = columns.review_summary('T01', self.book, [self.raw])
        self.assertEqual(summary['resolved'], [2])
        self.assertEqual([r['文本'] for r in rows], [''.join(self.left), ''.join(self.right)])
        projected = dict(self.raw, source_layout_suspect=True, source_layout_issue='mixed_columns')
        version = column_review._version('T01', projected, column_review._stamps('T01', self.book))
        entry = {'status': 'confirmed', 'text': '已逐字人工修正。', 'version': version}
        store.write_json(column_review._path('T01'), {self.raw['id']: entry})
        self.assertEqual(columns.source_rows('T01', self.book, [self.raw])[0]['文本'], '已逐字人工修正。')
        self.assertEqual(columns.review_summary('T01', self.book, [self.raw])['handled'], [2])

    def test_older_partial_page_and_page_with_no_published_rows_recover_once(self):
        self.page.update(column_order='partial', lines=[dict(row, k='column_pending') for row in self.lines])
        self.layout.write_text(json.dumps(self.page))
        before = dict(self.raw, source_page=1, id='before')
        after = dict(self.raw, source_page=3, id='after')
        for raw in ([before, self.raw, after], [before, after], []):
            with self.subTest(raw=len(raw)):
                rows, summary = columns._project('T01', self.book, raw)
                self.assertEqual(summary['recovered_layout_pages'], [2])
                self.assertEqual(summary['resolved'], [2])
                self.assertFalse(summary['partial'])
                self.assertEqual([row['source_page'] for row in rows], [1, 2, 2, 3] if raw else [2, 2])
                self.assertEqual([r['文本'] for r in rows if r['source_page'] == 2],
                                 [''.join(self.left), ''.join(self.right)])
        with patch.object(page_review, 'for_book', return_value={'2': {'status': 'accepted'}}):
            rows, summary = columns._project('T01', self.book, [self.raw])
            self.assertEqual(rows, [self.raw])
            self.assertEqual(summary['partial'], [2])
        record = {'source_page_issues': {'layout_review': [2, 4], 'review': [2]}}
        self.assertEqual(page_review.current_page_record(record, {'recovered_layout_pages': [2]})['source_page_issues'],
                         {'layout_review': [4], 'review': [2]})

    def test_original_section_headings_and_column_turn_continue_the_same_paragraph(self):
        bands = [('模块2',), ('基本技术',), ('本章导语。',), ('3.1　准备',), ('第一行前半', '句结束。'),
                 ('左栏最后一行', '右栏续完同一段。'), ('3.2　步骤',), ('右栏另一节。',)]
        originals = [dict(篇='前一章', 篇序=6), dict(篇='3.1 准备', 篇序=7), dict(篇='3.2 步骤', 篇序=8)]
        sections = {'模块2': '模块2 基本技术', '3.1　准备': '3.1　准备', '3.2　步骤': '3.2　步骤'}
        rows = columns._flow_rows(34, {'bands': bands, 'sections': sections}, list(enumerate(originals)), '教材')
        self.assertEqual([r['篇'] for r in rows], ['模块2 基本技术'] * 3 + ['3.1 准备'] * 3 + ['3.2 步骤'] * 2)
        self.assertEqual(rows[5]['文本'], '左栏最后一行右栏续完同一段。')
        self.assertEqual((rows[5]['篇序'], rows[7]['篇序']), (7, 8))
        original_rows = [dict(entry, source_page=34) for entry in originals]
        with patch.object(store, 'chapter_rows', return_value=original_rows), patch.object(store, 'read_jsonl', return_value=originals):
            outline = store.get_outline('T01', source=rows)
        self.assertEqual([(entry['篇'], entry['段数']) for entry in outline],
                         [('模块2 基本技术', 3), ('3.1 准备', 3), ('3.2 步骤', 2)])
        self.assertEqual(outline[-1]['首锚点'], rows[6]['id'])

    def test_footnote_marker_must_match_saved_characters_at_the_source_position(self):
        def line(text, top):
            return dict(t=text, x0=100, x1=240, top=top, bottom=top + 10, k='body')
        body = line('这是正文［1］。', 100)
        note = line('［1］作者。', 700)
        proof = {'bands': ((body['t'],),), 'native_flow': True, 'line_bands': ((body,),),
                 'archive_lines': ('这是正文。', '［1］', note['t']), 'footnotes': (note,)}
        self.assertTrue(columns._proof_matches_layout(proof, ('旧布局',), {'lines': [body, note]}))
        moved = [dict(body, t='这是正文。'), dict(note, t='［1］［1］作者。')]
        self.assertFalse(columns._proof_matches_layout(proof, ('旧布局',), {'lines': moved}))
        row = columns._flow_rows(2, proof, [(0, self.raw)], '书')[0]
        self.assertEqual(row['文本'], '这是正文［1］。')
        self.assertEqual(row['source_page_footnotes'], ['［1］作者。'])

    def test_cross_column_quote_is_verified_against_the_complete_native_paragraph(self):
        old = {'bands': (('左栏末尾',), ('在右栏接续。',))}
        flow = {'native_flow': True, 'bands': (('左栏末尾', '在右栏接续。'),)}
        with patch.object(columns, '_verify_pdf', side_effect=[{2: old}, {2: flow}]):
            self.assertTrue(columns.verified_original_quote('T01', 2, '栏末尾在右栏接续'))
        with patch.object(columns, '_verify_pdf', return_value={2: flow}):
            self.assertFalse(columns.verified_original_quote('T01', 2, '左栏接上了别处文字'))

    def test_ignored_and_restored_decisions_allow_independently_proven_repair(self):
        self.layout.write_text(json.dumps(self.page))
        before = dict(self.raw, source_layout_suspect=True, source_layout_issue='mixed_columns')
        version = column_review._version('T01', before, column_review._stamps('T01', self.book))
        for status in ('ignored', 'pending'):
            with self.subTest(status=status):
                store.write_json(column_review._path('T01'), {self.raw['id']: {'status': status, 'version': version}})
                rows, report = columns._project('T01', self.book, [self.raw])
                self.assertEqual(report['resolved'], [2])
                self.assertEqual(bool(report.get('recovered_decisions')), status == 'ignored')
                self.assertEqual([r['文本'] for r in rows], [''.join(self.left), ''.join(self.right)])

    def test_corrections_and_remaining_body_follow_physical_order_once(self):
        self.layout.write_text(json.dumps(self.page))
        before = dict(self.raw, source_layout_suspect=True, source_layout_issue='mixed_columns')
        proof = dict(self.proof, bands=(['前言。', '已校句。'], ['下一行。', '后文。']))
        native = columns._flow_rows(2, proof, [(0, self.raw)], self.book)
        reviewed = {'status': 'confirmed', 'text': '已校句\n下一行。', 'invalidations': {'checks': 'old'}}
        entry = {self.raw['id']: (before, reviewed)}
        result = columns._place_corrections(native, entry)
        self.assertEqual([r['文本'] for r in result], ['前言。', '已校句\n下一行。', '后文。'])
        self.assertEqual(result[1]['id'], self.raw['id'])
        self.assertEqual(result[1]['source_review_invalidations'], reviewed['invalidations'])
        self.assertEqual(result[1]['column_review_status'], 'confirmed')
        self.assertFalse(any(r.get('source_layout_suspect') for r in result))
        self.assertEqual(columns._place_corrections(native + native, entry), [])

    def test_legacy_paragraphs_cannot_omit_or_reorder_a_proven_heading(self):
        proof = {'bands': (['1.1 开篇', '甲段。', '乙段。'],)}
        first = dict(self.raw, id='first', 文本='甲段。', source_heading='1.1 开篇')
        second = dict(self.raw, id='second', 文本='乙段。')
        kept = columns._retain_existing_anchors([first, second], proof)
        self.assertEqual([(r['文本'], r['id']) for r in kept[1:]], [('甲段。', 'first'), ('乙段。', 'second')])
        self.assertEqual(kept[0]['文本'], '1.1 开篇')
        self.assertFalse(columns._retain_existing_anchors([first], proof))
        self.assertFalse(columns._retain_existing_anchors([second, first], proof))

    def test_short_two_column_tail_uses_nearby_verified_gutters(self):
        def sheet(page, count):
            return dict(self.page, page=page, lines=self.lines[:2 * count])
        pages = [sheet(1, 5), sheet(2, 1), sheet(3, 5), sheet(20, 1)]
        pages[1]['lines'] = [dict(self.lines[0], x0=45, x1=550, top=35, t='跨两栏的引言。')] + pages[1]['lines']
        self.layout.write_text('\n'.join(map(json.dumps, pages)))
        runs, _ = columns._joins(str(self.layout), *columns._stamp(str(self.layout))[:2])
        self.assertIn(2, runs)
        self.assertNotIn(20, runs)
        self.assertTrue(columns._mixed(runs[2][0], self.left[0][-6:] + self.right[0][:6]))
        self.assertFalse(columns._mixed(runs[2][0], self.left[0]))

    def test_stored_verified_status_gets_rechecked_without_changing_correct_ids(self):
        self.page.update(column_order='verified')
        self.layout.write_text(json.dumps(self.page))
        correct = [dict(self.raw, id='left', 文本=''.join(self.left)), dict(self.raw, id='right', 文本=''.join(self.right))]
        rows, summary = columns._project('T01', self.book, correct)
        self.assertEqual(rows, correct)
        self.assertEqual(summary['resolved'], [2])
        self.assertFalse(summary['historical'])
        # The same old label can also have been attached to interleaved prose.
        rows, summary = columns._project('T01', self.book, [self.raw])
        self.assertEqual([r['文本'] for r in rows], [r['文本'] for r in correct])
        self.assertEqual(summary['resolved'], [2])
        with patch.object(store, 'original_pdf', return_value=None):
            rows, summary = columns._project('T01', self.book, correct)
            self.assertEqual(rows, correct)
            self.assertEqual(summary['historical'], [2])
            self.assertFalse(summary['resolved'])
            rows, summary = columns._project('T01', self.book, [self.raw])
            self.assertTrue(rows[0]['source_layout_suspect'])
            self.assertEqual(summary['unresolved'], [2])

    def test_current_saved_proof_keeps_the_normal_upload_fast_path(self):
        self.page.update(column_order='verified', column_order_version=columns.COLUMN_ORDER_VERSION)
        self.layout.write_text(json.dumps(self.page))
        with patch.object(columns, '_verify_pdf') as verify:
            _, summary = columns._project('T01', self.book, [self.raw])
        verify.assert_not_called()
        self.assertEqual(summary['resolved'], [2])

    def test_unpaginated_legacy_paragraph_reaches_caption_repair_on_the_normal_reader(self):
        import pdf_side_captions
        self.layout.write_text(json.dumps({'page': 1, 'w': 600, 'h': 800, 'lines': []}))
        original = dict(self.raw, source_page=None, 文本='原正文插入图注后半句')
        repaired = dict(original, 文本='原正文后半句', source_caption_corrections=[{'page': 1, 'text': '插入图注'}])
        with patch.object(store, 'chapter_rows', return_value=[original]), \
                patch.object(pdf_side_captions, 'repair_side_caption_rows', return_value=[repaired]) as repair:
            self.assertEqual(store.get_segments('T01')['items'], [repaired])
        repair.assert_called_once_with(str(self.pdf), str(self.layout), [original])
        self.assertEqual(original['文本'], '原正文插入图注后半句')

    def test_column_numbers_do_not_authorize_diagram_labels_as_prose(self):
        caption = dict(self.lines[0], t='图2-3 力量曲线', top=650)
        lines = [dict(row, col=int(row['x0'] > 300)) for row in self.lines] + [caption]
        self.layout.write_text(json.dumps(dict(self.page, lines=lines)))
        one = dict(self.raw, id='intact', 文本=self.left[0])
        two = dict(self.raw, id='contaminated', 文本=self.right[0]+caption['t']+self.right[1])
        proof = {'full_coverage': False, 'verified_prose': True,
                 'bands': ((self.left[0],), (self.right[0], self.right[1]), (self.left[1],))}
        with patch.object(columns, '_verify_pdf', return_value={2: proof}):
            result, summary = columns._project('T01', self.book, [one, two])
        self.assertEqual(summary['partial'], [2])
        self.assertEqual(summary['unresolved'], [])
        clean = [row for row in result if not row.get('source_layout_suspect')]
        self.assertEqual([row['文本'] for row in clean], [self.left[0], self.right[0]+self.right[1], self.left[1]])
        self.assertEqual(clean[0]['id'], one['id'])
        self.assertEqual([r['id'] for r in result if r.get('source_layout_suspect')], [two['id']])

    def test_a_partitioned_page_only_asks_about_one_physical_formula(self):
        self.layout.write_text(json.dumps(self.page))
        proof = {**self.proof, 'full_coverage': False, 'verified_prose': True, 'complete_partition': True,
                 'review_regions': [{'kind': 'formula', 'text': 'BMI=W/H', 'marks': ['2'],
                                     'before_band': 1, 'box': [60, 220, 290, 237]}]}
        with patch.object(columns, '_verify_pdf', return_value={2: proof}):
            rows, summary = columns._project('T01', self.book, [self.raw])
        self.assertEqual([r['文本'] for r in rows], [''.join(self.left), 'BMI=W/H', ''.join(self.right)])
        suspect = [r for r in rows if r.get('source_layout_suspect')]
        self.assertEqual(len(suspect), 1)
        self.assertEqual(summary['anchors'][2], suspect[0]['id'])
        self.assertFalse(any(r['id'] == self.raw['id'] for r in rows))
        self.assertEqual(self.raw['文本'], ''.join(line['t'] for line in self.lines))
        self.assertEqual(suspect[0]['source_formula_box'][0], 0.1)

    def test_verified_formula_keeps_an_editors_existing_wording_and_anchor(self):
        self.layout.write_text(json.dumps(self.page))
        native = dict(t=self.left[0], x0=60, top=220, x1=270, bottom=240)
        proof = {**self.proof, 'line_bands': ((native,),)}
        before = {'id': 'previous-formula', 'source_page': 2, '文本': '原识别公式',
                  'source_formula_box': [.1, .275, .45, .3], 'source_formula_marks': ['2']}
        entry = {'status': 'confirmed', 'text': '上一版已经校正的公式²', 'formula_source': before,
                 'version': column_review._version('T01', before, column_review._stamps('T01', self.book))}
        store.write_json(column_review._path('T01'), {before['id']: entry})
        with patch.object(columns, '_verify_pdf', return_value={2: proof}):
            rows, summary = columns._project('T01', self.book, [self.raw])
        self.assertEqual(summary['resolved'], [2])
        self.assertEqual(summary['recovered_decisions'][2], [before['id']])
        self.assertEqual(rows[0]['id'], before['id'])
        self.assertEqual(rows[0]['文本'], entry['text'])
        self.assertIn(self.right[-1], ''.join(r['文本'] for r in rows))

    def test_confirmed_diagram_encoding_releases_the_body_and_keeps_the_figure_location(self):
        glyphs = '(cid:832)(cid:1152)'
        labels = dict(t=glyphs, x0=90, x1=170, top=248, bottom=262, k='body')
        self.page['lines'] = self.lines + [labels]
        self.layout.write_text(json.dumps(self.page))
        flagged = dict(self.raw, 文本=self.raw['文本'] + glyphs, source_layout_suspect=True,
                       source_layout_issue='formula_or_encoding')
        figure = {'caption': '图1 结构', 'box': [60, 235, 260, 290], 'lines': [labels]}
        proof = dict(self.proof, figure_encodings=[figure])
        with patch.object(columns, '_verify_pdf', return_value={2: proof}):
            rows, summary = columns._project('T01', self.book, [flagged])
        self.assertEqual(summary['resolved'], [2])
        self.assertEqual(summary['recovered_encoding_anchors'], [flagged['id']])
        self.assertEqual([r['文本'] for r in rows], [''.join(self.left), ''.join(self.right)])
        self.assertEqual(rows[0]['source_page_figure_encodings'],
                         [{'caption': '图1 结构', 'box': [0.1, 0.29375, 0.4333333, 0.3625]}])
        self.assertTrue(all(not r.get('source_layout_suspect') for r in rows))

        # Repeat against a previous import with the right column numbers: a
        # single unrecoverable graphic label can still contaminate its body.
        archive = [dict(r, col=int(r['x0'] > 300)) for r in self.lines]
        archive.extend([dict(labels, bottom=None), dict(self.lines[0], t='图1 结构', top=295)])
        self.layout.write_text(json.dumps(dict(self.page, lines=archive)))
        straight = dict(flagged, 文本=''.join(self.left) + glyphs)
        with patch.object(columns, '_verify_pdf', return_value={2: proof}):
            rows, summary = columns._project('T01', self.book, [straight])
        self.assertEqual(summary['recovered_encoding_anchors'], [straight['id']])
        self.assertEqual(summary['resolved'], [2])
        self.assertEqual(''.join(r['文本'] for r in rows), ''.join(self.left + self.right))

        outside = dict(labels, t='(cid:1234)', x0=330, x1=380)
        for unproven, group, lines in [
                (proof, [flagged], self.lines + [dict(labels, x0=labels['x0'] + 2)]),
                (dict(proof, figure_encodings=[]), [flagged], self.page['lines']),
                (proof, [dict(flagged, 文本=flagged['文本'] + outside['t'])], self.page['lines'] + [outside]),
                (proof, [dict(flagged, 文本=flagged['文本'] + '(cid:4321)')], self.page['lines']),
                (proof, [dict(flagged, source_review={'id': 'editor'})], self.page['lines']),
                (dict(proof, full_coverage=False), [flagged], self.page['lines'])]:
            self.layout.write_text(json.dumps(dict(self.page, lines=lines)))
            with self.subTest(unproven=unproven['full_coverage'], groups=group), \
                    patch.object(columns, '_verify_pdf', return_value={2: unproven}):
                result, summary = columns._project('T01', self.book, group)
                self.assertFalse(summary.get('recovered_encoding_anchors'))
                self.assertNotIn(2, summary.get('resolved', []))
                self.assertTrue(any(r['id'] == group[0]['id'] for r in result))

    def test_native_numbered_heading_recovers_only_at_the_same_ocr_title(self):
        title = dict(t='2.4.2　恢复与再生训练方法及原理', x0=320.3, x1=506.7, top=692.4, bottom=704.7)
        ocr = dict(t='恢复与再生训练方法及原理', x0=359, x1=506.2, top=692.3, k='body', ocr_score=.999)
        proof = {'native_flow': True, 'full_coverage': True, 'bands': ((title['t'],),),
                 'sections': {title['t']: title['t']}, 'line_bands': ((title,),)}
        self.assertTrue(columns._positioned_lines_match_archive(proof, {'lines': [ocr]}))
        for source in [dict(ocr, t='恢复与再生训练其他标题'), dict(ocr, x0=320), dict(ocr, top=680)]:
            self.assertFalse(columns._positioned_lines_match_archive(proof, {'lines': [source]}))
        self.assertFalse(columns._positioned_lines_match_archive(dict(proof, sections={}), {'lines': [ocr]}))

    def test_confirmed_printed_header_survives_without_becoming_a_body_quote(self):
        from understanding import supported_source
        headers = [dict(t='校订后的', x0=300, x1=414, top=52, bottom=63),
                   dict(t='87', x0=435, x1=450, top=56, bottom=69),
                   dict(t='篇名', x0=310, x1=414, top=65, bottom=75)]
        decision = {self.raw['id']: (self.raw, {'status': 'confirmed', 'text': '校订后的篇名'})}
        native = columns._flow_rows(2, self.proof, [(0, self.raw)], '书')
        rows = columns._place_corrections(native, decision, {'headers': headers})
        self.assertEqual((rows[0]['文本'], rows[0]['id']), ('校订后的篇名', self.raw['id']))
        self.assertFalse(supported_source(rows[0]))
        self.assertEqual([r['文本'] for r in rows if supported_source(r)], [r['文本'] for r in native])
        self.assertFalse(columns._place_corrections(native, decision, {'headers': headers[:1]}))

    def test_confirmed_labels_are_separate_from_body_and_garbled_raw_figure_lines(self):
        fig = {'caption': '图1 训练计划', 'box': [60, 120, 360, 320], 'labels': ['控制性部分', '评价'],
               'lines': [dict(t='内划'), dict(t='(cid:832)')]}
        first = dict(self.raw)
        projected = columns._page_elements([first], dict(self.proof, figure_regions=[fig]), self.page)
        places = projected[0]['source_page_illustrations']
        self.assertEqual(places, [{'caption': '图1 训练计划', 'box': [.1, .15, .6, .4], 'labels': ['控制性部分', '评价']}])
        self.assertEqual(first['文本'], self.raw['文本'])

    def test_open_continuation_inherits_printed_section_only_across_verified_physical_pages(self):
        intro = '规划与'
        tail = '与实施'
        section = '3.2　年度计划'
        def line(text, col, top):
            return dict(t=text, x0=50 if col == 0 else 320, x1=270 if col == 0 else 550,
                        top=top, bottom=top + 10, col=col)
        a = {'line_bands': ((line(intro, 1, 737),),), 'sections': {section: section}, 'full_coverage': True}
        b = {'line_bands': ((line(tail, 0, 80),),), 'full_coverage': True}
        first = dict(self.raw, 文本=intro, source_native_flow=True, source_heading=section, 篇=section)
        second = dict(self.raw, 文本=tail, source_native_flow=True, source_heading='旧分节', source_page=3)
        layouts = {n: (None, self.page) for n in (2, 3)}
        rows = [first, second]
        columns._continue_printed_sections(rows, {2: a, 3: b}, layouts)
        self.assertEqual(rows[1]['篇'], section)
        self.assertEqual(rows[1]['id'], second['id'])
        for previous in [dict(first, 文本='句子完毕。'), dict(first, column_review_status='confirmed')]:
            rows = [previous, second]
            columns._continue_printed_sections(rows, {2: a, 3: b}, layouts)
            self.assertIs(rows[1], second)

    def test_old_partial_fragment_id_is_located_after_whole_page_reflow(self):
        old = dict(self.raw, id='pdf-column-2-' + '2' * 24, 段=1, 文本='只在旧版公开的完整短句。')
        with patch.object(columns, 'native_column_rows', return_value=()), \
                patch.object(columns, '_historic_illustration_fragments', return_value=[old]):
            prior = columns.native_context('T01', old['id'], radius=0)
        self.assertEqual(prior['items'][0]['文本'], old['文本'])
        self.assertEqual(prior['source_page'], old['source_page'])

    def test_single_column_verified_quote_excludes_running_headers(self):
        self.layout.write_text(json.dumps(self.page))
        proof = {**self.proof, 'verified_single_column': True, 'archive_aligned': True,
                 'headers': [dict(t='版面页眉')]}
        with patch.object(columns, '_verify_pdf', return_value={}), \
                patch.object(columns, '_verify_single_columns', return_value={2: proof}):
            self.assertTrue(columns.verified_original_quote('T01', 2, self.left[0]))
            self.assertFalse(columns.verified_original_quote('T01', 2, '版面页眉'))
