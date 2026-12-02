"""Prove ordered local PDF text bands against a second native text engine."""
from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import closing
import math
import os
import re
from statistics import median
from threading import Lock


COLUMN_ORDER_VERSION = 3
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


def gutter(lines, width, *, min_gap=.022, min_pairs=_MIN_PAIRED_LINES):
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
            if width * min_gap <= end - start <= width * .36 and width * .28 <= (start + end) / 2 <= width * .72:
                margins.append((start + 1, end - 1, round(line['top'] / _ROW_ALIGNMENT)))
    if len(margins) < min_pairs:
        return None
    center = width / 2
    candidates = {center, *((left + right) / 2 for left, right, _ in margins)}
    middle = max(candidates, key=lambda x: (len({row for left, right, row in margins if left <= x <= right}),
                                            -abs(x - center), -x))
    return middle if len({row for left, right, row in margins if left <= middle <= right}) >= min_pairs else None


def _glyph_gutter(lines, width):
    """Use recurring actual glyph gaps even when the row reader joined every pair."""
    split = [r for r in lines if isinstance(r, dict) and r.get('k') == 'body' and r.get('_gutter_parts')]
    # Repeated spaces inside a series of bibliographic references do not split
    # a full-width prose page into two columns.
    if split and all(re.match(r'^\s*[①-⑳\[]', r['t']) and '《' in r['t'] and '》' in r['t'] for r in split):
        first = min(r['top'] for r in split)
        if sum(r.get('k') == 'body' and r.get('top', first) < first and r.get('x1', 0) - r.get('x0', 0) > width * .62
               for r in lines) >= 3:
            return None
    parts = [part for line in split for part in line['_gutter_parts']]
    if len(parts) >= 2 * _MIN_PAIRED_LINES:
        return gutter(parts, width, min_gap=.018)


def interleaved_runs(page, *, min_pairs=3):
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

    # A short two-column section below a full-width introduction can contain
    # only three paired lines. Require a common gutter and substantial text on
    # both sides; this only flags an actual cross-column join for verification.
    if sum(row_pair(left, right) and min(len(first), len(second)) >= 7
           for (left, first), (right, second) in zip(rows, rows[1:])) < min_pairs:
        return
    middle = gutter(lines, width, min_pairs=min_pairs)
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
            long_pairs += int(min(len(text), len(previous_text)) >= 7)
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
    if long_pairs >= min_pairs:
        columns = tuple(''.join(t if s == side else '|' if not s else '' for s, t in zip(sides, chunks))
                        for side in ('left', 'right'))
        return ''.join(chunks), columns, joins, [s for s in crossed_text if not any(s in col for col in columns)]


def _regions(lines, tables, middle, figure_bands=()):
    spanning, ordinary = [], []
    for line in lines:
        left, right, top = line['x0'], line['x1'], line['top']
        if any(left < x1 and right > x0 and y0 - 8 <= top <= y1 + 5
               for x0, y0, x1, y1 in tables):
            continue
        (spanning if left < middle < right else ordinary).append(line)
    span_tops = sorted({line['top'] for line in spanning})
    boundaries = sorted(set(span_tops).union(y for _, y0, _, y1 in tables for y in (y0, y1)).union(
        y for band in figure_bands for y in band))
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


def _native_text(native):
    from pypdfium2 import raw

    text = native.get_text_range() or ''
    if '\ufffe' in text:
        # PDFium represents a discretionary printed hyphen with this special
        # value in range extraction. Verify each occurrence via its glyph flag.
        marks = [i for i in range(native.count_chars()) if native.get_text_range(i, 1) == '\ufffe']
        if len(marks) == text.count('\ufffe') and all(raw.FPDFText_IsHyphen(native, i) == 1 for i in marks):
            text = text.replace('\ufffe', '-')
    return text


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
    if len(lines) == 1 and source.endswith('\x02') and wanted.endswith('-') and source[:-1] == wanted[:-1]:
        from pypdfium2 import raw
        for i in range(text_page.count_chars()):
            if raw.FPDFText_IsHyphen(text_page, i) == 1:
                x0, y0, x1, y1 = text_page.get_charbox(i)
                if left <= x0 <= x1 <= right and bottom <= y0 <= y1 <= top:
                    return lines, True
    if len(lines) == 1 and source != wanted:
        # On tightly spaced small type the padded rectangle touches the next
        # baseline. The line's own unpadded rectangle must match exactly.
        row = lines[0]
        tight = text_page.get_text_bounded(row['x0'], height - row['bottom'], row['x1'], height - row['top'])
        if ''.join(tight.split()) == wanted:
            return lines, True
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


def _paired_region(left, right, width, *, min_gap=.022, min_pairs=_MIN_PAIRED_LINES):
    if min(len(left), len(right)) < max(2, min_pairs):
        return False
    gap = min(line['x0'] for line in right) - max(line['x1'] for line in left)
    aligned = {round(line['top'] / _ROW_ALIGNMENT) for line in left
               if any(abs(line['top'] - peer['top']) <= _ROW_ALIGNMENT for peer in right)}
    return gap >= width * min_gap and len(aligned) >= min_pairs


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

    regions = _regions(lines, tables, middle, sheet.get('_paired_figures', ()))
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
    figure_edges = {y for band in sheet.get('_paired_figures', ()) for y in band}
    bands, paired = [], False
    for region, (left, right) in regions.items():
        both = bool(left and right)
        if both and not _paired_region(left, right, width):
            # Short blocks below paired figures can share the gutter established
            # by the main prose. Both blocks must match their native rectangles.
            adjacent = ((region > 0 and boundaries[region - 1] in figure_edges)
                        or (region < len(boundaries) and boundaries[region] in figure_edges))
            if not adjacent or min(len(left), len(right)) < 2:
                continue
            if (min(line['x0'] for line in right) - max(line['x1'] for line in left) < .022 * width
                    or not any(abs(a['top'] - b['top']) <= _ROW_ALIGNMENT for a in left for b in right)):
                continue
            short = [_verify(group, text_page, height) for group in (left, right)]
            if all(check and check[1] for check in short):
                bands.extend(((region, side, 0), *check) for side, check in enumerate(short))
            continue
        for side, group in enumerate((left, right)):
            if group and (proof := _verify(group, text_page, height)):
                bands.append(((region, side, 0), *proof))
                paired |= both
    if not paired:
        return None
    middle = gutter(lines, width)
    for line in spanning:
        parts = line.get('_gutter_parts')
        if parts and middle is not None and parts[0]['x1'] <= middle <= parts[1]['x0']:
            continue
        if proof := _verify([line], text_page, height):
            bands.append(((bisect_left(boundaries, line['top']), 2, line['x0']), *proof))

    bands.sort(key=lambda item: item[0])
    if figure_edges:
        # Side-by-side figures can also illustrate two continuous columns.
        # Accept the proposed upper/lower zones only if the independent native
        # stream has the same unambiguous sequence of complete text blocks.
        source = ''.join(text_page.get_text_range().split())
        end = 0
        for _, group, _ in bands:
            text = ''.join(''.join(line['t'].split()) for line in group)
            start = source.find(text)
            if start < end or source.find(text, start + 1) != -1:
                return None
            end = start + len(text)
    covered = sum(len(group) for _, group, _ in bands)
    exact_body = covered == len(lines) and all(exact for _, _, exact in bands)
    prose = () if exact_body or any(_complete_lines(group) for _, group, _ in bands) else (
        _isolated_prose(sheet, spanning, tables, page, text_page))
    return {'bands': tuple(tuple(line['t'] for line in group) for _, group, _ in bands),
            'line_bands': tuple(group for _, group, _ in bands), 'covered_lines': covered,
            'total_lines': len(lines), 'table_count': len(tables),
            'exact_body': exact_body, 'full_coverage': not tables and exact_body and not any(
                line.get('k') == 'column_pending' for line in sheet['lines']), 'prose_bands': prose,
            'paired_figures': bool(sheet.get('_paired_figures'))}


def _numbered_prose_in_rows(prefix, left, right, source):
    """Confirm separately wrapped, consecutively numbered sections in a row-painted PDF."""
    numbers = re.compile(r'^(\d+(?:[.．]\d+)+)\s+\S')
    def section(row):
        match = numbers.match(row['t'])
        return tuple(map(int, re.split(r'[.．]', match[1]))) if match else ()

    before = [number for row in (*prefix, *left) if (number := section(row))]
    after = [(i, number) for i, row in enumerate(right) if (number := section(row))]
    if not before or not after or after[0][1] != (*before[-1][:-1], before[-1][-1] + 1):
        return False
    if after[0][0] < 2:
        return False
    for side in (left, right):
        prose = [r for r in side if not section(r)]
        if len(prose) < 6:
            return False
        edge = min(r['x0'] for r in prose)
        # A first-line indent followed by a wrapped continuation in both columns.
        if not any(r['x0'] - edge >= (r['bottom'] - r['top']) and abs(n['x0'] - edge) < 2
                   and not _SENTENCE_END.search(r['t'][-1:]) for r, n in zip(prose, prose[1:])):
            # A complete indented first line is also common just below a heading.
            if not any(section(h) and r['x0'] - edge >= r['bottom'] - r['top']
                       and abs(n['x0'] - edge) < 2 for h, r, n in zip(side, side[1:], side[2:])):
                return False
        if sum(bool(_SENTENCE_END.search(r['t'])) for r in prose) < 2:
            return False
    # PDF text objects must account for the same words, once, in physical row order.
    rows = []
    for row in sorted((*left, *right), key=lambda r: r['bottom']):
        if not rows or abs(row['bottom'] - rows[-1][0]['bottom']) > _ROW_ALIGNMENT:
            rows.append([])
        rows[-1].append(row)
    interleaved = ''.join(''.join(r['t'].split()) for pair in rows for r in sorted(pair, key=lambda r: r['x0']))
    return source.count(interleaved) == 1


def _plain_flow(sheet, page, native):
    """Recover continuous prose only if page geometry and the native stream agree."""
    from pypdfium2 import raw

    width, height = sheet['w'], sheet['h']
    if (any(sheet.get(k) for k in (*_OTHER_LAYOUTS, 'tables', '_paired_figures'))
            or page.get_rotation() or any(abs(a - b) > .2 for a, b in
                                           zip(page.get_bbox(), (0, 0, width, height)))
            or any(line.get('k') == 'column_pending' for line in sheet['lines'])):
        return
    body = _body(sheet, width, height)
    if not _MIN_PAIRED_LINES <= len(body) <= _MAX_BODY_LINES:
        return
    glyph_middle = _glyph_gutter(body, width)
    middle = glyph_middle or gutter(body, width) or gutter(body, width, min_pairs=1)
    if middle is None:
        return
    lines = []
    for line in body:
        parts = line.get('_gutter_parts')
        if (parts and parts[0]['x1'] <= middle <= parts[1]['x0']
                and ''.join(line['t'].split()) == ''.join(''.join(p['t'].split()) for p in parts)):
            lines.extend(dict(part, k='body', col=0) for part in parts)
        else:
            lines.append(line)
    if len(lines) > _MAX_BODY_LINES:
        return
    from pdf_column_footnotes import separate_footnotes
    separated = separate_footnotes(lines, page, native, width, height, middle)
    footnotes = ()
    source = None
    if separated:
        lines, footnotes, source = separated
        if any(_BAD_GLYPH.search(line['t']) for line in footnotes):
            return
    lines.sort(key=lambda row: (row['top'], row['x0']))
    last_span = max((i for i, row in enumerate(lines) if row['x0'] < middle < row['x1']), default=-1)
    # The short final line of a full-width introduction may end to the left
    # of the gutter. Keep it with the introduction when the native words,
    # line spacing, size and left margin all continue that printed paragraph.
    if 0 <= last_span < len(lines) - 1:
        prev, tail = lines[last_span:last_span + 2]
        size = prev['bottom'] - prev['top']
        tail_text = ''.join(tail['t'].split())
        joined = ''.join(prev['t'].split()) + tail_text
        if (tail['x1'] <= middle and abs(tail['x0'] - prev['x0']) < size * .5
                and abs(tail['bottom'] - tail['top'] - size) < size * .2
                and 0 <= tail['top'] - prev['bottom'] <= size
                and not _SENTENCE_END.search(prev['t'][-1:]) and _SENTENCE_END.search(tail_text[-1:])):
            if source is None:
                source = ''.join(_native_text(native).split())
            if source.count(joined) == 1:
                last_span += 1
    prefix, prose = lines[:last_span + 1], lines[last_span + 1:]
    if not prose or any(a['bottom'] >= b['top'] for a, b in zip(prefix, lines[1:])):
        return
    sides = [[r for r in prose if r['x1'] <= middle], [r for r in prose if r['x0'] >= middle]]
    if not _paired_region(*sides, width, min_gap=.018 if glyph_middle else .022, min_pairs=1):
        return
    # A chart, inset, or grid in the two-column body can have geometric lines
    # but needs a different reading order. Artwork above it does not interfere.
    x0, x1 = min(r['x0'] for r in prose), max(r['x1'] for r in prose)
    top, bottom = min(r['top'] for r in prose), max(r['bottom'] for r in prose)
    for obj in page.get_objects(max_depth=1):
        if obj.type == raw.FPDF_PAGEOBJ_TEXT:
            continue
        left, low, right, high = obj.get_bounds()
        if left < x1 and right > x0 and height - high < bottom and height - low > top:
            # Ruled blank space for handwritten notes beside a column of prose.
            if (obj.type == raw.FPDF_PAGEOBJ_PATH and (high - low <= 1 and right - left >= width * .12
                                                       or max(high - low, right - left) <= 5)
                    and (right < middle or left > middle) and not any(
                        r['x0'] < right and r['x1'] > left and r['top'] < height - low
                        and r['bottom'] > height - high for r in prose)):
                continue
            return
    # Within each column, reject overlapping baselines or detached annotations.
    for side in sides:
        if any(a['bottom'] > b['top'] + 1 for a, b in zip(side, side[1:])):
            return
    if not any(_SENTENCE_END.search(r['t']) for r in prose):
        return
    if source is None:
        source = ''.join(_native_text(native).split())
    expected = ''.join(''.join(row['t'].split()) for side in sides for row in side)
    if not expected or (source.count(expected) != 1 and
                        (footnotes or not _numbered_prose_in_rows(prefix, *sides, source))):
        return
    if any(not (check := _verify([row], native, height)) or not check[1] for row in lines):
        return

    bands, sections = _paragraphs(prefix, sides, middle)
    return {'native_flow': True, 'full_coverage': True, 'exact_body': True, 'table_count': 0,
            'total_lines': len(lines), 'covered_lines': len(lines), 'prose_bands': (), 'paired_figures': False,
            'sections': sections, 'footnotes': tuple(footnotes),
            'archive_lines': tuple(row['t'] for row in body) if footnotes else (),
            'bands': tuple(tuple(row['t'] for row in band) for band in bands),
            'line_bands': tuple(tuple(band) for band in bands)}


def _paragraphs(prefix, sides, middle):
    # A first-line indent starts a paragraph. A flush right-column first
    # line continues the last left-column paragraph across the physical wrap.
    bands = []
    def paragraph(line, separate):
        if separate or not bands:
            bands.append([])
        bands[-1].append(line)
    for i, line in enumerate(prefix):
        previous = prefix[i - 1] if i else None
        separate = (not previous or previous['x1'] <= middle or previous['x0'] >= middle
                    or line['top'] - previous['bottom'] > previous['bottom'] - previous['top'])
        paragraph(line, separate)
    height_of_body = median(r['bottom'] - r['top'] for side in sides for r in side)
    sections = {}
    # A module marker and a large title on the next line introduce the
    # whole page, including the full-width lead above the first section.
    for label, title in zip(prefix, prefix[1:]):
        if (re.fullmatch(r'模块\s*[0-9一二三四五六七八九十]+', label['t'].strip())
                and title['bottom'] - title['top'] >= height_of_body * 1.3
                and 2 <= len(title['t']) <= 60 and not _SENTENCE_END.search(title['t'])):
            sections[label['t']] = label['t'] + ' ' + title['t']
    item = re.compile(r'^(?:[①-⑳]|[（(][0-9一二三四五六七八九十]+[）)]|[0-9]{1,2}(?:[、)]|[.．](?![0-9])))\s*\S')
    list_titles = {row['t'].strip() for side in sides for row, following in zip(side, side[1:])
                   if item.match(following['t']) and len(row['t'].strip()) <= 16
                   and not item.match(row['t']) and not re.search(r'[，。！？；,.!?;]', row['t'])
                   and (row['t'].rstrip().endswith(('：', ':'))
                        or all(any(other['t'].strip() == row['t'].strip() for other in column) for column in sides))}
    previous_heading = True
    for side in sides:
        if not side:
            continue
        margin = min(row['x0'] for row in side)
        previous = None
        for row in side:
            detached_title = (previous is not None and row['top'] - previous['bottom'] >= 2 * height_of_body
                              and len(row['t'].strip()) <= 12 and not re.search(r'[，。！？；：]', row['t'])
                              and re.search(_SENTENCE_END.pattern + '$', previous['t'].strip()))
            heading = bool(_NUMBERED_HEADING.match(row['t']) or detached_title)
            if (heading and row['bottom'] - row['top'] >= height_of_body * 1.12
                    and len(row['t']) <= 64 and not _SENTENCE_END.search(row['t'])):
                sections[row['t']] = row['t']
            indent = row['x0'] - margin
            paragraph(row, heading or previous_heading or row['t'].strip() in list_titles
                      or bool(list_titles and item.match(row['t'])) or indent >= .9 * (row['bottom'] - row['top']))
            previous_heading = heading
            previous = row
    return bands, sections


def _zoned_flow(sheet, page, native):
    """Independently verify prose on either side of a real table or captioned figure."""
    from pdf_column_formula import table_formula_rows
    from pdf_column_zones import table_titles, verified_zones

    boxes = (*sheet.get('tables', ()), *sheet.get('_column_figures', ()))
    if (not boxes or sheet.get('_paired_figures') or any(sheet.get(k) for k in _OTHER_LAYOUTS)
            or any(row.get('k') == 'column_pending' for row in sheet['lines']) or page.get_rotation()):
        return
    width, height = sheet['w'], sheet['h']
    if any(abs(a - b) > .2 for a, b in zip(page.get_bbox(), (0, 0, width, height))):
        return
    body = _body(sheet, width, height)
    middle = _glyph_gutter(body, width) or gutter(body, width) or gutter(body, width, min_pairs=1)
    if middle is None and len(body) >= 2 and any(
            right < width / 2 or left > width / 2 for left, _, right, _ in sheet.get('_column_figures', ())):
        # A picture can occupy the entire other column. Positive evidence is
        # still required for every body line and its authored sequence.
        middle = width / 2
    if middle is None or len(body) > _MAX_BODY_LINES:
        return
    rows = table_formula_rows(body, middle, native, height) if sheet.get('tables') else body
    zones = verified_zones(sheet, page, native, rows, middle)
    if zones is None:
        return
    prefix, regions, captions = zones
    bands, sections = [], {}
    for index, (left, right) in enumerate(regions):
        paragraphs, headings = _paragraphs(prefix if index == 0 else [], (left, right), middle)
        bands.extend(paragraphs)
        sections.update(headings)
    published, pending = [], []
    for band in bands:
        safe = []
        for row in band:
            if row.get('_formula_review'):
                if safe:
                    published.append(safe)
                    safe = []
                pending.append(dict(row['_formula_review'], before_band=len(published)))
            elif '_formula_display' in row:
                row = dict(row)
                row['t'] = row.pop('_formula_display')
                safe.append(row)
            else:
                safe.append(row)
        if safe:
            published.append(safe)
    count = sum(map(len, published))
    titles = table_titles(captions, sheet.get('tables', ()))
    encodings = sheet.get('figure_encodings', ())
    figure_titles = {region['caption'] for region in encodings}
    captions = captions + [row for row in sheet['lines'] if row['k'] == 'caption' and row['t'] in figure_titles]
    return {'native_flow': True, 'full_coverage': not pending, 'exact_body': not pending,
            'complete_partition': bool(pending), 'review_regions': pending, 'verified_prose': bool(pending),
            'table_count': len(sheet.get('tables', ())), 'covered_lines': count, 'total_lines': count + len(pending),
            'sections': sections, 'footnotes': (), 'captions': captions,
            'figure_regions': encodings, 'figure_encodings': encodings, 'table_captions': titles,
            'prose_bands': (), 'paired_figures': False, 'archive_lines': tuple(row['t'] for row in body),
            'bands': tuple(tuple(row['t'] for row in band) for band in published),
            'line_bands': tuple(tuple(band) for band in published)}


def _stamp(path):
    stat = os.stat(path)
    return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino


def _check(path, candidates, stamp, *, prefer_paragraphs=False):
    if not candidates:
        return {}
    import pypdfium2 as pdfium
    from pdf_illustration_flow import illustrated_flow
    from pdf_column_zones import partial_illustrated_prose, repair_spacing
    from pdf_side_captions import side_caption_candidate, side_caption_flow

    result = {}
    try:
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(path)) as document:
            for number, (sheet, candidate) in candidates.items():
                if not 1 <= number <= len(document):
                    continue
                try:
                    with closing(document[number - 1]) as page, closing(page.get_textpage()) as text_page:
                        proof = _prove(sheet, candidate, page, text_page) if candidate else None
                        has_side_caption = side_caption_candidate(sheet)
                        has_artwork = bool(sheet.get('_figure_primitives') and not sheet.get('_paired_figures'))
                        if prefer_paragraphs or has_side_caption or has_artwork or not proof or not proof['full_coverage']:
                            original = sheet
                            sheet = repair_spacing(original, text_page)
                            flow = side_caption_flow(sheet, page, text_page) if has_side_caption else None
                            if not flow and has_artwork:
                                flow = illustrated_flow(sheet, page, text_page)
                            if not flow:
                                flow = _zoned_flow(sheet, page, text_page) or _plain_flow(sheet, page, text_page)
                            if flow:
                                if sheet is not original:
                                    flow['archive_lines'] = tuple(r['t'] for r in _body(
                                        original, original['w'], original['h']))
                                flow['prior'] = proof
                                proof = flow
                        if not proof or (not proof['full_coverage'] and not proof.get('complete_partition')):
                            partial = partial_illustrated_prose(sheet, page, text_page)
                            if partial:
                                old = (proof or {}).get('line_bands', ())
                                before = sum(len(r['t']) for group in old for r in _complete_lines(group))
                                after = sum(len(r['t']) for group in partial['line_bands'] for r in group)
                                if after > before:
                                    partial['prior'] = proof
                                    proof = partial
                        if proof:
                            result[number] = proof
                except pdfium.PdfiumError:
                    continue
    except pdfium.PdfiumError:
        return {}
    return result if _stamp(path) == stamp else {}


def _candidates(layouts):
    from pdf_side_captions import side_caption_candidate

    result = {}
    for sheet in layouts:
        candidate = _candidate(sheet)
        width, height = sheet.get('w'), sheet.get('h')
        if not (_finite(width) and _finite(height) and 0 < width < height):
            continue
        if (candidate or (not any(sheet.get(k) for k in _OTHER_LAYOUTS) and
                          (interleaved_runs(sheet) or _glyph_gutter(sheet.get('lines', ()), width)
                           or sheet.get('_column_figures') or side_caption_candidate(sheet)
                           or gutter(_body(sheet, width, height), width, min_pairs=1)))):
            result[sheet['page']] = sheet, candidate
    return result


def verify_pages(path, page_numbers, *, prefer_paragraphs=False):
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
    # Use the same independently attested figure zones on historical projections
    # and new uploads. Leave other published paragraph boundaries intact.
    illustrated = [dict(sheet) for sheet in layouts if sheet['page'] in selected and sheet.get('_artwork')]
    _apply_figure_roles(path, illustrated)
    paired = {sheet['page']: sheet for sheet in illustrated if sheet.get('_paired_figures')}
    candidates = _candidates(paired.get(sheet['page'], sheet) for sheet in layouts if sheet['page'] in selected)
    proofs = _check(path, candidates, before, prefer_paragraphs=prefer_paragraphs)
    # Use the same proven illustration roles as new uploads. A former
    # successful comparison that included diagram labels as prose can still
    # identify old anchors, but cannot prove the current reading order.
    singles = [sheet for sheet in illustrated if sheet['page'] not in paired and sheet.get('_column_figures')]
    fresh = _check(path, _candidates(singles), before, prefer_paragraphs=True)
    for sheet in singles:
        number = sheet['page']
        prior = proofs.pop(number, None)
        if number in fresh:
            proof = fresh[number]
            if prior:
                proof['prior'] = prior
            proof['figure_roles'] = True
            proofs[number] = proof
    return proofs if _stamp(path) == before else {}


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

    roles, splits, verified_boxes, encodings = {}, {}, set(), []
    from pdf_figure_encoding import encoded_layers
    from pdf_column_zones import diagram_number, horizontal_panels, overlapping_numbers
    captions = [(line, None, None) for line in sheet['lines']
                if line.get('k') in ('body', 'header', 'caption') and _FIGURE_CAPTION.match(line['t'])]
    captions.extend((line['_figure_parts'][1], line, line['_figure_parts'][0])
                    for line in lines if line.get('_figure_parts'))
    for caption, joined, prose in captions:
        center = (caption['x0'] + caption['x1']) / 2
        matching = [box for box in artwork if -2 <= caption['top'] - box[3] <= 25
                    and abs(center - (box[0] + box[2]) / 2) <= max(10, (box[2] - box[0]) * .20)
                    and any(max(abs(a - b) for a, b in zip(box, peer)) <= 2 for peer in boxes)]
        if not exact([caption]) or (joined is not None and not exact([prose])):
            continue
        pair = horizontal_panels(artwork, boxes, lines, caption, exact, width)
        if pair:
            x0, y0 = min(b[0] for b in pair), min(b[1] for b in pair)
            x1, y1 = max(b[2] for b in pair), max(b[3] for b in pair)
        elif matching:
            x0, y0, x1, y1 = max(matching, key=lambda box: (box[2] - box[0]) * (box[3] - box[1]))
            if joined is None and any('(cid:' in row['t'] for row in lines):
                encoded = encoded_layers((x0, y0, x1, y1), artwork, boxes, lines, caption, text_page, height)
                if encoded:
                    region, raw = encoded
                    encodings.append(region)
                    verified_boxes.add(tuple(region['box']))
                    roles[id(caption)] = 'caption'
                    # Keep original glyph numbers and coordinates in the
                    # figure record, outside every searchable text role.
                    for line in raw:
                        splits[id(line)] = ()
                    continue
        else:
            continue
        margin = min(15, (x1 - x0) * .15)
        band = [line for line in lines if line is not joined and line is not caption
                and line['top'] <= caption['top'] and (y0 - .5 <= line['top']
                or line['top'] < y0 <= line['bottom'] and re.fullmatch(r'\d{1,3}[a-zA-Z]{0,2}', line['t']))]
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
        verified_boxes.update(pair or [(x0, y0, x1, y1)])
        roles[id(caption)] = 'caption'
        for line in labels:
            if exact([line]):
                roles[id(line)] = 'caption'
                continue
            label = diagram_number(line, text_page, height)
            if label:
                replacement = dict(line, t=label, k='caption')
                splits[id(line)] = (replacement,)
            else:
                roles[id(line)] = 'column_pending'
        # Rotated diagram labels may have been broken into overlapping text
        # rows. Reassemble only when the complete numeric inventory agrees.
        for group, replacement in overlapping_numbers([line for line in labels
                if roles.get(id(line)) == 'column_pending'], text_page, height):
            splits[id(group[0])] = (replacement,)
            for row in group[1:]:
                splits[id(row)] = ()
        # A centered parenthetical line immediately below the caption can be
        # its continuation; the physical text stream must join them verbatim.
        for tail in lines:
            if (0 <= tail['top'] - caption['bottom'] <= 3
                    and abs((tail['x0'] + tail['x1']) / 2 - center) < 3
                    and (re.fullmatch(r'[（(][^。！？]{1,24}[）)]', tail['t'])
                         or pair and len(tail['t']) <= 12 and tail['x0'] >= caption['x0']
                         and tail['x1'] <= caption['x1'] and not _SENTENCE_END.search(tail['t']))
                    and exact([tail])):
                joined_text = ''.join((caption['t'] + tail['t']).split())
                if ''.join(text_page.get_text_range().split()).count(joined_text) == 1:
                    roles[id(tail)] = 'caption'
        # Stacked illustrations labelled a/b share the caption under the
        # second image. Both image rectangles and both letters must agree.
        if any(label['t'].strip() == 'b' and roles.get(id(label)) == 'caption' for label in labels):
            for peer in artwork:
                left, top, right, bottom = peer
                if (not 0 < y0 - bottom <= 28 or max(abs(left - x0), abs(right - x1)) > 5
                        or not any(max(abs(a - b) for a, b in zip(peer, box)) <= 2 for box in boxes)):
                    continue
                nearby = [row for row in lines if left <= (row['x0'] + row['x1']) / 2 <= right
                          and top <= row['top'] < y0]
                if (len(nearby) == 1 and nearby[0]['t'].strip() == 'a'
                        and -1 <= nearby[0]['top'] - bottom < 5 and exact(nearby)):
                    verified_boxes.add(tuple(peer))
                    roles[id(nearby[0])] = 'caption'
        if joined is not None:
            splits[id(joined)] = (prose, caption)
    if not roles:
        return None
    updated = [dict(part, k=roles.get(id(part), part['k'])) for line in sheet['lines']
               for part in splits.get(id(line), (line,))]
    # Only comparable, separately captioned figures that occupy both prose
    # columns separate upper and lower reading zones. A side illustration does not.
    middle = gutter(lines, width)
    breaks = set()
    if middle is not None:
        for x0, top, x1, bottom in verified_boxes:
            if x1 > middle or x1 - x0 < width * .22:
                continue
            for left, y0, right, y1 in verified_boxes:
                if (left < middle or right - left < width * .22 or left - x1 > width * .12
                        or abs(y0 - top) > 5 or abs(y1 - bottom) > 5):
                    continue
                lo, hi = min(y0, top), max(y1, bottom)
                if not any(line['k'] == 'body' and lo <= line['top'] <= hi for line in updated):
                    breaks.add((lo, hi))
    return updated, tuple(sorted(breaks)), tuple(sorted(verified_boxes)), encodings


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
            for sheet, change in changes:
                if change:
                    sheet['lines'], bands, sheet['_column_figures'], encodings = change
                    if encodings:
                        sheet['figure_encodings'] = encodings
                    if bands:
                        sheet['_paired_figures'] = bands
    except (ImportError, OSError, ValueError, RuntimeError):
        return
    finally:
        for sheet in layouts:
            for line in sheet['lines']:
                line.pop('_figure_parts', None)


def apply_reading_order(path, layouts):
    """Publish only supported body bands before a PDF's text is consumed downstream."""
    from pages import arrange_printed_contents
    arrange_printed_contents(layouts)
    _apply_figure_roles(path, layouts)
    candidates = _candidates(layouts)
    proofs = {}
    try:
        if candidates:
            proofs = _check(path, candidates, _stamp(path), prefer_paragraphs=True)
    except (ImportError, OSError, RuntimeError, ValueError):
        pass
    strong_gutters = {}
    for number, (sheet, candidate) in candidates.items():
        lines, width = sheet['lines'], sheet['w']
        middle = gutter([r for r in lines if r.get('k') == 'body'], width) or _glyph_gutter(lines, width)
        if middle is not None:
            strong_gutters[number] = middle / width
    for sheet in layouts:
        number = sheet['page']
        sheet.pop('_paired_figures', None)
        sheet.pop('_column_figures', None)
        sheet.pop('_figure_primitives', None)
        for table in sheet.get('tables', ()):
            table.pop('_cells', None)
        proof = proofs.get(number)
        figure_labels = set(map(id, (proof or {}).get('illustration_lines', ())))
        figure_pending = any(line['k'] == 'column_pending' and id(line) not in figure_labels for line in sheet['lines'])
        known_risk = (candidates.get(number, (None, None))[1] is not None
                      or _glyph_gutter(sheet['lines'], sheet['w']) is not None)
        if not proof and not known_risk and not any(sheet.get(k) for k in _OTHER_LAYOUTS):
            known_risk = bool(interleaved_runs(sheet))
            if not known_risk and interleaved_runs(sheet, min_pairs=1):
                middle = gutter([r for r in sheet['lines'] if r.get('k') == 'body'], sheet['w'], min_pairs=1)
                if middle is not None:
                    known_risk = sum(0 < abs(other - number) <= 8 and abs(x - middle / sheet['w']) <= .045
                                     for other, x in strong_gutters.items()) >= 2
        for line in sheet['lines']:
            line.pop('_gutter_parts', None)
        if not proof and not known_risk:
            if figure_pending and not sheet.get('column_order'):
                sheet['column_order'] = 'partial'
                sheet['column_order_version'] = COLUMN_ORDER_VERSION
            continue
        complete = bool(proof and proof['full_coverage'])
        bands = proof['line_bands'] if proof else ()
        available = [dict(line, col=index, column_verified=True)
                     for index, group in enumerate(bands)
                     for line in (group if complete or proof.get('verified_prose') else _complete_lines(group))]
        if not available and proof:
            available = [dict(line, col=index, column_verified=True)
                         for index, group in enumerate(proof['prose_bands']) for line in group]
        used = {id(line) for group in bands for line in group} if complete else set()
        if proof and proof.get('verified_prose'):
            retained = {(row['x0'], row['top'], row['t']) for group in bands for row in group}
            used.update(id(row) for row in sheet['lines'] if (row['x0'], row['top'], row['t']) in retained)
        if proof and proof.get('native_flow'):
            if proof.get('figure_regions'):
                sheet['figure_regions'] = proof['figure_regions']
                if proof.get('figure_encodings'):
                    sheet['figure_encodings'] = proof['figure_encodings']
                used.update(figure_labels)
            for entry in proof.get('table_captions', ()):
                sheet['tables'][entry['table_index']]['title'] = entry['title']
            used.update(map(id, _body(sheet, sheet['w'], sheet['h'])))
            used.update(map(id, proof.get('captions', ())))
            if proof['sections']:
                sheet['native_flow_sections'] = proof['sections']
        # Keep the original native extraction, including unresolved text, for
        # page comparison. The normal text pipeline reads only body lines.
        remainder = [dict(line, k='column_pending') if line['k'] == 'body' else line
                     for line in sheet['lines'] if id(line) not in used]
        references = [dict(line, k='refe') for line in (proof or {}).get('footnotes', ())]
        captions = [dict(line, k='caption') for line in (proof or {}).get('captions', ())]
        if proof and proof.get('complete_partition'):
            sheet['column_review_partition'] = True
            sheet['column_review_regions'] = proof['review_regions']
            for region in proof['review_regions']:
                left, top, right, bottom = region['box']
                remainder.append(dict(k='column_pending', t=region['text'], x0=left, top=top,
                                      x1=right, bottom=bottom, col=region['before_band']))
        sheet['lines'] = available + references + captions + remainder
        sheet['column_order'] = 'verified' if complete and not figure_pending else 'partial' if available else 'unresolved'
        sheet['column_order_version'] = COLUMN_ORDER_VERSION
