# -*- coding: utf-8 -*-
"""页面结构识别（12 项）。

输入：书库分类/raw/<书名>.layout.jsonl（每页每行的文字、坐标、行类型）
输出：platform/out/<code>/page_roles.json

原则：
  1. 只判“这一页是什么”，不改版面、不改切分。
  2. 一页可以同时属于多个结构（例如 CIP 和前言同页），roles 用区间表示，允许重叠。
  3. 区分可定位的原页、目录线索、无法读取的页面和本次未定位。
  4. 没有版面数据时记录检查状态。
"""
import io
import json
import os
import re
import sys
import unicodedata
from contextlib import closing
from functools import lru_cache

import paths as P

PAGE_ROLES_VERSION = 4

ROLES = [
    ('cover', '封面'),
    ('copyright', '版权页'),
    ('title_page', '书名页'),
    ('toc', '目录'),
    ('preface', '前言'),
    ('body', '正文内容'),
    ('headings', '标题层级'),
    ('postscript', '后记'),
    ('appendix', '附录'),
    ('references', '参考文献'),
    ('index', '索引'),
    ('errata', '勘误表'),
]

BACK_WORDS = {
    'postscript': re.compile(r'(?:出版|再版|新版|编写|编|译|代)?[后後][记記]|跋(?:文)?|[编編]後語|afterword|postscript', re.I),
    'appendix': re.compile(r'附[录錄](?:[一二三四五六七八九十\dA-Z]+|[（(][一二三四五六七八九十\dA-Z]+[）)])?|appendix[A-Z]?|appendices', re.I),
    'references': re.compile(r'(?:主要)?(?:(?:参考|參考|引用|征引|徵引)[书書]目|引[书書]目[录錄]|[参參]考文[献獻]|[参參]考[资資]料)|bibliography|references|workscited', re.I),
    'index': re.compile(r'(?:(?:中英文?|英文|人名|地名|[书書]名|主题|主題|[术術][语語]|[词詞][条條]|[图圖]版))?索引|index', re.I),
    'errata': re.compile(r'[勘刊][误誤](?:表|[记記])?|正[误誤]表|更正表|errata|corrigenda', re.I),
}

FRONT_WORDS = re.compile(r'前言|(?:重刊|再版|新版)?序(?:言)?|[导導][读讀]|[编編]者的[话話]|自序|代序|.{1,8}先生序|[\u3400-\u9fff]{1,4}[译譯]本序')
CHAPTER = re.compile(r'第[一二三四五六七八九十百零〇0-9]{1,4}\s*章')
CHAPTER_EN = re.compile(r'Chapter\s*[0-9]{1,3}', re.I)
ENTRY = re.compile(r'姓名\s*[：:]|生卒年\s*[：:]|来\s*源|生\s*境|分\s*布')
_COVER = re.compile(r'封面|cover', re.I)
_TITLE_PAGE = re.compile(r'[书書]名[页頁]|扉[页頁]|titlepage', re.I)
_COPYRIGHT = re.compile(r'版[权權][页頁]|copyright(?:page)?', re.I)
_CIP_HEADING = re.compile(r'[图圖][书書]在版[编編]目(?:[（(](?:CIP|ＣＩＰ)[）)])?(?:[数數][据據])?', re.I)
_IMPRINT_LABELS = ('责任编辑', '出版发行', '封面设计', '印刷', '定价', '版次', '印次', '印张', '开本', '字数', '出品人')
_LEADING_CHAPTER = re.compile(r'^(?:第[一二三四五六七八九十百零〇0-9]{1,4}[章节]|Chapter\d)', re.I)
_FOLIO = re.compile(r'(?:([^|｜]+)[|｜](\d{1,5})|(\d{1,5})[|｜]([^|｜]+))$')
_INDEX_ENTRY = re.compile(r'[^\W\d_][^\d。！？，,]{1,18}\s*\d{1,4}(?:\s*[,，、]\s*\d{1,4})*\s*[,，、]?$', re.UNICODE)
_UNREAD_OCR = frozenset(('review', 'no_text', 'failed', 'unavailable'))
_BOOK_END = re.compile(r'[\[\(【（]?(?:全[书書文篇])完[\]\)】）]?')
_BODY_ENTRY = re.compile(r'总论|總論|导论|導論|绪论|緒論|introduction', re.I)
_MODULE_HEAD = re.compile(r'^模块\s*(\d{1,3})(?:\s|$)')
_SECTION_HEAD = re.compile(r'^\d{1,3}[A-Za-z]?(?P<path>(?:[.．]\d{1,3}){1,5})\s+\S')
_DIVIDER = re.compile(r'[\u3400-\u9fff]{1,19}(?:篇|部|卷|编|編|部分)')


def _norm(s):
    return re.sub(r'[\s\u3000\xa0]+', '', s or '')


def page_text(pg, include_header=False):
    parts = []
    for ln in page_lines(pg):
        if not include_header and ln.get('k') == 'header':
            continue
        parts.append(ln['t'])
    return ' '.join(parts)


def page_norm(pg):
    return _norm(page_text(pg))


def page_lines(pg):
    return [ln for ln in (pg.get('lines') or [])
            if ln.get('k') != 'column_pending' and (ln.get('t') or '').strip()]


def is_empty(pg):
    return not page_norm(pg)


def is_short(pg, max_lines=3, max_len=40):
    return len(page_lines(pg)) <= max_lines and len(page_norm(pg)) <= max_len


_CONTENTS_HEADING = re.compile(r'^(?:目[录錄](?:contents)?|contents(?:目[录錄])?)$', re.I)
_CONTENTS_ENTRY = re.compile(r'^(?:\d+[.．]\d+|模块\s*[0-9一二三四五六七八九十]+|第[\d一二三四五六七八九十]+[章篇节節])')
_CONTENTS_PAGE = re.compile(r'(?:^|[\x08.…·．]+\s*)(\d{1,4})$')
_TOC_PREFIX = re.compile(r'^(\d{1,4})\s*(?=[\u3400-\u9fff《“])')
_TOC_LEADER = re.compile(r'[.．…·]{8,}(?:\s*\d{1,4})?\s*$')
_TOC_NUMBERED_LEADER = re.compile(r'[.．…·]{5,}[^。！？]{0,30}\d{1,4}\s*$')
_SPREAD_ENTRY = re.compile(r'(.{2,40}?)(?:\s+|[.．…·]{2,}\s*)([0-9]{1,4})$')
_SPREAD_REFERENCES = re.compile(r'出[处處]|[资資]料[来來]源|sources', re.I)
_SPREAD_CREDITS = re.compile(r'(?:插[图圖]|[图圖]片|[图圖]版)(?:(?:[图圖题題]?注)(?:和|与|與|及))?版[权權]|(?:illustration|photo)credits', re.I)
_SPREAD_CITATION = re.compile(r'\b(?:1[5-9][0-9]{2}|20[0-9]{2})\b|^[\[【][0-9]{1,3}[\]】]')
_SPREAD_CAPTION = re.compile(r'(?:第\s*[0-9]{1,4}\s*[页頁]|扉[页頁]|封面|\bp\.\s*[0-9]{1,4})', re.I)
_BIO_NAME = r'[\u3400-\u9fff]{2,8}(?:[·•][\u3400-\u9fff]{1,8}){0,3}'
_BIO_START = re.compile(rf'({_BIO_NAME})(?:是|曾是|为).{{0,24}}(?:学者|教授|艺术家|作家|编辑|评论家|译者|画家|摄影师)')
_BIO_BYLINE = re.compile(rf'(?:\[.{{1,4}}\]|[〔（].{{1,4}}[〕）])?({_BIO_NAME})[/／](?:著|编著|主编|编|译|审校)')
_PREFACE_BYLINE = re.compile(rf'(?:前言|序言|译序)({_BIO_NAME})')


def _contents_title(text):
    text = ''.join(text.split())
    return _CONTENTS_HEADING.fullmatch(text) or (text[::2] == text[1::2] and _CONTENTS_HEADING.fullmatch(text[::2]))


def _contents_columns(sheet, continuation):
    width, height = sheet.get('w', 0), sheet.get('h', 0)
    if not 0 < width < height or any(sheet.get(k) for k in ('tables', 'ocr', 'non_body', 'layout_review')):
        return
    body = [r for r in sheet.get('lines', ()) if r.get('k') == 'body']
    if not continuation and not any(_contents_title(r['t']) for r in body):
        return
    if not all(isinstance(r.get(key), (int, float)) for r in body for key in ('top', 'x0', 'x1')):
        return
    header, left, right = [], [], []
    for row in body:
        text = row['t'].strip()
        if (_contents_title(text)
                or (row['top'] < height * .10 and re.fullmatch(r'\d{1,4}', text))):
            header.append(row)
        elif len(text) > 64:
            return
        else:
            (left if row['x0'] < width / 2 else right).append(row)
    if not left or not right or max(r['x1'] for r in left) >= min(r['x0'] for r in right):
        return
    for group in (left, right):
        group.sort(key=lambda r: (r['top'], r['x0']))
        if sum(bool(_CONTENTS_ENTRY.match(r['t'].strip())) for r in group) < 3:
            return
        # Each column has its own aligned, ascending series of printed page numbers.
        numbers = [(r['x1'], int(m[1])) for r in group if (m := _CONTENTS_PAGE.search(r['t'].strip()))]
        if len(numbers) < 5:
            return
        positions, values = zip(*numbers)
        if (len(set(values)) < 3 or sorted(values) != list(values)
                or max(positions) - min(positions) > width * .035):
            return
    return header + left + right


def arrange_printed_contents(layouts):
    """Retain separately ordered printed contents; keep the directory out of the prose."""
    next_page = None
    for sheet in layouts:
        ordered = _contents_columns(sheet, next_page is not None and sheet.get('page') == next_page)
        if ordered:
            sheet['lines'] = [dict(r, k='toc') for r in ordered] + [r for r in sheet['lines'] if r.get('k') != 'body']
            sheet['non_body'] = 'printed_toc'
            next_page = sheet['page'] + 1


def _spread_rows(page):
    w, h = page.get('w', 0), page.get('h', 0)
    if (not h or not 1.12 * h <= w <= 1.85 * h
            or any(page.get(k) for k in ('tables', 'non_body', 'layout_review', 'column_order'))
            or (page.get('ocr') or {}).get('status') in ('body', 'review')):
        return ()
    return [row for row in page_lines(page) if row.get('k') in ('body', 'toc')
            and all(isinstance(row.get(k), (int, float)) for k in ('x0', 'x1', 'top', 'bottom'))]


def _spread_lane(row, width):
    if 0 <= row['x0'] < row['x1'] <= width / 2:
        return 0
    if width / 2 <= row['x0'] < row['x1'] <= width:
        return 1
    return None


def _spread_entries(page):
    rows = _spread_rows(page)
    anchors = [row for row in rows if _contents_title(row['t'])]
    if len(anchors) != 1 or (side := _spread_lane(anchors[0], page['w'])) is None:
        return None
    anchor = anchors[0]
    lane = sorted((row for row in rows if _spread_lane(row, page['w']) == side), key=lambda row: row['top'])
    if lane[0] is not anchor:
        return None
    entries = []
    for row in lane[1:]:
        if not (match := _SPREAD_ENTRY.fullmatch(row['t'].strip())):
            return None
        title, number = match[1].strip(), int(match[2])
        if not any(c.isalpha() for c in title) or number <= (entries[-1][1] if entries else 0):
            return None
        entries.append((_norm(title), number))
    if len(entries) >= 4 and len({title for title, _ in entries}) == len(entries):
        return lane, entries


def _native_rows_match(page, text, rows):
    x, _, _, top = page.get_bbox()
    return all(_norm(text.get_text_bounded(x + row['x0'] - 1, top - row['bottom'] - .4,
                                          x + row['x1'] + 1, top - row['top'] + .4)) == _norm(row['t'])
               for row in rows)


def _credited_biographies(layouts, document, number, directory, entries, spread):
    """Verify a terminal half-sheet of separately credited contributor biographies."""
    if number + 1 != len(layouts):
        return None
    tail = layouts[-1]
    rows = page_lines(tail)
    if (abs(tail.get('h', 0) - spread['h']) > 1 or abs(2 * tail.get('w', 0) - spread['w']) > 1
            or any(tail.get(k) for k in ('ocr', 'layout_review', 'column_order', 'tables', 'non_body'))
            or len(rows) < 6 or not all(row.get('k') == 'body' and isinstance(row.get('top'), (int, float))
                                      and isinstance(row.get('bottom'), (int, float)) for row in rows)):
        return None
    names = [match[1] for i, row in enumerate(rows)
             if (i == 0 or (rows[i - 1]['t'].endswith('。')
                            and row['top'] - rows[i - 1]['bottom'] > tail['h'] * .04))
             and (match := _BIO_START.match(_norm(row['t'])))]
    starts = 1 + sum(row['top'] - prior['bottom'] > tail['h'] * .04 for prior, row in zip(rows, rows[1:]))
    if len(set(names)) < 2 or len(names) != starts or not rows[-1]['t'].endswith('。'):
        return None
    preface_credits = {match[1] for title, _ in entries if (match := _PREFACE_BYLINE.fullmatch(title))}
    byline_credits = set()
    for sheet in layouts[:directory]:
        bylines = [(row, match[1]) for row in page_lines(sheet)
                   if (match := _BIO_BYLINE.fullmatch(_norm(row['t']))) and match[1] in names]
        if bylines:
            with closing(document[sheet['page'] - 1]) as page, closing(page.get_textpage()) as text:
                byline_credits.update(name for row, name in bylines if _native_rows_match(page, text, [row]))
    if not byline_credits or not set(names).issubset(preface_credits | byline_credits):
        return None
    with closing(document[len(document) - 1]) as page, closing(page.get_textpage()) as text:
        if _norm(text.get_text_bounded()) != _norm(''.join(row['t'] for row in rows)):
            return None
    return {'page': tail['page'], 'source': 'pdf_native', 'role': 'contributor_biographies', 'names': names}


def _spread_backmatter(layouts, document, directory, entries, sections):
    """Require both final directory entries and their native lane folios and headings."""
    (reference, left), (credits, right) = entries[-2:]
    if (not (_SPREAD_REFERENCES.fullmatch(reference) or BACK_WORDS['references'].fullmatch(reference))
            or not _SPREAD_CREDITS.fullmatch(credits) or right != left + 1 or left % 2):
        return ()
    last = sections[-1]
    number = left // 2 + last['page'] - last['printed_page'] // 2
    if left <= last['printed_page'] or not last['page'] < number <= len(layouts) or len(layouts) - number > 1:
        return ()
    spread = layouts[number - 1]
    body = _spread_rows(spread)
    if len(body) != sum(row['k'] == 'body' for row in page_lines(spread)) or any(
            _spread_lane(row, spread['w']) is None for row in body):
        return ()
    checks, columns = [], []
    for side, label, folio, role in ((0, reference, left, 'references'), (1, credits, right, 'illustration_credits')):
        rows = sorted((row for row in body if _spread_lane(row, spread['w']) == side), key=lambda row: row['top'])
        folios = [row for row in page_lines(spread) if row.get('k') in ('header', 'footer')
                  and _norm(row['t']) == str(folio) and row.get('top', 0) > .8 * spread['h']
                  and _spread_lane(row, spread['w']) == side]
        entry = _SPREAD_CITATION if side == 0 else _SPREAD_CAPTION
        if (len(rows) < 4 or _norm(rows[0]['t']) != label or rows[0]['top'] > .2 * spread['h'] or len(folios) != 1
                or sum(bool(entry.search(row['t'])) for row in rows[1:]) < 3):
            return ()
        checks.extend((rows[0], folios[0]))
        columns.append({'role': role, 'title': rows[0]['t'], 'printed_page': folio})
    with closing(document[number - 1]) as page, closing(page.get_textpage()) as text:
        if not _native_rows_match(page, text, checks):
            return ()
    result = [{'page': number, 'source': 'pdf_native', 'contents_page': directory, 'columns': columns}]
    if biography := _credited_biographies(layouts, document, number, directory, entries, spread):
        result.append(biography)
    return result


def _spread_sections(layouts, source_pdf):
    """Require a native directory lane and a matching run of physical divider spreads."""
    front = layouts[:max(12, len(layouts) // 8)]
    contents = [(page, parsed) for page in front if (parsed := _spread_entries(page))]
    if len(contents) != 1:
        return None
    if any(page.get('page') != index for index, page in enumerate(layouts, 1)):
        return None
    directory, (lane, entries) = contents[0]
    toc_number = directory['page']
    positions = {title: (i, folio) for i, (title, folio) in enumerate(entries)}
    groups = {}
    for page in layouts:
        number = page['page']
        if number <= toc_number or len(rows := _spread_rows(page)) != 1 or len(page_lines(page)) != 1:
            continue
        row = rows[0]
        title, w, h = row['t'].strip(), page['w'], page['h']
        match = positions.get(_norm(title))
        side = _spread_lane(row, w)
        if (match is None or side is None or row['k'] != 'body' or not .21 * h <= row['top'] <= .65 * h
                or row['bottom'] - row['top'] < .025 * h
                or abs((row['x0'] + row['x1']) / 2 - (.25 + side * .5) * w) > .09 * w):
            continue
        index, folio = match
        group = groups.setdefault((number - folio // 2, folio % 2, side), [])
        group.append((index, dict(page=number, title=title, source='pdf_native',
                                  kind='chapter', contents_page=toc_number, printed_page=folio)))
    runs = [group for group in groups.values() if len(group) >= 4 and len(group) * 4 >= len(entries) * 3
            and all(right[0] == left[0] + 1 for left, right in zip(group, group[1:]))]
    if len(runs) != 1:
        return None
    sections = tuple(item for _, item in runs[0])
    import pypdfium2 as pdf
    from pdf_column_verify import PDFIUM_LOCK

    with PDFIUM_LOCK, closing(pdf.PdfDocument(source_pdf)) as document:
        if len(document) != len(layouts):
            return None
        with closing(document[toc_number - 1]) as page, closing(page.get_textpage()) as text:
            if abs(page.get_height() - directory['h']) > 1 or abs(page.get_width() - directory['w']) > 1:
                return None
            if not _native_rows_match(page, text, lane):
                return None
        for section in sections:
            with closing(document[section['page'] - 1]) as page, closing(page.get_textpage()) as text:
                if _norm(text.get_text_bounded()) != _norm(section['title']):
                    return None
        backmatter = _spread_backmatter(layouts, document, toc_number, entries, sections)
    return directory, lane, sections, backmatter


def attest_printed_spread(layouts, source_pdf):
    """Keep directory rows in layout and reserve divider text for section boundaries."""
    stamp = _layout_stamp(source_pdf)
    if not stamp:
        return
    try:
        verified = _spread_sections(layouts, source_pdf)
    except (ImportError, OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError):
        return
    if not verified or _layout_stamp(source_pdf) != stamp:
        return
    directory, lane, sections, backmatter = verified
    for row in lane:
        row['k'] = 'toc'
    directory['printed_spread_contents'] = True
    by_page = {page['page']: page for page in layouts}
    for section in sections:
        by_page[section['page']]['printed_section'] = section
    for evidence in backmatter:
        page = by_page[evidence['page']]
        page['printed_spread_backmatter'] = evidence
        page['non_body'] = 'printed_spread_backmatter'


def _toc_number_page(pg):
    """目录续页：多行短条目，且大部分行以页码结尾；正文页有页码页脚但行不短。"""
    if pg.get('non_body') == 'printed_toc':
        return True
    ls = page_lines(pg)
    if len(ls) < 5:
        return False
    if any(len((ln.get('t') or '')) > 45 for ln in ls):
        return False
    n_num = sum(1 for ln in ls if re.search(r'[0-9]{1,4}\s*$', ln.get('t') or ''))
    t = page_norm(pg)
    if ENTRY.search(t) or CHAPTER.search(t):
        return False
    return n_num >= max(3, int(len(ls) * 0.5))


def _numbered_contents_range(pg):
    """Read ascending printed folios from an explicitly located directory."""
    inline, leading = [], []
    inline_rows = 0
    for row in page_lines(pg):
        if row.get('k') in ('header', 'footer', 'vertical', 'caption'):
            continue
        text = row['t'].strip()
        hits = [_TOC_PREFIX.match(part.strip()) for part in re.split(r'[_＿]+', text)]
        values = [int(match[1]) for match in hits if match]
        if len(values) >= 2:
            inline.extend(values)
            inline_rows += 1
        elif len(text) <= 42 and not re.search(r'[。！？]$', text) and values:
            leading.extend(values)
    for style, numbers in (('inline', inline if inline_rows >= 2 else ()), ('leading', leading)):
        if len(numbers) >= 4 and all(a < b for a, b in zip(numbers, numbers[1:])):
            return style, numbers[0], numbers[-1]
    return None


def _contents_leaders(page):
    columns = {}
    for row in page_lines(page):
        if row.get('k') not in ('header', 'footer', 'vertical', 'caption'):
            columns.setdefault(row.get('col', 0), []).append(row['t'])
    for rows in columns.values():
        if (sum(bool(_TOC_NUMBERED_LEADER.search(t)) for t in rows) >= 3
                or sum(bool(_TOC_LEADER.search(t)) for t in rows) >= max(6, (len(rows) + 1) // 2)):
            return True
    return False


def _body_head(line):
    s = re.sub(r'[\s\u3000]+', '', line or '')
    if not s or len(s) > 40:
        return False
    return bool(re.match(r'^第[一二三四五六七八九十百零〇0-9]{1,4}章', s)
                or re.match(r'^Chapter[0-9]{1,3}', s, re.I)
                or re.match(r'^(姓名|生卒年)[：:]', s)
                or re.match(r'^(来源|生境|分布)[：:]?', s))


def _heading_hit(line, pat):
    s = _norm(line)
    stem = re.split(r'[：:—–]', s, maxsplit=1)[0]
    return bool(pat.fullmatch(s) or (stem != s and pat.fullmatch(stem) and len(s) <= 32))


def _folio_heading(line):
    match = _FOLIO.fullmatch(_norm(line))
    return (match[1] or match[4]) if match else ''


def _unreadable(pg):
    ocr = (pg.get('ocr') or {}).get('status')
    return ocr in _UNREAD_OCR or bool(pg.get('layout_review') or pg.get('column_order') in ('partial', 'unresolved')
                                     or pg.get('picture_dominant') and ocr != 'body')


def _heading_evidence(pg, pattern):
    number = pg.get('page')
    for bookmark in pg.get('bookmarks') or []:
        title = bookmark.get('title') or ''
        if _heading_hit(title, pattern):
            return {'page': number, 'quote': title, 'source': 'pdf_bookmark'}
    if _unreadable(pg):
        return None
    columns = {}
    for row in page_lines(pg):
        if row.get('k') not in ('header', 'footer', 'toc', 'vertical', 'caption'):
            columns.setdefault(row.get('col', 0), []).append(row['t'])
    for heads in columns.values():
        for i, line in enumerate(heads[:3]):
            if not _folio_heading(line) and _heading_hit(line, pattern):
                return {'page': number, 'quote': line, 'source': 'pdf_text'}
            if (pattern is _CONTENTS_HEADING and i + 1 < len(heads) and len(_norm(line)) <= 3
                    and len(_norm(heads[i + 1])) <= 8 and _contents_title(line + heads[i + 1])):
                return {'page': number, 'quote': line + ' ' + heads[i + 1], 'source': 'pdf_text'}
    return None


def is_toc_like(pg):
    return bool(pg.get('non_body') == 'printed_toc' or pg.get('printed_spread_contents') or _heading_evidence(pg, _CONTENTS_HEADING)
                or _contents_leaders(pg))


def _contents_extent(pages):
    count = len(pages)
    first = next((i for i in range(min(count, max(1, int(count * .6)))) if is_toc_like(pages[i])), None)
    if first is None:
        return None, None
    last = first
    previous = _numbered_contents_range(pages[first])
    for i in range(first + 1, count):
        page = pages[i]
        if is_empty(page):
            if i - last >= 3:
                break
            continue
        current = _numbered_contents_range(page)
        continues = bool(previous and current and previous[0] == current[0] and previous[2] < current[1])
        if not (is_toc_like(page) or _toc_number_page(page) or continues):
            break
        last = i
        previous = current
    return first, last


def _contents_evidence(page):
    if evidence := _heading_evidence(page, _CONTENTS_HEADING):
        return evidence
    rows = page_lines(page)
    text = next((r['t'] for r in rows if _CONTENTS_HEADING.fullmatch(_norm(r['t']))), '')
    if not text:
        text = next((r['t'] for r in rows if _contents_title(r['t']) or _TOC_LEADER.search(r['t'])), '')
    return {'page': page['page'], 'quote': text[:100], 'source': 'pdf_text'} if text else _ev(page)


def _contents_shares_sheet(page):
    columns = {}
    for row in page_lines(page):
        if row.get('k') in ('body', 'toc'):
            columns.setdefault(row.get('col', 0), []).append(row['t'])
    contents = {col for col, lines in columns.items() if any(_contents_title(t) for t in lines[:3])}
    return bool(contents and any(sum(len(_norm(t)) >= 28 for t in lines) >= 6
                                 for col, lines in columns.items() if col not in contents))


def page_text_full(pg):
    """页面证据包含页眉，仍排除未经校核的串栏行。"""
    return page_text(pg, include_header=True)


def _ev(pg, n=60):
    t = page_text_full(pg)
    return {'page': pg.get('page'), 'quote': t.strip()[:n], 'source': 'pdf_text'}


def _span(role, name, pages, confidence=0.9, note='', *, status='not_found', evidence=()):
    if not pages:
        return {'role': role, 'name': name, 'status': status, 'spans': [],
                'confidence': None, 'method': 'rule', 'evidence': list(evidence), 'note': note}
    pages = sorted(set(pages))
    spans = []
    start = prev = pages[0]
    for p in pages[1:]:
        if p == prev + 1:
            prev = p
        else:
            spans.append({'from': start, 'to': prev})
            start = prev = p
    spans.append({'from': start, 'to': prev})
    return {'role': role, 'name': name, 'status': 'found', 'spans': spans,
            'confidence': confidence, 'method': 'rule',
            'evidence': list(evidence), 'note': note}


def _toc_role_evidence(pages, pattern):
    for page in pages:
        for row in page_lines(page):
            text = row['t'].strip()
            label = re.split(r'[.．…·]{3,}|\s+\d{1,4}\s*$', text, maxsplit=1)[0]
            if _heading_hit(label, pattern):
                return {'page': page['page'], 'quote': text[:100], 'source': 'printed_toc'}
    return None


def _missing_role(pages, *, toc=(), pattern=None, note=''):
    if pattern and (candidate := _toc_role_evidence(toc, pattern)):
        return {'status': 'needs_review', 'evidence': [candidate],
                'note': '目录列出了这一项，暂未定位到对应的原页。'}
    unreadable = [{'page': page['page'], 'quote': '', 'source': 'pdf_page'} for page in pages if _unreadable(page)]
    if unreadable:
        return {'status': 'unreadable', 'evidence': unreadable[:4],
                'note': '部分页面的文字或版面无法可靠读取，暂不能确认这一项。'}
    unexamined = [{'page': page['page'], 'quote': '', 'source': 'pdf_page'} for page in pages
                  if is_empty(page) and (page.get('ocr') or {}).get('status') != 'blank']
    if unexamined:
        return {'status': 'not_checked', 'evidence': unexamined[:4],
                'note': '部分候选页缺少文字识别或空白页检查记录。'}
    return {'status': 'not_found', 'note': note or '本次在可读页面中未定位到这一项。'}


def _continued_role(page, role):
    pattern = BACK_WORDS[role]
    lines = page.get('lines') or []
    if any(pattern.fullmatch(_folio_heading(row.get('t') or '')) for row in lines[:3]):
        return True
    if role == 'index':
        # Entry shapes establish the page's function without publishing the
        # possibly interleaved reading order of the underlying columns.
        return sum(bool(_INDEX_ENTRY.fullmatch(row.get('t', '').strip())) for row in lines) >= 4
    return False


def _explicit_section_end(pages, start, latest):
    """A printed end marker can close the last named back section."""
    for i in range(start, latest):
        page = pages[i]
        if _unreadable(page) or is_empty(page):
            return None
        trailing = [row['t'] for row in page_lines(page) if not _norm(row['t']).isdigit()][-4:]
        if any(_BOOK_END.fullmatch(_norm(text)) for text in trailing):
            return i
    return None


def _chapter_after_preface(pages, preface, outline):
    titles = set()
    for item in outline or ():
        title = _norm(_folio_heading(item.get('篇')) or item.get('篇'))
        if title and not _heading_hit(title, FRONT_WORDS) and not any(_heading_hit(title, p) for p in BACK_WORDS.values()):
            titles.add(title)
    if not titles:
        return None
    pattern = re.compile('|'.join(re.escape(title) for title in sorted(titles)))
    return next((i for i in range(preface + 1, min(len(pages), preface + 49)) if _heading_evidence(pages[i], pattern)), None)


def _picture_with_readable_intro(page):
    if not page.get('picture_dominant') or page.get('layout_review') or page.get('ocr'):
        return False
    rows = [row['t'] for row in page_lines(page) if row.get('k') == 'body']
    return (any(_heading_hit(text, _BODY_ENTRY) for text in rows)
            and sum(len(re.findall(r'[\u3400-\u9fff]', text)) for text in rows) >= 36)


def _title_key(text):
    return ''.join(c.lower() for c in unicodedata.normalize('NFKC', text or '') if c.isalnum())


def _front_title(page, titles, *, first=False):
    ocr = (page.get('ocr') or {}).get('status')
    if page.get('layout_review') or page.get('column_order') in ('partial', 'unresolved') or ocr in ('failed', 'unavailable'):
        return None
    rows = [r for r in page_lines(page) if r.get('k') not in ('header', 'footer', 'toc', 'vertical', 'caption')]
    if not 1 <= len(rows) <= 7:
        return None
    for start in range(min(3, len(rows))):
        for count in range(1, min(3, len(rows) - start) + 1):
            group = rows[start:start + count]
            if any(r.get('ocr_score', 1) < .9 for r in group):
                continue
            target = _title_key(''.join(r['t'] for r in group))
            # Imported metadata sometimes has a minor trailing variation. Require a
            # long shared prefix and three prominent printed title lines for it.
            large = all(isinstance(r.get('bottom'), (int, float)) and isinstance(r.get('top'), (int, float))
                        and r['bottom'] - r['top'] >= .048 * page.get('h', 0) for r in group)
            approximate = first and start == 0 and count == 3 and large and any(
                len(title) >= 14 and len(title) == len(target) and title[:-2] == target[:-2] for title in titles)
            if target not in titles and not approximate:
                continue
            credits = any(re.search(r'出版社$|[著編编譯译]$', _norm(r['t'])) for r in rows[start + count:])
            evidence = {'page': page['page'], 'quote': ' '.join(r['t'] for r in group),
                        'source': 'ocr' if ocr in ('review', 'body') else 'pdf_text'}
            return evidence, credits, large, count, approximate
    return None


def _colour_title_page(source_pdf):
    """A compact raster check distinguishes decorated first sheets from bare inner title pages."""
    if not source_pdf:
        return False
    try:
        import pypdfium2 as pdf
        from pdf_column_verify import PDFIUM_LOCK
        with PDFIUM_LOCK, closing(pdf.PdfDocument(source_pdf)) as document:
            with closing(document[0]) as page, closing(page.render(scale=80 / max(page.get_size()))) as bitmap:
                with bitmap.to_pil().convert('RGB') as image:
                    count = sum(max(rgb) - min(rgb) >= 34 for rgb in image.getdata())
                    return count >= image.width * image.height * .26
    except (ImportError, OSError, RuntimeError, ValueError, IndexError):
        return False


def _heading_hierarchy(title):
    if _MODULE_HEAD.match(title):
        return 'module', 1
    if section := _SECTION_HEAD.match(title):
        return 'section', 1 + len(re.findall(r'[.．]', section['path']))
    if re.match(r'^第[\d一二三四五六七八九十百零〇]+节', _norm(title)):
        return 'section', 2
    if _LEADING_CHAPTER.match(_norm(title)):
        return 'chapter', 1
    return 'heading', 1


def _printed_module_count(pages):
    numbered = []
    for page in pages:
        rows = [row for row in page_lines(page) if row.get('k') not in ('header', 'footer', 'vertical', 'caption')]
        for row in rows:
            if match := _MODULE_HEAD.match(row['t'].strip()):
                numbered.append(int(match[1]))
    if len(numbered) >= 3 and numbered[0] == 1 and all(b == a + 1 or b == 1 for a, b in zip(numbered, numbered[1:])):
        return len(numbered)
    return 0


def _layout_stamp(path):
    try:
        stat = os.stat(path)
        return (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)
    except (OSError, TypeError):
        return ()


@lru_cache(maxsize=64)
def _verify_dividers(source_pdf, pdf_stamp, layout_path, layout_stamp):
    with open(layout_path, encoding='utf-8') as source:
        pages = [json.loads(line) for line in source if line.strip()]
    if spread := _spread_sections(pages, source_pdf):
        if _layout_stamp(source_pdf) == pdf_stamp and _layout_stamp(layout_path) == layout_stamp:
            return spread[2]
        return ()
    first, end = _contents_extent(pages)
    if first is None:
        return ()
    toc = {_norm(r['t'].strip('\x08 ')) for page in pages[first:end + 1] for r in page_lines(page)}
    candidates = []
    for page in pages[end + 1:]:
        if (page.get('ocr') or {}).get('status') not in _UNREAD_OCR or page.get('tables') or page.get('layout_review'):
            continue
        rows = page_lines(page)
        if len(rows) != 1 or rows[0].get('k') != 'body':
            continue
        row = rows[0]
        title = _norm(row['t'])
        w, h = page.get('w', 0), page.get('h', 0)
        if not title or title not in toc or not _DIVIDER.fullmatch(title) or not (0 < w < h):
            continue
        x0, x1, top, bottom = (row.get(k) for k in ('x0', 'x1', 'top', 'bottom'))
        if (all(isinstance(value, (int, float)) for value in (x0, x1, top, bottom))
                and .21 * h <= top <= .65 * h and bottom - top >= .03 * h
                and abs((x0 + x1) / 2 - w / 2) <= .09 * w):
            candidates.append((page['page'], title))
    if not candidates:
        return ()
    import pypdfium2 as pdf
    from pdf_column_verify import PDFIUM_LOCK
    verified = []
    with PDFIUM_LOCK, closing(pdf.PdfDocument(source_pdf)) as document:
        for number, title in candidates:
            if not 1 <= number <= len(document):
                continue
            with closing(document[number - 1]) as page, closing(page.get_textpage()) as text:
                if _norm(text.get_text_bounded()) == title:
                    verified.append({'page': number, 'title': title, 'source': 'pdf_native'})
    if _layout_stamp(source_pdf) != pdf_stamp or _layout_stamp(layout_path) != layout_stamp:
        return ()
    return tuple(verified)


def cached_verified_dividers(source_pdf, layout_path):
    pdf_stamp, layout_stamp = _layout_stamp(source_pdf), _layout_stamp(layout_path)
    if not pdf_stamp or not layout_stamp:
        return ()
    try:
        return _verify_dividers(source_pdf, pdf_stamp, layout_path, layout_stamp)
    except (ImportError, OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError):
        return ()


def _copyright_evidence(page):
    if marker := _heading_evidence(page, _COPYRIGHT):
        return marker
    if _unreadable(page):
        return None
    lines = [(line['t'], _norm(line['t'])) for line in page_lines(page)]
    isbn = next((raw for raw, text in lines if re.search(r'ISBN(?:[-:：]?\d){10,13}X?', text, re.I)), '')
    cip = next((raw for raw, text in lines if '图书在版编目' in text or re.search(r'CIP数据核字.{0,30}号', text, re.I)), '')
    imprint = [raw for raw, text in lines if text.startswith(_IMPRINT_LABELS)]
    embedded_labels = {label for _, text in lines for label in _IMPRINT_LABELS if re.search(label + r'[│｜|：:]', text)}
    explicit_cip = any(_CIP_HEADING.fullmatch(text) for _, text in lines)
    if explicit_cip or (isbn and (cip or len(imprint) >= 2)) or len(imprint) >= 4 or len(embedded_labels) >= 2 and len(lines) <= 15:
        quote = ' '.join(t for t in (cip, isbn, *imprint[:2]) if t)
        return {'page': page['page'], 'quote': (quote or ' '.join(raw for raw, _ in lines[:6]))[:150], 'source': 'pdf_text'}


def classify_pages(pages, book='', outline=None, *, source_format=None, source_pdf=None, verified_dividers=()):
    """纯函数：给页面列表，返回结构记录。便于用假页面做测试。"""
    n = len(pages)
    rec = {'schema_version': PAGE_ROLES_VERSION, 'book': book, 'page_count': n,
           'roles': [], 'headings': [], 'stats': {}}
    if not n:
        non_pdf = str(source_format or '').lower() in ('docx', 'docx/txt', 'txt', 'md')
        for role, name in ROLES:
            rec['roles'].append(_span(role, name, [], status='not_applicable' if non_pdf else 'not_checked',
                                      note='来源文件没有可用的 PDF 页码。' if non_pdf else '暂缺 PDF 逐页检查记录。'))
        return rec

    texts = [page_norm(p) for p in pages]
    empty = [is_empty(p) for p in pages]
    unreadable = [_unreadable(p) for p in pages]

    # 版权页
    copyright = {i: evidence for i, page in enumerate(pages) if (evidence := _copyright_evidence(page))}
    copyright_pages = list(copyright)

    toc_start, toc_end = _contents_extent(pages)

    toc_pages = list(range(toc_start, toc_end + 1)) if toc_start is not None else []
    toc_set = set(toc_pages)
    section_pages = {item['page'] for item in verified_dividers if item.get('kind') == 'chapter'}
    chapter_pages = []
    for i, page in enumerate(pages):
        if page['page'] in section_pages:
            chapter_pages.append(i)
            continue
        if i in toc_set or unreadable[i]:
            continue
        heads = [r['t'] for r in page_lines(page) if r.get('k') not in ('header', 'footer', 'toc')]
        if any(len(label := _norm(h)) <= 48 and not _folio_heading(h) and _LEADING_CHAPTER.match(label)
               for h in heads[:2]):
            chapter_pages.append(i)

    # 前言可以排在目录前后。匹配独立标题或书签，正文里的词语不作章节证据。
    pre_start = None
    pre_limit = min(chapter_pages[0] if chapter_pages else n, max(20, (toc_end or 0) + 11), n)
    for i in range(pre_limit):
        if i not in toc_pages and _heading_evidence(pages[i], FRONT_WORDS):
            pre_start = i
            break

    # 正文起点：目录之后，找章标题/条目字段；找不到再退到长正文页
    front_copyright = [i for i in copyright_pages if toc_start is not None and i < toc_start] \
        or [i for i in copyright_pages if i < (pre_start or 0)]
    search_from = 0
    for x in (toc_end, pre_start, max(front_copyright) if front_copyright else None):
        if x is not None:
            search_from = max(search_from, x + 1)

    body_start = None
    # 前言在目录之前：目录之后就是正文（总论/章前图版都算）
    preface_after_toc = (toc_start is not None and pre_start is not None and pre_start > toc_end)
    if toc_end is not None and not preface_after_toc:
        for i in range(toc_end + 1, n):
            if (not empty[i] and i not in copyright_pages
                    and (not unreadable[i] or _picture_with_readable_intro(pages[i]))):
                body_start = i
                break
    elif preface_after_toc and (after := _chapter_after_preface(pages, pre_start, outline)) is not None:
        body_start = next((i for i in chapter_pages if search_from <= i < after), after)
    elif preface_after_toc and (after := next((i for i in chapter_pages if i > pre_start
                                               and pages[i]['page'] in section_pages), None)) is not None:
        body_start = after
    else:
        for i in range(search_from, n):
            if empty[i] or unreadable[i] or i in copyright_pages:
                continue
            # 章标题/条目字段必须在页首几行，正文里提到“第一章”不算
            heads = [(ln.get('t') or '').strip() for ln in page_lines(pages[i])[:6]]
            if any(_body_head(h) for h in heads):
                body_start = i
                break
    if body_start is None:
        for i in range(search_from, n):
            if empty[i] or unreadable[i] or i in copyright_pages:
                continue
            ls = page_lines(pages[i])
            if len(ls) >= 4 and sum(len(ln['t']) for ln in ls) / len(ls) >= 18:
                body_start = i
                break
    if body_start is None:
        body_start = next((i for i in range(search_from, n) if not empty[i] and not unreadable[i]
                           and i not in copyright_pages and i not in toc_pages and not is_short(pages[i])), None)

    # 卷首题名/题献：正文前 1-2 页若是短题名，归回正文
    if body_start and body_start - 1 not in copyright_pages and body_start - 1 not in toc_pages and not empty[body_start - 1] and is_short(pages[body_start - 1]):
        prev = texts[body_start - 1]
        if prev and not _heading_evidence(pages[body_start - 1], FRONT_WORDS) and '目录' not in prev:
            body_start -= 1
    if body_start is not None and body_start >= 2 and texts[body_start - 1].startswith('献给') and is_short(pages[body_start - 2]):
        body_start -= 2

    body_end = n - 1
    while body_end > (body_start or 0) and empty[body_end]:
        body_end -= 1
    tail_cp = [i for i in copyright_pages if body_start is not None and i > body_start + 5]
    if tail_cp:
        body_end = min(body_end, min(tail_cp) - 1)

    # 前言结束：目录在它后面就停在目录前，否则停在正文前
    pre_end = None
    if pre_start is not None:
        pre_end = body_start - 1 if body_start is not None else pre_start
        if toc_start is not None and toc_start > pre_start:
            pre_end = min(pre_end, toc_start if _contents_shares_sheet(pages[toc_start]) else toc_start - 1)
        while pre_end is not None and pre_end > pre_start and empty[pre_end]:
            pre_end -= 1

    # 目录中的名称、正文内的提及和页眉都不能单独定位附属页的起点。
    matter_end = body_end
    scan_from = (body_start + 1) if body_start is not None else 0
    searched_back = [i for i in range(scan_from, matter_end + 1) if i not in toc_pages and i not in copyright_pages]
    back_evidence = {role: {} for role in BACK_WORDS}
    for i in searched_back:
        proof = pages[i].get('printed_spread_backmatter') or {}
        reference = next((lane for lane in proof.get('columns', ()) if lane.get('role') == 'references'), None)
        if reference:
            back_evidence['references'][i] = {'page': proof['page'], 'quote': reference['title'], 'source': proof['source']}
        for role, pattern in BACK_WORDS.items():
            if evidence := _heading_evidence(pages[i], pattern):
                back_evidence[role][i] = evidence
    section_starts = sorted({i for matches in back_evidence.values() for i in matches})
    tail_without_headings = (body_start + matter_end) // 2 if body_start is not None else 0
    body_boundary = max((i for i in chapter_pages if i <= matter_end), default=tail_without_headings)
    if (first_back := next((i for i in section_starts if i > body_boundary), None)) is not None:
        body_end = min(body_end, first_back - 1)
    back_pages = {role: set() for role in BACK_WORDS}
    section_boundaries = sorted(set(section_starts).union(chapter_pages))
    for role, matches in back_evidence.items():
        for i in matches:
            back_pages[role].add(i)
            boundary = next((j for j in section_boundaries if j > i), matter_end + 1)
            if boundary == matter_end + 1 and (end := _explicit_section_end(pages, i, boundary)) is not None:
                boundary = end + 1
                back_pages[role].update(range(i + 1, boundary))
                continue
            for j in range(i + 1, boundary):
                if j in toc_pages or j in copyright_pages:
                    break
                if _continued_role(pages[j], role) or (boundary <= matter_end and not unreadable[j] and not empty[j]):
                    back_pages[role].add(j)

    # 只在卷首查找封面/书名页。题名文字只能定位候选，不能证明它是封面。
    front_end = min([n, 12, *(i for i in (toc_start, pre_start, chapter_pages[0] if chapter_pages else None) if i is not None)])
    cover_evidence = next((ev for page in pages[:front_end] if (ev := _heading_evidence(page, _COVER))), None)
    title_evidence = None
    title_guess = None
    target_title = _norm(book)
    bare_title = re.sub(r'[（(](?:上|中|下|全|第[一二三四五六七八九十\d]+)[册卷][）)]$', '', target_title)
    titles = {_title_key(target_title), _title_key(bare_title)} - {''}
    for i, page in enumerate(pages[:front_end]):
        if i in copyright_pages or (cover_evidence and page['page'] == cover_evidence['page']):
            continue
        if title_evidence := _heading_evidence(page, _TITLE_PAGE):
            break
        candidate = _front_title(page, titles, first=i == 0)
        if not candidate:
            continue
        evidence, credits, large, lines, approximate = candidate
        if i == 0 and credits and large and lines >= 2 and _colour_title_page(source_pdf):
            cover_evidence = evidence
            continue
        if credits or (i > 0 and lines >= 2 and not approximate and len(page_lines(page)) == lines):
            title_evidence = evidence
            break
        if not title_guess:
            title_guess = evidence

    # 标题层级：优先用 outline；没有 outline 用 Chapter 行
    headings = []
    if outline:
        for r in outline:
            nm = r.get('篇') or ''
            if not nm:
                continue
            page = _find_heading_page(pages, nm, body_start or 0, toc_set=toc_set)
            kind, level = _heading_hierarchy(nm)
            headings.append({'level': level, 'kind': kind, 'title': nm, 'page': page,
                             'seg': r.get('首锚点') or '',
                             'confidence': 0.9 if page else 0.4})
    elif body_start is not None:
        for i in range(body_start, body_end + 1):
            m = CHAPTER_EN.search(texts[i]) or CHAPTER.search(texts[i])
            if m:
                headings.append({'level': 1, 'kind': 'chapter', 'title': m.group(0).strip(),
                                 'page': pages[i]['page'], 'seg': '',
                                 'confidence': 0.8})
    for divider in verified_dividers:
        title, number = divider['title'], divider['page']
        heading = next((h for h in headings if _norm(h['title']) == _norm(title) and h['page'] in (None, number)), None)
        if heading is None:
            following = next((i for i, h in enumerate(headings) if h['page'] is not None and h['page'] > number), len(headings))
            heading = {'title': title, 'seg': ''}
            headings.insert(following, heading)
        heading.update(level=1, kind=divider.get('kind', 'part'), page=number, confidence=1.0, source=divider['source'])
    if verified_dividers:
        rec['verified_dividers'] = [dict(divider) for divider in verified_dividers]

    # 组装
    def add(role, name, idxs, conf, **details):
        r = _span(role, name, [pages[i]['page'] for i in idxs], conf, **details)
        if r['status'] == 'found' and not r['evidence']:
            r['evidence'] = [e for e in (_ev(pages[i]) for i in idxs[:2]) if e.get('quote')]
        rec['roles'].append(r)

    indices = {p['page']: i for i, p in enumerate(pages)}
    cover_limit = min([front_end, *(i for i in copyright_pages if i < front_end),
                       *([indices[title_evidence['page']]] if title_evidence else [])])
    front_pages = pages[:front_end]
    toc_sheets = [pages[i] for i in toc_pages]
    if cover_evidence:
        add('cover', '封面', [indices[cover_evidence['page']]], 0.9, evidence=[cover_evidence])
    elif title_guess:
        add('cover', '封面', [], None, status='needs_review', evidence=[title_guess],
            note='卷首找到题名页候选，暂不能确认页面用途。')
    else:
        cover_note = '原 PDF 从版权页开始，未定位到独立封面页。' if 0 in copyright_pages else ''
        add('cover', '封面', [], None, **_missing_role(pages[:cover_limit], note=cover_note))
    lead_and_tail = pages[:12] + pages[max(12, n - 12):]
    add('copyright', '版权页', copyright_pages, 0.95,
        **({'evidence': list(copyright.values())[:4]} if copyright_pages else _missing_role(lead_and_tail)))
    if title_evidence:
        add('title_page', '书名页', [indices[title_evidence['page']]], 0.9, evidence=[title_evidence])
    elif title_guess:
        add('title_page', '书名页', [], None, status='needs_review', evidence=[title_guess],
            note='卷首找到题名文字，暂不能确认是否为独立书名页。')
    else:
        add('title_page', '书名页', [], None, **_missing_role(pages[:cover_limit]))
    add('toc', '目录', toc_pages, 0.9,
        **({'evidence': [_contents_evidence(pages[toc_start])]} if toc_pages else _missing_role(pages[:min(n, 24)])))
    pre_pages = list(range(pre_start, max(pre_start, pre_end) + 1)) if pre_start is not None else []
    add('preface', '前言', pre_pages, 0.8,
        **({} if pre_pages else _missing_role(pages[:max(pre_limit, front_end)], toc=toc_sheets, pattern=FRONT_WORDS)))
    body_pages = list(range(body_start, body_end + 1)) if body_start is not None else []
    add('body', '正文内容', body_pages, 0.85, **({} if body_pages else _missing_role(pages)))
    hp = sorted({h['page'] for h in headings if h.get('page')})
    heading_state = ({'note': '按原页标题定位。'} if hp else _missing_role(pages))
    rh = _span('headings', '标题层级', hp, 0.8, **heading_state)
    rh['heading_total'] = len(headings)
    if headings and rh['status'] == 'found':
        rh['evidence'] = [{'page': h['page'], 'quote': (_folio_heading(h['title']) or h['title'])[:60], 'source': h.get('source', 'pdf_text')}
                          for h in headings if h.get('page')][:2]
    rec['roles'].append(rh)
    claimed = set().union(*back_pages.values())
    uncertain_back = [pages[i] for i in range(max(scan_from, body_boundary), n)
                      if i not in claimed and i not in toc_set and i not in copyright]
    for k in ('postscript', 'appendix', 'references', 'index', 'errata'):
        name = dict(ROLES)[k]
        if back_pages[k]:
            add(k, name, sorted(back_pages[k]), 0.9, evidence=list(back_evidence[k].values())[:4])
            continue
        add(k, name, [], None, **_missing_role(uncertain_back, toc=toc_sheets, pattern=BACK_WORDS[k]))

    rec['headings'] = headings
    found = sum(1 for r in rec['roles'] if r['status'] == 'found')
    printed_modules = _printed_module_count(toc_sheets)
    rec['stats'] = {'roles': len(rec['roles']), 'found': found,
                    'body_from': pages[body_start]['page'] if body_pages else None,
                    'body_to': pages[body_end]['page'] if body_pages else None,
                    'headings': len(headings),
                    'module_count': printed_modules or sum(h['kind'] == 'module' and h['page'] is not None for h in headings),
                    'numbered_section_count': sum(h['kind'] == 'section' for h in headings)}
    return rec


def _find_heading_page(pages, name, body_start, *, toc_set=None):
    target = _norm(_folio_heading(name) or name)
    if not target:
        return None
    tail = re.sub(r'^第[一二三四五六七八九十百零〇0-9]{1,4}章', '', target)
    pattern = re.compile('|'.join(re.escape(text) for text in (target, tail) if text))
    return next((page['page'] for i, page in enumerate(pages) if i >= body_start
                 and (i not in toc_set if toc_set is not None else not is_toc_like(page))
                 and _heading_evidence(page, pattern)), None)


def load_layout(code):
    bk = {}
    p = os.path.join(P.OUT, code, 'book.json')
    if os.path.exists(p):
        with open(p, encoding='utf-8') as source:
            bk = json.load(source)
    name = bk.get('book') or ''
    lp = os.path.join(P.RAW, name + '.layout.jsonl')
    if not os.path.exists(lp):
        return [], bk
    with open(lp, encoding='utf-8') as source:
        pages = [json.loads(line) for line in source if line.strip()]
    return pages, bk


def load_outline(code):
    p = os.path.join(P.OUT, code, 'outline.jsonl')
    if not os.path.exists(p):
        return []
    with open(p, encoding='utf-8') as source:
        return [json.loads(line) for line in source if line.strip()]


def _recheck_contents_layout(pages, source_pdf):
    """Recover directory evidence when an old OCR pass replaced the printed leaders."""
    if not source_pdf:
        return pages
    candidates = {page['page'] for page in pages[:80] if (page.get('ocr') or {}).get('status') == 'body'
                  and len(page_lines(page)) >= 6}
    if not candidates:
        return pages
    try:
        import atlas
        from pdfplumber.utils.exceptions import PdfminerException
    except ImportError:
        return pages
    try:
        original = {page['page']: page for page in atlas.layout_pdf(source_pdf, page_numbers=candidates)
                    if is_toc_like(page)}
    except (OSError, ValueError, RuntimeError, PdfminerException):
        return pages
    return [original.get(page['page'], page) for page in pages]


def build(code, *, source_format=None, source_pdf=None):
    pages, bk = load_layout(code)
    outline = load_outline(code)
    if not pages:
        rec = classify_pages([], bk.get('book') or '', outline, source_format=source_format)
        rec['code'] = code
        rec['source_format'] = source_format or ''
        return rec
    layout_path = os.path.join(P.RAW, (bk.get('book') or '') + '.layout.jsonl')
    dividers = tuple(page['printed_section'] for page in pages if page.get('printed_section'))
    if not dividers and any((page.get('ocr') or {}).get('status') in _UNREAD_OCR for page in pages):
        dividers = cached_verified_dividers(source_pdf, layout_path)
    rec = classify_pages(_recheck_contents_layout(pages, source_pdf), bk.get('book') or '', outline,
                         source_pdf=source_pdf, verified_dividers=dividers)
    rec['code'] = code
    rec['source_format'] = 'pdf'
    return rec


def write(rec):
    d = os.path.join(P.OUT, rec['code'])
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, 'page_roles.json')
    tmp = p + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as fp:
        json.dump(rec, fp, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    return p


def main(argv):
    codes = []
    for a in argv[1:]:
        if a == '--all':
            codes = sorted([d for d in os.listdir(P.OUT)
                            if os.path.isdir(os.path.join(P.OUT, d)) and re.match(r'^[A-Z][A-Z0-9]{0,3}$', d)])
        elif a.startswith('-'):
            print('unknown option', a)
            return 2
        else:
            codes.append(a)
    if not codes:
        print(__doc__)
        return 2
    for c in codes:
        rec = build(c)
        p = write(rec)
        print('%s %-30s 结构 %d/%d 正文 %s-%s 标题 %d -> %s'
              % (c, rec['book'][:28], rec['stats'].get('found', 0), 12,
                 rec['stats'].get('body_from'), rec['stats'].get('body_to'),
                 rec['stats'].get('headings', 0), p))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
