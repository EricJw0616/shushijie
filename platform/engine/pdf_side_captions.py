"""Separate a photograph's caption from the single prose stream wrapped around it."""
import json
import os
import re
import unicodedata
from functools import lru_cache

_MARK = re.compile(r'△|图为|画像|供图|[／/]摄|资料图片')
_PRINTED_FOLIO = re.compile(r'^([0-9]{1,4})([▏｜|].+)$')


def side_caption_candidate(sheet):
    """Cheap prefilter which also accepts old rows with caption and prose joined."""
    if not isinstance(sheet, dict):
        return False
    width, height = sheet.get('w'), sheet.get('h')
    if not (isinstance(width, (int, float)) and isinstance(height, (int, float)) and 0 < width < height) or sheet.get('tables') or sheet.get('ocr'):
        return False
    lines = [r for r in sheet.get('lines') or () if isinstance(r, dict) and isinstance(r.get('t'), str)
             and all(isinstance(r.get(k), (int, float)) for k in ('x0', 'x1', 'top'))]
    for line in lines:
        if not _MARK.search(line['t']):
            continue
        top = line.get('top')
        if sum(1 for r in lines if r.get('k') == 'body' and top - 85 <= r.get('top', -1000) <= top + 9
               and width * .13 <= r.get('x1', 0) - r.get('x0', 0) <= width * .53
               and len(r.get('t', '').strip()) >= 6) >= 2:
            return True
    return False


def _caption_under(box, rows, width, height):
    left, top, right, bottom = box
    span = right - left
    if not width * .15 < span < width * .70 or bottom - top < height * .055:
        return ()
    if abs((left + right) / 2 - width / 2) < width * .07:
        return ()
    # Only short lines just below the actual raster, entirely on its side.
    under = sorted((r for r in rows if bottom - 3 <= r['top'] <= bottom + 38
                    and left - 6 <= r['x0'] and r['x1'] <= right + 6), key=lambda r: r['top'])
    if not under or under[0]['top'] > bottom + 16:
        return ()
    group = [under[0]]
    for line in under[1:]:
        previous = group[-1]
        size = line['bottom'] - line['top']
        if not -1 <= line['top'] - previous['bottom'] <= size * 1.05:
            break
        # An offset triangle can make the first caption box taller than
        # its continuation even though both lines use the same body font.
        if (abs(size - (previous['bottom'] - previous['top'])) > 2
                and not (previous['t'].startswith('△') and abs(line['x0'] - previous['x0']) <= 12)):
            break
        group.append(line)
    if not any(_MARK.search(r['t']) for r in group):
        return ()
    other = [r for r in rows if r['top'] >= top - 5 and r['top'] <= group[-1]['bottom'] + 3
             and len(r['t']) >= 6 and (r['x1'] < min(l['x0'] for l in group) - 6
                                        or r['x0'] > max(l['x1'] for l in group) + 6)]
    if len(other) < 2 or not any(abs(r['top'] - c['top']) <= 12 for r in other for c in group):
        return ()
    return tuple(group)


def _exact_line(row, native, height):
    from pdf_column_verify import _verify
    result = _verify([row], native, height)
    if result and result[1]:
        return True
    # Some running heads paint the folio after the book title, even though
    # the number is visibly to its left. The whole running head is preserved.
    match = _PRINTED_FOLIO.fullmatch(''.join(row['t'].split()))
    if match and row['top'] < height * .09:
        left, right = row['x0'] - 1, row['x1'] + 1
        low, high = height - row['bottom'] - 1, height - row['top'] + 2
        physical = ''.join(native.get_text_bounded(left, low, right, high).split())
        return physical == match[2] + match[1]
    return False


def side_caption_flow(sheet, page, native):
    """Require the original image, native glyphs, and a single remaining prose stream."""
    from pypdfium2 import raw
    if not side_caption_candidate(sheet) or page.get_rotation():
        return
    width, height = sheet['w'], sheet['h']
    if any(abs(x - y) > .25 for x, y in zip(page.get_mediabox(), (0, 0, width, height))):
        return
    original = [row for row in sheet['lines'] if row.get('k') in ('body', 'caption')]
    rows = []
    for row in original:
        parts = row.get('_gutter_parts') or ()
        # A caption can share its baseline with a body line. The two pieces
        # must reproduce the archived glyphs and each is checked again by PDFium.
        if (parts and ''.join(''.join(p['t'].split()) for p in parts) == ''.join(row['t'].split())):
            rows.extend(dict(part, k=row['k'], col=row.get('col', 0)) for part in parts)
        else:
            rows.append(row)
    groups = []
    seen = set()
    for image in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=1):
        x0, y0, x1, y1 = image.get_bounds()
        group = _caption_under((x0, height - y1, x1, height - y0), rows, width, height)
        ids = {id(row) for row in group}
        if group and not ids.intersection(seen):
            groups.append(group)
            seen.update(ids)
    if not groups:
        return
    if any(not _exact_line(r, native, height) for r in rows if r.get('k') == 'body' or id(r) in seen):
        return
    body = sorted((r for r in rows if id(r) not in seen and r.get('k') == 'body'), key=lambda r: r['top'])
    if len(body) < 3 or any(b['top'] < a['bottom'] - 1 for a, b in zip(body, body[1:])):
        return
    bands = []
    for index, line in enumerate(body):
        previous = body[index - 1]
        size = line['bottom'] - line['top']
        # A flow widens again immediately below an illustration. Narrow to
        # full-width is a line continuation, even though its left margin moves.
        gap = line['top'] - previous['bottom']
        indent = line['x0'] - previous['x0']
        if (not bands or gap > max(12, size * 1.55) or
                (.85 * size <= indent <= 3 * size and re.search(r'[。！？：”」]$', previous['t']))):
            bands.append([])
        bands[-1].append(line)
    captions = tuple(r for group in groups for r in group)
    return dict(native_flow=True, full_coverage=True, exact_body=True, table_count=0, paired_figures=False,
                sections={}, footnotes=(), captions=captions, prose_bands=(), covered_lines=len(body),
                total_lines=len(body), archive_lines=tuple(r['t'] for r in original),
                line_bands=tuple(tuple(group) for group in bands),
                bands=tuple(tuple(r['t'] for r in group) for group in bands),
                side_caption_groups=tuple(groups))


def _normalized(text):
    return ''.join(unicodedata.normalize('NFKC', text).split())


def _seams(proof, page, following=None):
    """Bind each caption to the two printed line fragments surrounding an old join."""
    body = [line for group in proof['line_bands'] for line in group]
    for group in proof['side_caption_groups']:
        caption = ''.join(row['t'] for row in group)
        bounds = (min(r['x0'] for r in group), group[0]['top'], max(r['x1'] for r in group), group[-1]['bottom'])
        for start in range(len(group)):
            for end in range(start + 1, len(group) + 1):
                text = _normalized(''.join(r['t'] for r in group[start:end])).lstrip('△')
                if len(text) < 4:
                    continue
                adjacent = [(left, right) for left, right in zip(body, body[1:])
                            if group[0]['top'] - 32 <= right['top'] <= group[-1]['bottom'] + 34]
                if following and group[0]['top'] - 18 <= body[-1]['top'] <= group[-1]['bottom'] + 6:
                    adjacent.append((body[-1], following))
                for prev, after in adjacent:
                    left, right = _normalized(prev['t'])[-6:], _normalized(after['t'])[:6]
                    if min(len(left), len(right)) >= 4:
                        yield left, text, right, (page, caption, bounds)


def _stamp(path):
    info = os.stat(path)
    return info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_ino


@lru_cache(maxsize=12)
def _archive_seams(pdf_path, layout_path, pdf_stamp, layout_stamp):
    from contextlib import closing
    import atlas
    import pypdfium2 as pdfium
    from pdf_column_verify import PDFIUM_LOCK
    candidates = set()
    first_lines = {}
    with open(layout_path, encoding='utf-8') as stream:
        for line in stream:
            if not line.strip():
                continue
            sheet = json.loads(line)
            if not isinstance(sheet, dict) or type(sheet.get('page')) is not int:
                continue
            number = sheet['page']
            if side_caption_candidate(sheet):
                candidates.add(number)
            if number - 1 in candidates:
                first = next((r for r in sheet.get('lines', ()) if isinstance(r, dict) and r.get('k') == 'body'
                              and isinstance(r.get('t'), str)), None)
                if first and all(isinstance(first.get(k), (int, float)) for k in ('x0', 'x1', 'top')):
                    first_lines[number] = (dict(first, bottom=first.get('bottom', first['top'] + 13)), sheet['h'])
    if not candidates:
        return ()
    layouts = atlas.layout_pdf(pdf_path, page_numbers=candidates)
    result = []
    with PDFIUM_LOCK, closing(pdfium.PdfDocument(pdf_path)) as document:
        for sheet in layouts:
            number = sheet['page']
            with closing(document[number - 1]) as page, closing(page.get_textpage()) as text:
                proof = side_caption_flow(sheet, page, text)
            if proof:
                following = None
                last = proof['line_bands'][-1][-1]
                if number < len(document) and number + 1 in first_lines and any(
                        group[0]['top'] - 18 <= last['top'] <= group[-1]['bottom'] + 6
                        for group in proof['side_caption_groups']):
                    first, height = first_lines[number + 1]
                    with closing(document[number]) as peer, closing(peer.get_textpage()) as text:
                        if _exact_line(first, text, height):
                            following = first
                result.extend(_seams(proof, number, following))
    if pdf_stamp == _stamp(pdf_path) and layout_stamp == _stamp(layout_path):
        return tuple(result)
    return ()


def repair_side_caption_rows(pdf_path, layout_path, rows):
    """Remove proven inline captions, even in old paragraphs spanning PDF pages."""
    if not rows or not pdf_path or not layout_path:
        return rows
    from pdfplumber.utils.exceptions import PdfminerException
    from wash import HAN
    try:
        seams = _archive_seams(pdf_path, layout_path, _stamp(pdf_path), _stamp(layout_path))
    except (ImportError, OSError, ValueError, RuntimeError, PdfminerException):
        return rows
    if not seams:
        return rows
    repairs = {}
    for left, caption, right, info in seams:
        for form in (caption, '△' + caption):
            repairs.setdefault(left + form + right, set()).add((len(left), len(form), info))
    output = []
    for row in rows:
        if (not row.get('文本') or any(row.get(k) for k in ('source_review', 'source_review_invalidations',
                    'source_layout_suspect', 'column_review_status', 'source_structure_suspect', 'source_ocr_status'))):
            output.append(row)
            continue
        text = row['文本']
        norm = _normalized(text)
        edits = set()
        for seam, witnesses in repairs.items():
            if len(witnesses) != 1 or seam not in norm:
                continue
            left, length, info = next(iter(witnesses))
            if row.get('source_page') and row['source_page'] != info[0]:
                continue
            if norm.count(seam) == 1:
                lo = norm.index(seam) + left
                edits.add((lo, lo + length, info))
        if not edits:
            output.append(row)
            continue
        positions = [i for i, ch in enumerate(text) for _ in _normalized(ch)]
        if ''.join(_normalized(ch) for ch in text) != norm:
            output.append(row)
            continue
        ordered = sorted(edits)
        if any(a[1] > b[0] for a, b in zip(ordered, ordered[1:])):
            output.append(row)
            continue
        for lo, hi, _ in reversed(ordered):
            text = text[:positions[lo]] + text[positions[hi - 1] + 1:]
        captions = dict.fromkeys(info for _, _, info in ordered)
        metadata = [{'page': n, 'text': label, 'bounds': box} for n, label, box in captions]
        output.append(dict(row, 文本=text, 字数=len(HAN.findall(text)), source_caption_corrections=metadata))
    return output
