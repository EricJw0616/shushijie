"""Verify physical PDF paragraphs independently of an unresolved chapter outline."""
from contextlib import closing
from functools import lru_cache
import json
import os
import re

from pdf_column_verify import PDFIUM_LOCK


_HAN = re.compile(r'[\u3400-\u9fff\uf900-\ufaff]')
_UNREADABLE = re.compile(r'\(cid:\d+\)|[\ufffd\u25a1\ue000-\uf8ff]')
_SENTENCE = re.compile(r'[。！？!?]')
_AUXILIARY = re.compile(
    r'^(?:封面|扉页|版权页|目录|序|序言|自序|前言|前记|译序|导读|后记|出版说明|出处|注释|参考文献|'
    r'征引书目|引用资料|插图图注和版权|图片出处|作者简介|作者小传|译者简介|索引|勘误|谢辞|致谢)$'
)
_NON_BODY_ROLES = {'cover', 'copyright', 'title_page', 'toc', 'preface', 'postscript',
                   'appendix', 'references', 'index', 'errata'}
_LOCALIZED_STRUCTURE_ERRORS = ('目录残留段', '异常短篇', '章节过度集中', '破损正文段',
                              '遗漏标题', '人物归属待核对段', '章号顺序异常', '重复篇名')


def eligible(book):
    audit = book.get('结构审计') or {}
    return (book.get('结构模式') == 'flat' and book.get('篇数') == 0
            and audit.get('结构待复核') and audit.get('受影响篇序') == [0]
            and not any(audit.get(key) for key in _LOCALIZED_STRUCTURE_ERRORS))


def _stamp(path):
    try:
        stat = os.stat(path)
    except (OSError, TypeError):
        return ()
    return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino


def _compact(text):
    return ''.join(text.split())


def _candidate_pages(layout):
    from pages import classify_pages

    roles = classify_pages(layout, source_format='pdf')['roles']
    available, excluded = set(), set()
    for role in roles:
        if role.get('status') != 'found':
            continue
        kind = role['role']
        if kind != 'body' and kind not in _NON_BODY_ROLES:
            continue
        into = available if kind == 'body' else excluded
        for span in role.get('spans') or []:
            into.update(range(span['from'], span['to'] + 1))
    late_auxiliary = None
    for sheet in layout:
        first_lines = {}
        for row in sheet.get('lines') or []:
            if row.get('k') == 'body' and row.get('t'):
                first_lines.setdefault(row.get('col', 0), _compact(row['t']))
        if any(_AUXILIARY.fullmatch(line) for line in first_lines.values()):
            excluded.add(sheet['page'])
            if sheet['page'] > len(layout) * .85:
                late_auxiliary = sheet['page'] if late_auxiliary is None else min(late_auxiliary, sheet['page'])

    return {number for number in available - excluded if late_auxiliary is None or number < late_auxiliary}


def _running_headers(layout):
    appearances, text_positions = {}, {}
    for sheet in layout:
        w, h = sheet.get('w'), sheet.get('h')
        if not w or not h:
            continue
        for line in sheet.get('lines') or []:
            if line.get('k') != 'body':
                continue
            top, left, right = (line.get(key) for key in ('top', 'x0', 'x1'))
            if not all(type(value) in (int, float) for value in (top, left, right)) or top > .12 * h:
                continue
            title = _compact(line.get('t') or '')
            if 3 <= len(title) <= 40 and not _SENTENCE.search(title):
                position = (title, round(top / h * 100), round((left + right) / w * 50))
                appearances.setdefault(position, set()).add(sheet['page'])
                text_positions.setdefault(position[:2], set()).add(sheet['page'])
    return {key for key, numbers in appearances.items()
            if len(numbers) >= 3 or (key[1] < 10 and len(text_positions[key[:2]]) >= 2)}


def _physical_page_matches(page, sheet):
    width, height = page.get_size()
    bounds = (0, 0, width, height)
    return (not page.get_rotation() and all(abs(a - b) <= .3 for a, b in zip(page.get_mediabox(), bounds))
            and all(abs(a - b) <= .3 for a, b in zip(page.get_cropbox(), bounds))
            and abs(width - sheet.get('w', 0)) <= .3 and abs(height - sheet.get('h', 0)) <= .3)


def _separate_columns(lines):
    bounds = {}
    for line in lines:
        if line.get('k') != 'body' or not line.get('t'):
            continue
        left, right = line.get('x0'), line.get('x1')
        if not all(type(value) in (int, float) for value in (left, right)):
            return False
        column = line.get('col', 0)
        low, high = bounds.setdefault(column, (left, right))
        bounds[column] = min(left, low), max(right, high)
    ordered_bounds = sorted(bounds.values())
    return all(left[1] <= right[0] for left, right in zip(ordered_bounds, ordered_bounds[1:]))


def _heading_key(text, box, width, height):
    left, top, right, _ = box
    return text, round(top / height * 100), round((left + right) / width * 50)


def _box(line, width, height):
    bounds = tuple(line.get(key) for key in ('x0', 'top', 'x1', 'bottom'))
    left, top, right, bottom = bounds
    if (all(type(value) in (int, float) for value in bounds)
            and 0 <= left < right <= width and 0 <= top < bottom <= height):
        return bounds
    return ()


def _proven_bands(page, native, sheet, headings):
    """Keep consecutive body lines, using the original page to confirm each exact line."""
    width, height = page.get_size()
    lines = sheet.get('lines') or []
    if not _separate_columns(lines):
        return ()
    runs, current = [], []
    previous_column, previous_top = None, None
    for line in lines:
        text = _compact(line.get('t') or '')
        column, top = line.get('col', 0), line.get('top')
        if current and (column != previous_column or top is None or top < previous_top):
            runs.append(''.join(current))
            current = []
        matched = False
        if line.get('k') == 'body' and text and not _UNREADABLE.search(text):
            if bounds := _box(line, width, height):
                left, top, right, bottom = bounds
                original = native.get_text_bounded(left - .45, height - bottom - .45,
                                                   right + .45, height - top + .45)
                matched = _heading_key(text, bounds, width, height) not in headings and _compact(original) == text
        if matched:
            current.append(text)
            previous_column, previous_top = column, top
        elif current:
            runs.append(''.join(current))
            current = []
    if current:
        runs.append(''.join(current))
    return tuple(runs)


def _ambiguous_ocr_columns(lines, width):
    if len({line.get('col', 0) for line in lines}) > 1:
        return not _separate_columns(lines)
    left = [line['top'] for line in lines if line['x1'] <= width * .51 and line['x1'] - line['x0'] >= width * .15]
    right = [line['top'] for line in lines if line['x0'] >= width * .49 and line['x1'] - line['x0'] >= width * .15]
    return len(left) >= 2 and len(right) >= 2 and max(min(left), min(right)) <= min(max(left), max(right))


def _ocr_bands(sheet, headings, fingerprint):
    """Retain OCR recognition only inside distinct, high-confidence physical line runs."""
    ocr = sheet.get('ocr') or {}
    if not fingerprint or ocr.get('status') != 'body' or ocr.get('source_fingerprint') != fingerprint:
        return (), frozenset()
    width, height = sheet['w'], sheet['h']
    lines = sheet.get('lines') or []
    body = [line for line in lines if line.get('k') == 'body' and _box(line, width, height)]
    if _ambiguous_ocr_columns(body, width):
        return (), frozenset()
    proof, run, recurring_headers = [], [], set()
    previous = None
    for line in lines:
        text = _compact(line.get('t') or '')
        bounds = _box(line, width, height)
        confidence = line.get('ocr_score')
        confident = (line.get('k') == 'body' and bounds and type(confidence) in (int, float) and confidence >= .90
                     and not _UNREADABLE.search(text) and len(text) >= 4)
        header = confident and _heading_key(text, bounds, width, height) in headings
        if header:
            recurring_headers.add(text)
        accept = confident and not header
        continues = True
        if accept and previous:
            col, prior_left, prior_top, prior_bottom = previous
            left, top, _, bottom = bounds
            lead = top - prior_top
            overlaps = top < prior_bottom - max(2, (prior_bottom - prior_top) * .15)
            separated = (lead > height * .18
                         or (lead > 3 * (bottom - top) and abs(left - prior_left) > width * .08))
            continues = col == line.get('col', 0) and not overlaps and not separated
        if not accept or not continues:
            if len(set(run)) >= 2:
                proof.append(tuple(run))
            run, previous = [], None
        if accept:
            run.append(text)
            previous = (line.get('col', 0), bounds[0], bounds[1], bounds[3])
    if len(set(run)) >= 2:
        proof.append(tuple(run))
    return tuple(proof), frozenset(recurring_headers)


def _confirmed_ocr_span(text, bands):
    hits = 0
    crosses_line = False
    for lines in bands:
        source = ''.join(lines)
        start = source.find(text)
        if start < 0:
            continue
        hits += source.count(text)
        offset = 0
        for line in lines[:-1]:
            offset += len(line)
            crosses_line |= start < offset < start + len(text)
    return hits == 1 and crosses_line


@lru_cache(maxsize=6)
def _proven_pages(pdf, pdf_stamp, layout_path, layout_stamp):
    try:
        import pypdfium2
        with open(layout_path, encoding='utf-8') as handle:
            layout = [json.loads(line) for line in handle if line.strip()]
        body = _candidate_pages(layout)
        headings = _running_headers(layout)
        fingerprint = ''
        if any((sheet.get('ocr') or {}).get('source_fingerprint') for sheet in layout):
            from pdf_ocr import source_fingerprint
            fingerprint = source_fingerprint(pdf)
        proofs = {}
        with PDFIUM_LOCK, closing(pypdfium2.PdfDocument(pdf)) as document:
            for sheet in layout:
                number = sheet['page']
                if (number not in body or not 1 <= number <= len(document)
                        or any(sheet.get(key) for key in ('tables', 'non_body', 'layout_review'))
                        or sheet.get('column_order') in ('partial', 'unresolved')):
                    continue
                with closing(document[number - 1]) as page:
                    if not _physical_page_matches(page, sheet):
                        continue
                    if sheet.get('ocr'):
                        bands, header = _ocr_bands(sheet, headings, fingerprint)
                        if bands:
                            proofs[number] = ('ocr', bands, header)
                    elif not sheet.get('picture_dominant'):
                        with closing(page.get_textpage()) as native:
                            if bands := _proven_bands(page, native, sheet, headings):
                                proofs[number] = ('pdf_native_page', bands, ())
        return proofs if _stamp(pdf) == pdf_stamp and _stamp(layout_path) == layout_stamp else {}
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError):
        return {}


def _without_running_header(text, headings):
    compact = _compact(text)
    heading = max((value for value in headings if compact.startswith(value)), default='', key=len)
    if not heading:
        return text
    consumed = 0
    for index, char in enumerate(text):
        if not char.isspace():
            consumed += 1
            if consumed == len(heading):
                return text[index + 1:].lstrip()
    return text


def project(rows, book, pdf, layout_path):
    if not eligible(book):
        return rows
    pdf_stamp, layout_stamp = _stamp(pdf), _stamp(layout_path)
    if not pdf_stamp or not layout_stamp:
        return rows
    proofs = _proven_pages(pdf, pdf_stamp, layout_path, layout_stamp)
    if not proofs:
        return rows
    result = []
    for row in rows:
        page = row.get('source_page')
        evidence = proofs.get(page) if type(page) is int else None
        text = row.get('文本') or ''
        compact = _compact(text)
        eligible_row = (evidence and row.get('source_structure_suspect') and row.get('篇序') == 0 and row.get('id')
                        and not any(row.get(key) for key in ('source_layout_suspect', 'source_issue', 'source_kind'))
                        and not _UNREADABLE.search(compact) and len(_HAN.findall(compact)) >= 24 and _SENTENCE.search(compact))
        if eligible_row:
            method, bands, headings = evidence
            if method == 'ocr':
                text = _without_running_header(text, headings)
                compact = _compact(text)
                verified = (row.get('source_method') == 'ocr' and row.get('source_ocr_status') == 'body'
                            and len(_HAN.findall(compact)) >= 24 and _SENTENCE.search(compact)
                            and _confirmed_ocr_span(compact, bands))
            else:
                verified = (not row.get('source_method') and not row.get('source_ocr_status')
                            and sum(band.count(compact) for band in bands) == 1)
            if verified:
                row = dict(row, 篇='正文', source_kind='body', source_chapter_unresolved=True, source_method=method)
                if text != row['文本']:
                    row.update(文本=text, 字数=len(_HAN.findall(compact)))
                row.pop('source_structure_suspect', None)
        result.append(row)
    return result
