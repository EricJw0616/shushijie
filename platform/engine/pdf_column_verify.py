"""Prove ordered local PDF text bands against a second native text engine."""
from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import closing
import math
import os
import re
from threading import Lock


PDFIUM_LOCK = Lock()
_BAD_GLYPH = re.compile(r'\(cid:\d+\)|\ufffd|[\ue000-\uf8ff\x00-\x08\x0b\x0c\x0e-\x1f]')
_ROW_ALIGNMENT = 4
_SPAN_ALIGNMENT = 2.5
_MIN_PAIRED_LINES = 4
_MAX_BODY_LINES = 500
_OTHER_LAYOUTS = ('non_body', 'layout_review', 'picture_dominant', 'ocr')
_SENTENCE_END = re.compile(r'[。！？!?]+[”’」』）】]*')
_NUMBERED_HEADING = re.compile(r'^\d{1,3}[A-Za-z]?(?:[.．]\d{1,3}){1,5}\s+\S')


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _body(sheet, width, height):
    result = []
    for line in sheet.get('lines') or []:
        if not isinstance(line, dict) or line.get('k') != 'body':
            continue
        text = line.get('t')
        if not isinstance(text, str) or not text.strip():
            continue
        left, right, top = (line.get(key) for key in ('x0', 'x1', 'top'))
        if (not all(_finite(v) for v in (left, right, top))
                or not (0 <= left < right <= width and 0 <= top < height)):
            return ()
        # Printed marginal folios are separate from prose. Keep numbers inside
        # the body verbatim, including a line consisting solely of a number.
        if len(text.strip()) <= 4 and (left >= width * .90 or right <= width * .10):
            continue
        result.append(line)
    return result


def gutter(lines, width):
    """Locate a repeated gutter between same-height prose; allow unequal columns."""
    prose = sorted((line for line in lines if len(line['t'].strip()) >= 8
                    and line['x1'] - line['x0'] >= width * .11), key=lambda line: line['top'])
    margins = []
    for index, line in enumerate(prose):
        for peer_index in range(index + 1, len(prose)):
            peer = prose[peer_index]
            if peer['top'] - line['top'] > _ROW_ALIGNMENT:
                break
            left, right = sorted((line, peer), key=lambda item: item['x0'])
            start, end = left['x1'], right['x0']
            if width * .022 <= end - start <= width * .36 and width * .28 <= (start + end) / 2 <= width * .72:
                margins.append((start + 1, end - 1, round(line['top'] / _ROW_ALIGNMENT)))
    if len(margins) < _MIN_PAIRED_LINES:
        return None
    center = width / 2
    candidates = {center, *((left + right) / 2 for left, right, _ in margins)}
    middle = max(candidates, key=lambda x: (len({row for left, right, row in margins if left <= x <= right}),
                                            -abs(x - center), -x))
    return middle if len({row for left, right, row in margins if left <= middle <= right}) >= _MIN_PAIRED_LINES else None


def interleaved_runs(page):
    """Find repeated cross-column joins in the native row sequence."""
    width = page.get('w', 0)
    height = page.get('h')
    if page.get('column_order') or not (_finite(width) and _finite(height) and 0 < width < height):
        return
    lines = [line for line in page.get('lines') or [] if isinstance(line, dict)
             and line.get('k') == 'body' and isinstance(line.get('t'), str)]
    if not all(_finite(line.get(key)) for line in lines for key in ('x0', 'x1', 'top')):
        return
    rows = []
    for line in lines:
        text = ''.join(line['t'].split())
        # Ignore marginal folios and vertical tab letters.
        if len(text) > 4 or (line['x0'] < width * .90 and line['x1'] > width * .10):
            rows.append((line, text))

    def row_pair(left, right):
        return (left.get('col', 0) == right.get('col', 0)
                and abs(left['top'] - right['top']) <= 3 and right['x0'] - left['x1'] >= width * .025)

    # Separate columns and ordinary lines cannot make the same-baseline jumps.
    if sum(row_pair(left, right) and min(len(first), len(second)) >= 10
           for (left, first), (right, second) in zip(rows, rows[1:])) < _MIN_PAIRED_LINES:
        return
    middle = gutter(lines, width)
    if middle is None:
        return
    boxes = [t['bounds'] for t in page.get('tables') or [] if isinstance(t, dict)
             and isinstance(t.get('bounds'), (list, tuple)) and len(t['bounds']) == 4
             and all(isinstance(n, (float, int)) for n in t['bounds'])]
    sides, joins, chunks, crossed_text = [], [], [], []
    offset = long_pairs = 0
    previous = None
    previous_text = ''
    for line, text in rows:
        x0, x1, top = (line.get(k) for k in ('x0', 'x1', 'top'))
        side = 'left' if x1 < middle else 'right' if x0 > middle else ''
        in_table = any(y0 <= top <= y1 and x0 < right and x1 > left for left, y0, right, y1 in boxes)
        if in_table:
            side = ''
        if previous is not None and sides[-1] == 'left' and side == 'right' and row_pair(previous, line):
            joins.append(offset)
            if min(len(previous_text), len(text)) >= 6:
                crossed_text.append(previous_text[-6:] + text[:6])
            long_pairs += int(min(len(text), len(previous_text)) >= 10)
        # In old row-order text the right side can also flow into the start
        # of the next row on the left. A wide unsplit line still starts there.
        if (previous is not None and previous.get('col', 0) == line.get('col', 0)
                and not in_table and sides[-1] == 'right' and x0 < middle
                and 3 < top - previous['top'] <= 26 and len(previous_text) >= 8 and len(text) >= 4
                and previous_text[-1] not in '。！？；：'):
            joins.append(offset)
            crossed_text.append(previous_text[-6:] + text[:4])
        chunks.append(text)
        offset += len(text)
        sides.append(side)
        previous, previous_text = line, text
    if long_pairs >= _MIN_PAIRED_LINES:
        columns = tuple(''.join(t if s == side else '|' if not s else '' for s, t in zip(sides, chunks))
                        for side in ('left', 'right'))
        return ''.join(chunks), columns, joins, [s for s in crossed_text if not any(s in col for col in columns)]


def _regions(lines, tables, middle):
    spanning, ordinary = [], []
    for line in lines:
        left, right, top = line['x0'], line['x1'], line['top']
        if any(left < x1 and right > x0 and y0 - 8 <= top <= y1 + 5
               for x0, y0, x1, y1 in tables):
            continue
        (spanning if left < middle < right else ordinary).append(line)
    span_tops = sorted({line['top'] for line in spanning})
    boundaries = sorted(set(span_tops).union(y for _, y0, _, y1 in tables for y in (y0, y1)))
    sides = defaultdict(lambda: ([], []))
    for line in ordinary:
        left, top = line['x0'], line['top']
        # A same-height short item beside a spanning line could be a label or
        # annotation. Leave the region at this baseline intact for comparison.
        n = bisect_left(span_tops, top - _SPAN_ALIGNMENT)
        if n < len(span_tops) and span_tops[n] <= top + _SPAN_ALIGNMENT:
            continue
        sides[bisect_left(boundaries, top)][int(left >= middle)].append(line)
    return boundaries, spanning, sides


def _verify(lines, text_page, height):
    lines = tuple(sorted(lines, key=lambda line: (line['top'], line['x0'])))
    texts = tuple(line['t'] for line in lines)
    if any(_BAD_GLYPH.search(text) for text in texts):
        return None
    left = min(line['x0'] for line in lines) - 1
    right = max(line['x1'] for line in lines) + 1
    bottom = height - max(line.get('bottom', line['top'] + 13) for line in lines) - 1
    top = height - min(line['top'] for line in lines) + 2
    source = ''.join(text_page.get_text_bounded(left, bottom, right, top).split())
    wanted = ''.join(''.join(texts).split())
    # Do not casefold or normalize punctuation/digits. No failed line may be
    # dropped out of the middle of a verified multi-line block.
    if not wanted:
        return None
    if wanted in source:
        return lines, source == wanted

    # PDF content streams can paint headings after their body. The full band
    # must still contain exactly the same glyphs, and each line must match in
    # its own disjoint rectangle before using the geometric reading order.
    if Counter(source) != Counter(wanted):
        return None
    previous_bottom = -math.inf
    for line in lines:
        line_top = line['top'] - 2
        line_bottom = line.get('bottom', line['top'] + 13) + 1
        if line_top <= previous_bottom:
            return None
        source_line = text_page.get_text_bounded(line['x0'] - 1, height - line_bottom,
                                                 line['x1'] + 1, height - line_top)
        if ''.join(source_line.split()) != ''.join(line['t'].split()):
            return None
        previous_bottom = line_bottom
    return lines, True


def _paired_region(left, right, width):
    if min(len(left), len(right)) < _MIN_PAIRED_LINES:
        return False
    gap = min(line['x0'] for line in right) - max(line['x1'] for line in left)
    aligned = {round(line['top'] / _ROW_ALIGNMENT) for line in left
               if any(abs(line['top'] - peer['top']) <= _ROW_ALIGNMENT for peer in right)}
    return gap >= width * .022 and len(aligned) >= _MIN_PAIRED_LINES


def _candidate(sheet):
    if any(sheet.get(key) for key in _OTHER_LAYOUTS):
        return None
    width, height = sheet.get('w'), sheet.get('h')
    if not (_finite(width) and _finite(height) and 0 < width < height):
        return None
    lines = _body(sheet, width, height)
    if not 2 * _MIN_PAIRED_LINES <= len(lines) <= _MAX_BODY_LINES:
        return None
    middle = gutter(lines, width)
    if middle is None:
        return None
    tables = []
    for table in sheet.get('tables') or []:
        bounds = table.get('bounds') if isinstance(table, dict) else None
        if (not isinstance(bounds, (tuple, list)) or len(bounds) != 4 or not all(map(_finite, bounds))
                or not (bounds[0] < bounds[2] and bounds[1] < bounds[3])):
            return None
        tables.append(bounds)

    regions = _regions(lines, tables, middle)
    if not any(_paired_region(left, right, width) for left, right in regions[2].values()):
        return None
    return lines, tables, regions


def _isolated_prose(sheet, spanning, tables, page, text_page):
    """Prove a complete wide paragraph on a page with other unresolved regions."""
    from pypdfium2 import PdfiumError, raw

    width, height = sheet['w'], sheet['h']
    wide = {id(line) for line in spanning if line['x1'] - line['x0'] >= width * .60}
    if len(wide) < 2:
        return ()
    lines = sheet['lines']
    if any(not isinstance(line, dict) or not all(_finite(line.get(key)) for key in ('top', 'bottom'))
           for line in lines):
        return ()
    lines = sorted(lines, key=lambda line: line['top'])
    obstacles = list(tables)
    try:
        # Include top-level form bounds as well as paths and raster images.
        for obj in page.get_objects(max_depth=1):
            if obj.type != raw.FPDF_PAGEOBJ_TEXT:
                x0, y0, x1, y1 = obj.get_bounds()
                obstacles.append((x0, height - y1, x1, height - y0))
    except PdfiumError:
        return ()
    paragraphs = []
    for group in zip(lines, lines[1:], lines[2:]):
        first, second, last = group
        if id(first) not in wide or id(second) not in wide or last.get('k') != 'body':
            continue
        if not (.02 * width <= first['x0'] - second['x0'] <= .07 * width and
                abs(first['x1'] - second['x1']) <= width * .03 and
                abs(last['x0'] - second['x0']) <= 3 and last['x1'] < second['x1'] - width * .10 and
                re.search(_SENTENCE_END.pattern + '$', last['t'])):
            continue
        if not all(0 < following['top'] - line['bottom'] <= line['bottom'] - line['top']
                   for line, following in zip(group, group[1:])):
            continue
        left, top = min(line['x0'] for line in group) - 1, first['top'] - 2
        right, bottom = max(line['x1'] for line in group) + 1, last['bottom'] + 1
        members = {id(line) for line in group}
        if any(id(line) not in members and line['top'] < bottom and line['bottom'] > top for line in lines):
            continue
        if any(x0 < right and x1 > left and y0 < bottom and y1 > top for x0, y0, x1, y1 in obstacles):
            continue
        proof = _verify(group, text_page, height)
        if proof and proof[1]:
            paragraphs.append(proof[0])
    return tuple(paragraphs)


def _prove(sheet, candidate, page, text_page):
    width, height = sheet['w'], sheet['h']
    if any(abs(a - b) > 1 for a, b in zip((width, height), page.get_size())):
        return None
    if any(abs(value) > 1 for value in page.get_bbox()[:2]):
        return None
    lines, tables, (boundaries, spanning, regions) = candidate
    bands, paired = [], False
    for region, (left, right) in regions.items():
        both = bool(left and right)
        if both and not _paired_region(left, right, width):
            continue
        for side, group in enumerate((left, right)):
            if group and (proof := _verify(group, text_page, height)):
                bands.append(((region, side, 0), *proof))
                paired |= both
    if not paired:
        return None
    for line in spanning:
        if proof := _verify([line], text_page, height):
            bands.append(((bisect_left(boundaries, line['top']), 2, line['x0']), *proof))

    bands.sort(key=lambda item: item[0])
    covered = sum(len(group) for _, group, _ in bands)
    exact_body = covered == len(lines) and all(exact for _, _, exact in bands)
    prose = () if exact_body or any(_complete_lines(group) for _, group, _ in bands) else (
        _isolated_prose(sheet, spanning, tables, page, text_page))
    return {'bands': tuple(tuple(line['t'] for line in group) for _, group, _ in bands),
            'line_bands': tuple(group for _, group, _ in bands), 'covered_lines': covered,
            'total_lines': len(lines), 'table_count': len(tables),
            'exact_body': exact_body, 'full_coverage': not tables and exact_body, 'prose_bands': prose}


def _stamp(path):
    stat = os.stat(path)
    return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino


def _check(path, candidates, stamp):
    if not candidates:
        return {}
    import pypdfium2 as pdfium

    result = {}
    try:
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(path)) as document:
            for number, (sheet, candidate) in candidates.items():
                if not 1 <= number <= len(document):
                    continue
                try:
                    with closing(document[number - 1]) as page, closing(page.get_textpage()) as text_page:
                        if proof := _prove(sheet, candidate, page, text_page):
                            result[number] = proof
                except pdfium.PdfiumError:
                    continue
    except pdfium.PdfiumError:
        return {}
    return result if _stamp(path) == stamp else {}


def _candidates(layouts):
    return {sheet['page']: (sheet, candidate) for sheet in layouts if (candidate := _candidate(sheet))}


def verify_pages(path, page_numbers):
    """Check a stored source against its original physical PDF pages."""
    import atlas
    from pdfplumber.utils.exceptions import PdfminerException

    selected = {page for page in page_numbers if type(page) is int and page > 0}
    if not selected:
        return {}
    before = _stamp(path)
    try:
        layouts = atlas.layout_pdf(path, page_numbers=selected)
    except PdfminerException:
        return {}
    return _check(path, _candidates(sheet for sheet in layouts if sheet['page'] in selected), before)


def _complete_lines(group):
    """Retain only full sentences where the layout does not prove a whole band."""
    spans, pieces = [], []
    position = 0
    for line in group:
        text = line['t'].strip()
        spans.append((position, position + len(text), line))
        pieces.append(text)
        position += len(text)
    text = ''.join(pieces)
    endings = [match.end() for match in _SENTENCE_END.finditer(text)]
    if not endings:
        return ()
    start = 0 if _NUMBERED_HEADING.match(text) else endings[0]
    if len(text[start:endings[-1]].strip()) < 16:
        return ()
    end = endings[-1]
    return tuple(dict(line, t=text[max(start, left):min(end, right)])
                 for left, right, line in spans if start < right and end > left)


def _figure_lines(sheet, artwork, page, text_page):
    from atlas import _FIGURE_CAPTION
    from pypdfium2 import raw

    width, height = sheet['w'], sheet['h']
    if any(abs(a - b) > 1 for a, b in zip((width, height), page.get_size())):
        return None
    if any(abs(value) > 1 for value in page.get_bbox()[:2]):
        return None
    boxes = []
    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_PATH], max_depth=1):
        x0, y0, x1, y1 = obj.get_bounds()
        boxes.append((x0, height - y1, x1, height - y0))
    lines = _body(sheet, width, height)

    def exact(group):
        proof = _verify(group, text_page, height)
        return bool(proof and proof[1])

    roles, splits = {}, {}
    captions = [(line, None, None) for line in lines if _FIGURE_CAPTION.match(line['t'])]
    captions.extend((line['_figure_parts'][1], line, line['_figure_parts'][0])
                    for line in lines if line.get('_figure_parts'))
    for caption, joined, prose in captions:
        center = (caption['x0'] + caption['x1']) / 2
        matching = [box for box in artwork if -2 <= caption['top'] - box[3] <= 25
                    and abs(center - (box[0] + box[2]) / 2) <= max(10, (box[2] - box[0]) * .20)
                    and any(max(abs(a - b) for a, b in zip(box, peer)) <= 2 for peer in boxes)]
        if not matching or not exact([caption]) or (joined is not None and not exact([prose])):
            continue
        x0, y0, x1, _ = max(matching, key=lambda box: (box[2] - box[0]) * (box[3] - box[1]))
        margin = min(15, (x1 - x0) * .15)
        band = [line for line in lines if line is not joined and line is not caption
                and y0 - 16 <= line['top'] <= caption['top']]
        if prose is not None:
            band.append(prose)
        labels = [line for line in band if x0 - margin <= line['x0'] < line['x1'] <= x1 + margin]
        if any((line in labels or x0 <= (line['x0'] + line['x1']) / 2 <= x1) and
               (len(line['t']) > 18 or re.search(r'[，,。；;！？!?]', line['t'])) for line in band):
            # Boxed diagrams can contain prose, such as a multi-column worksheet.
            continue
        sides = ([line for line in band if line['x1'] <= x0 - margin],
                 [line for line in band if line['x0'] >= x1 + margin])
        if any(sum(line['x1'] - line['x0'] >= .20 * width for line in side) >= 3
               and not exact(side) for side in sides):
            continue
        roles[id(caption)] = 'caption'
        for line in labels:
            roles[id(line)] = 'caption' if exact([line]) else 'column_pending'
        if joined is not None:
            splits[id(joined)] = (prose, caption)
    return [dict(part, k=roles.get(id(part), part['k'])) for line in sheet['lines']
            for part in splits.get(id(line), (line,))] if roles else None


def _apply_figure_roles(path, layouts):
    picked = [(sheet, artwork) for sheet in layouts if (artwork := sheet.pop('_artwork', None))
              and not any(sheet.get(key) for key in _OTHER_LAYOUTS)]
    try:
        if not picked:
            return
        import pypdfium2 as pdfium
        revision = _stamp(path)
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(path)) as pdf:
            changes = []
            for sheet, artwork in picked:
                with closing(pdf[sheet['page'] - 1]) as page, closing(page.get_textpage()) as text_page:
                    changes.append((sheet, _figure_lines(sheet, artwork, page, text_page)))
        if _stamp(path) == revision:
            for sheet, lines in changes:
                if lines is not None:
                    sheet['lines'] = lines
    except (ImportError, OSError, ValueError, RuntimeError):
        return
    finally:
        for sheet in layouts:
            for line in sheet['lines']:
                line.pop('_figure_parts', None)


def apply_reading_order(path, layouts):
    """Publish only supported body bands before a PDF's text is consumed downstream."""
    _apply_figure_roles(path, layouts)
    candidates = _candidates(layouts)
    proofs = {}
    try:
        if candidates:
            proofs = _check(path, candidates, _stamp(path))
    except (ImportError, OSError, RuntimeError, ValueError):
        pass
    for sheet in layouts:
        number = sheet['page']
        figure_pending = any(line['k'] == 'column_pending' for line in sheet['lines'])
        if number not in candidates and (any(sheet.get(key) for key in _OTHER_LAYOUTS)
                                         or not interleaved_runs(sheet)):
            if figure_pending and not sheet.get('column_order'):
                sheet['column_order'] = 'partial'
            continue
        proof = proofs.get(number)
        complete = bool(proof and proof['exact_body'])
        bands = proof['line_bands'] if proof else ()
        available = [dict(line, col=index, column_verified=True)
                     for index, group in enumerate(bands)
                     for line in (group if complete else _complete_lines(group))]
        if not available and proof:
            available = [dict(line, col=index, column_verified=True)
                         for index, group in enumerate(proof['prose_bands']) for line in group]
        used = {id(line) for group in bands for line in group} if complete else set()
        # Keep the original native extraction, including unresolved text, for
        # page comparison. The normal text pipeline reads only body lines.
        remainder = [dict(line, k='column_pending') if line['k'] == 'body' else line
                     for line in sheet['lines'] if id(line) not in used]
        sheet['lines'] = available + remainder
        sheet['column_order'] = 'verified' if complete and not figure_pending else 'partial' if available else 'unresolved'
