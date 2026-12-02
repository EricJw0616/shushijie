"""Coordinate-backed PDF review gates; no OCR or model service required."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'platform' / 'engine'))

import atlas
import ingest
import pages as page_roles
import story
import structure
import tocclean
import wash


def glyph_rows(spacing=24, leading=13, columns=2):
    return [{'text': '甲乙丙丁'[col], 'x0': 80 + col * spacing,
             'x1': 90 + col * spacing, 'top': 100 + row * leading,
             'bottom': 110 + row * leading}
            for row in range(6) for col in range(columns)]


def booklist(page=198):
    lines = [{'t': '系列书目', 'k': 'body', 'top': 60, 'x0': 180, 'x1': 220}]
    for i in range(12):
        x0 = 40 if i % 2 == 0 else 230
        lines.append({'t': '作者' + chr(0x7532 + i) + '：一部有趣的作品',
                      'k': 'body', 'top': 100 + i // 2 * 20, 'x0': x0, 'x1': x0 + 140})
    return {'page': page, 'w': 440, 'h': 600, 'lines': lines}


class PageSafetyTests(unittest.TestCase):
    def test_page_roles_use_original_headings_separately_from_toc_and_unreadable_pages(self):
        def sheet(number, *lines, **flags):
            return {'page': number, 'lines': [{'t': line, 'k': 'body'} for line in lines], **flags}

        sheets = [sheet(1, ocr={'status': 'no_text'}),
                  sheet(2, '图书在版编目（CIP）数据', 'ISBN 9781234567897', '责任编辑 李明'),
                  sheet(3, '目', '录', '第一章 入门………………1', '后记……………………33'),
                  sheet(4, '第一章 入门', '正文提到参考文献和后记，下面讲解方法。'),
                  sheet(5, '后记|30', '这里只是页眉，仍然在介绍方法。'),
                  sheet(6, '征引書目', '[1] 作者，资料名。'),
                  sheet(7, ocr={'status': 'unavailable'}),
                  sheet(8, '人名索引', '张三 12，15')]
        result = {r['role']: r for r in page_roles.classify_pages(sheets, '示例图书')['roles']}
        self.assertEqual(result['cover']['status'], 'unreadable')
        self.assertEqual(result['cover']['evidence'][0]['page'], 1)
        self.assertEqual(result['copyright']['spans'], [{'from': 2, 'to': 2}])
        self.assertEqual(result['toc']['spans'], [{'from': 3, 'to': 3}])
        self.assertEqual(result['postscript']['status'], 'needs_review')
        self.assertEqual(result['postscript']['evidence'], [
            {'page': 3, 'quote': '后记……………………33', 'source': 'printed_toc'}])
        self.assertEqual(result['references']['spans'], [{'from': 6, 'to': 6}])
        self.assertEqual(result['references']['evidence'][0]['quote'], '征引書目')
        self.assertEqual(result['errata']['status'], 'unreadable')
        self.assertEqual(result['errata']['evidence'][0]['page'], 7)

    def test_known_text_file_and_missing_pdf_layout_have_different_states(self):
        self.assertEqual({r['status'] for r in page_roles.classify_pages([], source_format='docx')['roles']},
                         {'not_applicable'})
        self.assertEqual({r['status'] for r in page_roles.classify_pages([], source_format='pdf')['roles']},
                         {'not_checked'})
        sheet = {'page': 1, 'lines': [{'t': '第一章 正文', 'k': 'body'}]}
        result = {r['role']: r for r in page_roles.classify_pages([sheet])['roles']}
        self.assertEqual(result['errata']['status'], 'not_found')
        self.assertNotIn('该书没有', result['errata']['note'])

    def test_directory_continuation_matches_printed_folios_without_consuming_body(self):
        def sheet(number, *lines):
            return {'page': number, 'lines': [{'t': text, 'k': 'body'} for text in lines]}

        first = ('001第一部分', '010技术准备', '023流程说明', '034测试方法')
        second = ('041第一种做法', '060第二种做法', '084第三种做法', '100实践安排')
        for join in (lambda rows: rows, lambda rows: (' _ '.join(rows[:2]), ' _ '.join(rows[2:]))):
            sheets = [sheet(1, '目录', *join(first)), sheet(2, *join(second)),
                      sheet(3, '第一章 索引以外的正文', '这里是实际正文，目录已经结束。'),
                      sheet(4, '103后续步骤', '104例题', '105练习', '106参考')]  # Numbered body, past its directory.
            result = {role['role']: role for role in page_roles.classify_pages(sheets)['roles']}
            self.assertEqual(result['toc']['spans'], [{'from': 1, 'to': 2}])
            self.assertEqual(result['toc']['evidence'][0]['quote'], '目录')
            self.assertEqual(result['body']['spans'], [{'from': 3, 'to': 4}])

    def test_page_hierarchy_preserves_module_count_and_distinguishes_numbered_subheadings(self):
        def sheet(number, *lines):
            return {'page': number, 'lines': [{'t': text, 'k': 'body'} for text in lines]}

        sheets = [sheet(1, '目录', '模块1 选材', '模块2 训练', '模块3 评估'),
                  sheet(2, '模块1 选材', '1.1 步骤', '1.1.2 实践方法', '专项运动训练需要充分考虑青少年的身体发育情况。')]
        outline = [{'篇': name, '首锚点': str(i)} for i, name in enumerate(('模块1 选材', '1.1 步骤', '1.1.2 实践方法'))]
        result = page_roles.classify_pages(sheets, outline=outline)
        self.assertEqual(result['stats']['module_count'], 3)
        self.assertEqual(result['stats']['numbered_section_count'], 2)
        self.assertEqual([(row['kind'], row['level']) for row in result['headings']],
                         [('module', 1), ('section', 2), ('section', 3)])

    def test_verified_split_title_and_minor_import_alias_use_physical_evidence(self):
        def row(text, height=45):
            return {'t': text, 'k': 'body', 'top': 100, 'bottom': 100 + height}

        sheets = [{'page': 1, 'h': 650, 'lines': [row('小足球协会'), row('青少年教练年级'), row('培训教材'), row('测试出版社', 10)]},
                  {'page': 2, 'h': 650, 'lines': [row('小足球协会'), row('青少年教练年级培训材料')]},
                  {'page': 3, 'lines': [row('目录')]}]
        with patch.object(page_roles, '_colour_title_page', return_value=True):
            roles = {r['role']: r for r in page_roles.classify_pages(sheets, '小足球协会青少年教练年级培训材料')['roles']}
        self.assertEqual(roles['cover']['evidence'][0]['quote'], '小足球协会 青少年教练年级 培训教材')
        self.assertEqual(roles['title_page']['spans'], [{'from': 2, 'to': 2}])

    def test_a_divider_requires_directory_layout_and_exact_original_text(self):
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen.canvas import Canvas

        def stored(number, *lines):
            return {'page': number, 'w': 400, 'h': 600, 'lines': [
                {'t': text, 'k': 'body', 'x0': 130, 'x1': 270, 'top': 210, 'bottom': 245}
                for text in lines], **({'ocr': {'status': 'no_text'}} if number > 1 else {})}

        sheets = [stored(1, '目录', '基础训练篇', '实景教学篇'), stored(2, '基础训练篇'), stored(3, '实景教学篇')]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'source.pdf'
            layout = Path(folder) / 'source.layout.jsonl'
            layout.write_text('\n'.join(json.dumps(s) for s in sheets), encoding='utf-8')
            pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
            pdf = Canvas(str(path), pagesize=(400, 600))
            for texts in (('目录',), ('基础训练篇',), ('实景教学篇', '这是真正的正文。')):
                pdf.setFont('STSong-Light', 24)
                for offset, text in enumerate(texts):
                    pdf.drawCentredString(200, 375 - offset * 90, text)
                pdf.showPage()
            pdf.save()
            evidence = page_roles.cached_verified_dividers(path, layout)
            self.assertEqual(evidence, ({'page': 2, 'title': '基础训练篇', 'source': 'pdf_native'},))
            summary = page_roles.classify_pages(sheets, verified_dividers=evidence)
            self.assertEqual(summary['headings'][0]['kind'], 'part')
            self.assertEqual(summary['headings'][0]['page'], 2)

    def test_wide_sheet_directory_proves_short_chapters_without_consuming_facing_text(self):
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen.canvas import Canvas

        titles = ['纸上风景', '城市素描', '光影变化', '室内装饰']
        opposite = '版权信息和印刷说明保持原样。'
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))

        def write_pdf(path, *, correction=''):
            pdf = Canvas(str(path), pagesize=(680, 480))
            for page in range(1, 10):
                if page == 1:
                    pdf.setFont('STSong-Light', 20)
                    pdf.drawCentredString(510, 390, '目录')
                    pdf.setFont('STSong-Light', 14)
                    pdf.drawCentredString(170, 315, opposite)
                    for index, title in enumerate(titles):
                        pdf.drawCentredString(510, 340 - 30 * index, f'{title}   {index * 4 + 1}')
                elif page % 2 == 0:
                    pdf.setFont('STSong-Light', 21)
                    pdf.drawCentredString(510, 285, titles[page // 2 - 1])
                    if page == 4 and correction:
                        pdf.drawString(60, 100, correction)
                else:
                    pdf.setFont('STSong-Light', 14)
                    for index in range(6):
                        pdf.drawString(405, 350 - 20 * index, '纸面安排影响阅读。我们逐项观察位置和变化。')
                pdf.showPage()
            pdf.save()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'source.pdf'
            raw_layout = Path(folder) / 'raw.layout.jsonl'
            write_pdf(path)
            archived = atlas.layout_pdf(path)
            ingest.write_layout(str(raw_layout), archived)
            legacy = page_roles.cached_verified_dividers(path, raw_layout)
            self.assertEqual([(row['page'], row['title']) for row in legacy], list(zip((2, 4, 6, 8), titles)))

            with patch('pdf_ocr.recover_pages', return_value={}) as ocr:
                result = ingest.extract(path, 'pdf')
            self.assertEqual([row['page'] for row in ocr.call_args.args[1]], [3, 5, 7, 9])
            self.assertIn(opposite, result['text'])
            self.assertNotIn('纸上风景   1', result['text'])
            self.assertEqual([row['k'] for row in result['layout'][0]['lines']], ['body'] + ['toc'] * 5)
            self.assertNotIn('non_body', result['layout'][0])
            layout = Path(folder) / 'verified.layout.jsonl'
            ingest.write_layout(str(layout), result['layout'])
            plan = structure.probe(result['text'], layout_path=layout)
            self.assertEqual(plan['pattern'], 'printed_spread_contents')
            self.assertEqual([(title, page) for title, _, page in plan['pdf_outline']],
                             list(zip(titles, (2, 4, 6, 8))))
            self.assertNotEqual(structure.probe(result['text'].replace(titles[1], '改写的标题'),
                                                layout_path=layout).get('pattern'), plan['pattern'])

            conflicting = Path(folder) / 'conflicting.pdf'
            write_pdf(conflicting, correction='其他真实印刷文字。')
            for near_match, original in ((archived, conflicting), (deepcopy(archived), path)):
                if original == path:
                    near_match[0]['lines'][-1]['t'] = '室内装饰   15'
                page_roles.attest_printed_spread(near_match, original)
                self.assertFalse(any(row.get('printed_section') for row in near_match))
                self.assertTrue(all(row['k'] == 'body' for row in near_match[0]['lines']))

    def test_terminal_citations_credits_and_contributor_half_sheet_require_native_evidence(self):
        import pypdfium2
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen.canvas import Canvas

        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'source.pdf'
            pdf = Canvas(str(path), pagesize=(680, 480))
            pdf.setFont('STSong-Light', 14)
            pdf.drawCentredString(170, 260, '李晓明/著')
            pdf.drawCentredString(510, 225, '前言 李思雨  1')
            pdf.showPage()
            pdf.setFont('STSong-Light', 20)
            pdf.drawCentredString(510, 285, '纸上风景')
            pdf.showPage()
            pdf.setFont('STSong-Light', 24)
            pdf.drawCentredString(170, 424, '出处')
            pdf.drawCentredString(510, 424, '插图版权')
            pdf.setFont('STSong-Light', 13)
            citations = ('创作录（2001）', '绘画集（2005）', '学生文集（2021）')
            captions = ('第2页：铅笔速写', '第4页：线稿比较', '第6页：油画局部')
            for index, (citation, caption) in enumerate(zip(citations, captions)):
                pdf.drawCentredString(170, 385 - index * 30, citation)
                pdf.drawCentredString(510, 385 - index * 30, caption)
            pdf.setFont('STSong-Light', 10)
            pdf.drawCentredString(170, 25, '4')
            pdf.drawCentredString(510, 25, '5')
            pdf.showPage()
            pdf.setPageSize((340, 480))
            pdf.setFont('STSong-Light', 14)
            bio = ('李晓明是一位画家，创作多种形式的作品。', '近年来在不同城市参与策划展览。', '他也为学校开设计课程。',
                   '李思雨是一位作家，常研究绘画与城市空间。', '她曾参加多个地区交流活动。', '她主持读书小组并发表多部著作。')
            for index, text in enumerate(bio):
                pdf.drawString(40, 380 - index * 19 - (35 if index >= 3 else 0), text)
            pdf.showPage()
            pdf.save()

            layouts = atlas.layout_pdf(path)
            toc = [('前言李思雨', 1), ('纸上风景', 3), ('出处', 4), ('插图版权', 5)]
            dividers = [{'page': 2, 'printed_page': 3}]
            with pypdfium2.PdfDocument(path) as original:
                evidence = page_roles._spread_backmatter(layouts, original, 1, toc, dividers)
                self.assertEqual([row['page'] for row in evidence], [3, 4])
                self.assertEqual(evidence[1]['names'], ['李晓明', '李思雨'])
                self.assertEqual([row['page'] for row in page_roles._spread_backmatter(
                    layouts, original, 1, [('前言别的人', 1), *toc[1:]], dividers)], [3])
                wrong_folio = deepcopy(layouts)
                next(row for row in wrong_folio[2]['lines'] if row['t'] == '5')['x0'] -= 60
                wrong_folio[2]['lines'][-1]['x1'] -= 60
                self.assertFalse(page_roles._spread_backmatter(wrong_folio, original, 1, toc, dividers))

    def test_interleaved_vertical_glyphs_require_repeated_coordinates(self):
        self.assertTrue(atlas._interleaved_vertical_rows(glyph_rows()))
        self.assertFalse(atlas._interleaved_vertical_rows(glyph_rows()[:6]))
        self.assertFalse(atlas._interleaved_vertical_rows(glyph_rows(columns=1)))

    def test_horizontal_short_lines_and_prose_are_not_vertical(self):
        self.assertFalse(atlas._interleaved_vertical_rows(glyph_rows(spacing=11)))
        self.assertFalse(atlas._interleaved_vertical_rows(glyph_rows(leading=24)))
        prose = glyph_rows(spacing=11, columns=4)
        self.assertFalse(atlas._interleaved_vertical_rows(prose))

    def test_cropped_facing_page_cannot_trigger_vertical_order_review(self):
        spread = glyph_rows(spacing=450)
        page = atlas._visible_chars(spread, (400, 0, 840, 600))
        self.assertEqual(len(page), 6)
        self.assertTrue(atlas._interleaved_vertical_rows(spread))
        self.assertFalse(atlas._interleaved_vertical_rows(page))
        self.assertTrue(atlas._interleaved_vertical_rows(atlas._visible_chars(spread, (0, 0, 840, 600))))

    def test_catalogue_requires_tail_heading_and_aligned_distinct_authors(self):
        self.assertTrue(atlas._backmatter_booklist(booklist(), 200))
        self.assertFalse(atlas._backmatter_booklist(booklist(page=100), 200))
        for heading in ('参考文献', '人物对话', '目录'):
            page = booklist()
            page['lines'][0]['t'] = heading
            self.assertFalse(atlas._backmatter_booklist(page, 200))
        page = booklist()
        page['bookmarks'] = [{'title': '系列书目', 'level': 1}]
        self.assertFalse(atlas._backmatter_booklist(page, 200))
        page = booklist()
        for line in page['lines'][1:]:
            line['x0'] = 40
        self.assertFalse(atlas._backmatter_booklist(page, 200))

    def test_catalogue_does_not_absorb_explanatory_prose(self):
        page = booklist()
        page['lines'].append({'t': '这段文字解释作者的观点。', 'k': 'body',
                              'top': 400, 'x0': 40, 'x1': 220})
        self.assertFalse(atlas._backmatter_booklist(page, 200))

    def test_non_body_is_preserved_in_layout_but_excluded_from_text_and_entries(self):
        pages = [{'page': 1, 'lines': [{'t': '正常正文。', 'k': 'body'}]},
                 {'page': 2, 'non_body': 'backmatter_booklist',
                  'lines': [{'t': '目录中的作者和书名。', 'k': 'body'}]},
                 {'page': 3, 'layout_review': 'vertical_text_order',
                  'lines': [{'t': '串列的待核对文字。', 'k': 'body'}]}]
        text = atlas.pages_to_text(pages, mark_pages=True)
        self.assertNotIn('目录中的作者', text)
        self.assertIn('串列的待核对文字', text)
        self.assertEqual(pages[1]['lines'][0]['t'], '目录中的作者和书名。')
        with patch.object(atlas, '_cut_entries', side_effect=lambda full, *args: full):
            self.assertEqual(atlas.entries_from_pages(pages), '正常正文。\n')

    def test_layout_review_survives_accepted_ocr_and_old_raw_cannot_restore_catalogue(self):
        pages = [{'page': 1},
                 {'page': 2, 'layout_review': 'vertical_text_order', 'ocr': {'status': 'body'}},
                 {'page': 3, 'non_body': 'backmatter_booklist'}]
        raw = '\n'.join(f'<<<PAGE {i}>>>\n这是一段需要保留出处的中文内容。' for i in (1, 2, 3))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'book.layout.jsonl'
            path.write_text('\n'.join(json.dumps(page) for page in pages), encoding='utf-8')
            segments, _ = wash.build(raw, 'T01', [], layout_path=path)
        self.assertEqual([row['source_page'] for row in segments], [1, 2])
        self.assertNotIn('source_layout_suspect', segments[0])
        self.assertTrue(segments[1]['source_layout_suspect'])
        self.assertEqual(segments[1]['source_layout_issue'], 'vertical_text_order')
        self.assertEqual(segments[1]['source_ocr_status'], 'body')

    def test_pending_lines_are_excluded_from_page_evidence_and_profiles_stay_in_column(self):
        def item(text, col, top, kind='body'):
            return {'t': text, 'k': kind, 'x0': 145 + 160 * col, 'top': top, 'col': col}

        page = {'page': 8, 'column_order': 'partial', 'lines': [
            item('姓名：甲某', 0, 60), item('身份：编辑', 0, 80),
            item('姓名：乙某', 1, 61), item('身份：作者', 1, 81),
            item('不可靠的目录标题', 0, 30, 'column_pending'),
            item('刊书页眉', 0, 10, 'header')]}
        self.assertNotIn('目录', page_roles.page_text_full(page))
        self.assertIn('刊书页眉', page_roles.page_text_full(page))
        self.assertEqual(len(page_roles.page_lines(page)), 5)
        profiles = story.people_from_pages([page])
        self.assertEqual([(row['name'], row['fields']['身份'], row['page']) for row in profiles],
                         [('甲某', '编辑', 8), ('乙某', '作者', 8)])

    def test_verified_numeric_body_survives_toc_cleanup_and_segment_provenance(self):
        contents = '\n'.join(f'章节{i}..........{i}' for i in range(1, 13))
        checked = {'page': 8, 'column_order': 'complete', 'lines': [
            {'t': text, 'k': 'body', 'col': 0, 'column_verified': True}
            for text in ('原页第一个读数2020', '17', '分组记录完毕。')]}
        body = atlas.pages_to_text([checked], mark_pages=True)
        raw = f'<<<PAGE 1>>>\n目录\n{contents}\n{body}\n<<<PAGE 9>>>\n17\n普通旧正文。'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'book.layout.jsonl'
            path.write_text(json.dumps(checked), encoding='utf-8')
            text, toc = tocclean.clean(raw)
            self.assertGreater(toc['删除行数'], 0)
            segments, _ = wash.build(text, 'T01', [], layout_path=path)
            altered, _ = wash.build(text.replace('17\u2028', '71\u2028'), 'T01', [], layout_path=path)
        self.assertEqual([(row['source_page'], row.get('source_method'), row['文本']) for row in segments],
                         [(8, 'pdf_native_columns', '原页第一个读数2020\u202817\u2028分组记录完毕。'),
                          (9, None, '普通旧正文。')])
        self.assertNotIn('source_method', altered[0])


if __name__ == '__main__':
    unittest.main()
