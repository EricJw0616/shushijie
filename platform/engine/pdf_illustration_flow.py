"""Separate captioned illustrations from prose using two physical PDF readings."""
from collections import Counter, defaultdict
from ctypes import c_float
from statistics import median
import re


def _box(row):
    return row['x0'], row['top'], row['x1'], row['bottom']


def _union(boxes):
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _native_shapes(page, height):
    from pypdfium2 import raw

    for obj in page.get_objects(max_depth=1, filter=[raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_PATH]):
        left, low, right, high = obj.get_bounds()
        yield left, height - high, right, height - low
        if obj.type != raw.FPDF_PAGEOBJ_PATH:
            continue
        # PDFium may expose a set of separate ruled lines as one path.
        # Match its straight segments as well as the overall object boundary.
        count = raw.FPDFPath_CountSegments(obj)
        if not 2 <= count <= 700:
            continue
        matrix = obj.get_matrix()
        last = None
        for i in range(count):
            seg = raw.FPDFPath_GetPathSegment(obj, i)
            x, y = c_float(), c_float()
            if not raw.FPDFPathSegment_GetPoint(seg, x, y):
                break
            px, py = matrix.on_point(x.value, y.value)
            point = (px, height - py)
            if last and raw.FPDFPathSegment_GetType(seg) == raw.FPDF_SEGMENT_LINETO:
                yield min(last[0], px), min(last[1], point[1]), max(last[0], px), max(last[1], point[1])
            last = point


def _shared_shapes(primitives, page, height):
    cells = defaultdict(list)
    for box in set(tuple(b) for b in primitives):
        cells[int(box[0] // 4), int(box[1] // 4)].append(box)
    shared = set()
    for shape in _native_shapes(page, height):
        x, y = int(shape[0] // 4), int(shape[1] // 4)
        for i in range(x - 1, x + 2):
            for j in range(y - 1, y + 2):
                for box in cells.get((i, j), ()):
                    if max(abs(a - b) for a, b in zip(box, shape)) <= 2:
                        shared.add(box)
    return shared


def _glyph_inventory(native, height):
    from pypdfium2 import raw

    points = []
    for i in range(native.count_chars()):
        if raw.FPDFText_IsGenerated(native, i) == 1:
            continue
        code = raw.FPDFText_GetUnicode(native, i)
        if not code or code > 0x10ffff or chr(code).isspace():
            continue
        x0, y0, x1, y1 = native.get_charbox(i)
        points.append(((x0 + x1) / 2, height - (y0 + y1) / 2, chr(code), i))
    return points


def _inventory(rows):
    text = ''.join(r['t'] for r in rows)
    # Only use the numeric CID as an identity for comparing the two readers.
    # These code points have no established linguistic meaning.
    text = re.sub(r'\(cid:(\d{1,5})\)', lambda m: chr(int(m[1])), text)
    return Counter(c for c in text if not c.isspace())


def _label_inventory(labels, points):
    """Every glyph must match its archived identity within its own printed row."""
    counts = [_inventory([row]) for row in labels]
    if Counter(p[2] for p in points) != sum(counts, Counter()):
        return False
    choices = []
    for x, y, char, _ in points:
        options = [i for i, row in enumerate(labels) if counts[i][char] and row['x0'] - 1 <= x <= row['x1'] + 1
                   and row['top'] - 1 <= y <= row['bottom'] + 1]
        if not options:
            return False
        choices.append((char, options))
    for char, options in sorted(choices, key=lambda match: len(match[1])):
        match = next((i for i in options if counts[i][char]), None)
        if match is None:
            return False
        counts[match][char] -= 1
    return True


def _readable_labels(labels, points, native, size):
    # Use the PDF's own text runs only where geometry independently shows a
    # single horizontal or vertical printed line. Keep unknown CIDs in the
    # figure record; do not output PDFium's arbitrary Unicode substitution.
    damaged = [_box(r) for r in labels if '(cid:' in r['t']]
    groups = []
    for x, y, ch, i in points:
        if any(l - 1 <= x <= r + 1 and t - 1 <= y <= b + 1 for l, t, r, b in damaged):
            continue
        previous = groups[-1][-1][3] if groups else i - 1
        gap = i - previous - 1
        separated = gap > 0 and (gap > 3 or not re.fullmatch(
            r'[ \u00a0\u3000]+', native.get_text_range(previous + 1, gap)))
        if not groups or separated or max(abs(x - groups[-1][-1][0]), abs(y - groups[-1][-1][1])) > size * 1.65:
            groups.append([])
        groups[-1].append((x, y, ch, i))
    result = []
    for g in groups:
        x, y = [p[0] for p in g], [p[1] for p in g]
        vertical = max(x) - min(x) <= size * .45 and max(y) - min(y) >= size
        horizontal = max(y) - min(y) <= size * .5
        values = y if vertical else x
        if (horizontal or vertical) and all(-1 <= b - a <= size * 1.65 for a, b in zip(values, values[1:])):
            start, end = g[0][3], g[-1][3]
            result.append(native.get_text_range(start, end - start + 1))
    return result


def _clusters(shapes, middle, right, width, line_size):
    shapes = sorted((b for b in shapes if (b[0] >= middle if right else b[2] <= middle)
                     and b[2] - b[0] <= width * .49 and b[2] > width * .1 and b[0] < width * .9),
                    key=lambda b: b[1])
    groups = []
    for box in shapes:
        if not groups or groups[-1][0][3] + line_size < box[1]:
            groups.append([box, 1])
        else:
            groups[-1][0] = _union([groups[-1][0], box])
            groups[-1][1] += 1
    return [box for box, n in groups if box[2] - box[0] >= max(line_size * 4, width * .08)
            and box[3] - box[1] >= line_size * 2.3]


def row_painted_prose(prefix, sides, native_rows, native_sides):
    """Recover a column sequence only with a separate, printed transition."""
    from pdf_column_verify import _numbered_prose_in_rows

    left, right = sides
    if min(len(left), len(right)) < 4:
        return
    for rows, source in zip(sides, native_sides):
        column = ''.join(''.join(r['t'].split()) for r in rows)
        if ''.join(''.join(source).split()).count(column) != 1:
            return
    if _numbered_prose_in_rows(prefix, left, right, native_rows):
        return [sides]
    # The last complete paragraph in the left column is explicitly picked up
    # by the opening words of the first right-hand paragraph. A repeated term
    # elsewhere in the page, a data table or parallel lists are insufficient.
    end = left[-1]['t'].rstrip('。！？.!?」”’ ')
    start = right[0]['t'].lstrip('「“‘ ')
    overlap = next((end[-n:] for n in range(min(len(end), len(start)), 3, -1)
                    if start.startswith(end[-n:])), '')
    if not (re.search(r'[\u3400-\u9fff]{4}', overlap) or len(overlap.split()) >= 2 and len(overlap) >= 8):
        return
    if native_rows.count(''.join(overlap.split())) != 2:
        return
    rows = sorted((*left, *right), key=lambda r: (round(r['bottom']), r['x0']))
    if native_rows.count(''.join(''.join(r['t'].split()) for r in rows)) != 1:
        return
    first = left[0]
    size = median(r['bottom'] - r['top'] for r in rows)
    heading = (first['bottom'] - first['top'] >= size * 1.15 and len(first['t'].strip()) <= 48
               and not re.search(r'[。！？.!?]', first['t'])
               and min(left[1]['top'], right[0]['top']) - first['bottom'] >= 2 * size)
    for side in (left[1:] if heading else left, right):
        if (any(len(r['t'].strip()) < 9 or not re.search(r'[。！？.!?][”’」]?$', r['t'].rstrip()) for r in side)
                or any(b['top'] - a['bottom'] < .95 * (a['bottom'] - a['top']) for a, b in zip(side, side[1:]))):
            return
    # These are separately spaced, complete printed paragraphs. Keep the two
    # sentences at the physical column boundary individually addressable.
    return [([r], []) for r in (*left, *right)]


def _region(caption, side_rows, boxes, glyphs, native, height, size):
    from pdf_column_verify import _verify

    def exact(row):
        check = _verify([row], native, height)
        return check and check[1]

    if not exact(caption):
        return
    cx = (caption['x0'] + caption['x1']) / 2
    matches = [b for b in boxes if -.5 <= caption['top'] - b[3] <= 6 * size
               and abs((b[0] + b[2]) / 2 - cx) <= max(size * 2, (b[2] - b[0]) * .22)]
    if len(matches) != 1:
        return
    x0, top, x1, bottom = matches[0]
    pad = max(size * 3, (x1 - x0) * .18)
    labels = [r for r in side_rows if r is not caption and r['bottom'] >= top - .4 * size
              and r['top'] < caption['top'] - .5 and r['x1'] >= x0 - pad and r['x0'] <= x1 + pad]
    note = False
    for r in labels:
        note = note or bool(re.match(r'^(?:注|说明|Note)\s*[:：]', r['t']))
        # Independent prose or a second caption invalidates this grouping.
        outside_graph = r['top'] > bottom + size
        looks_like_prose = len(r['t'].strip()) > 14 or re.search(r'[。！？；]', r['t'])
        if (r['x0'] < x0 - pad or r['x1'] > x1 + pad
                or r['top'] < top - 1.15 * size or r['bottom'] > caption['top'] + .5
                or not (note and exact(r)) and '(cid:' not in r['t']
                and (outside_graph or looks_like_prose and
                     (r['bottom'] - r['top'] >= size * .97 or re.search(r'[。！？]', r['t'])))):
            return
    boundary = _union([matches[0]] + [_box(row) for row in labels])
    a, b, c, d = boundary
    points = [p for p in glyphs if a - .4 <= p[0] <= c + .4 and b - .4 <= p[1] <= d + .4]
    if not _label_inventory(labels, points):
        return
    titles = [caption]
    for row in side_rows:
        prev = titles[-1]
        size_of_title = caption['bottom'] - caption['top']
        if (row is caption or not -.3 <= row['top'] - prev['bottom'] <= size_of_title * .48
                or abs(row['bottom'] - row['top'] - size_of_title) > .35
                or abs((row['x0'] + row['x1']) / 2 - cx) > size_of_title * 1.25
                or not exact(row)):
            continue
        combined = ''.join(''.join(r['t'].split()) for r in [*titles, row])
        if ''.join(native.get_text_range().split()).count(combined) == 1:
            titles.append(row)
    data = {'caption': ''.join(r['t'] for r in titles), 'box': list(boundary),
            'labels': _readable_labels(labels, points, native, size),
            'lines': [{k: r[k] for k in ('t', 'x0', 'top', 'x1', 'bottom')} for r in labels]}
    return data, labels, titles


def illustrated_flow(sheet, page, native):
    from atlas import _FIGURE_CAPTION
    from pdf_column_verify import _body, _glyph_gutter, _zoned_flow, gutter, _OTHER_LAYOUTS

    primitives = sheet.get('_figure_primitives')
    if not primitives or any(sheet.get(k) for k in _OTHER_LAYOUTS) or page.get_rotation():
        return
    w, h = sheet['w'], sheet['h']
    body = _body(sheet, w, h)
    if len(body) < 3 or not any(_FIGURE_CAPTION.match(r['t']) for r in sheet['lines']):
        return
    middle = _glyph_gutter(body, w) or gutter(body, w) or gutter(body, w, min_pairs=1)
    if middle is None:
        return
    size = median(r['bottom'] - r['top'] for r in body)
    glyphs = _glyph_inventory(native, h)
    shapes = _shared_shapes(primitives, page, h)
    excluded, titles, figures = [], [], []
    for right in (False, True):
        side = sorted((r for r in sheet['lines'] if (r['x0'] >= middle if right else r['x1'] <= middle)
                       and not (len(r['t'].strip()) <= 4 and (r['x0'] >= w * .9 or r['x1'] <= w * .1))
                       and r.get('k') in ('body', 'caption', 'vertical', 'column_pending')),
                      key=lambda r: (r['top'], r['x0']))
        clusters = _clusters(shapes, middle, right, w, size)
        for caption in (r for r in side if _FIGURE_CAPTION.match(r['t'])):
            result = _region(caption, side, clusters, glyphs, native, h, size)
            if result is None:
                return
            figure, rows, name = result
            if any(r in excluded or r in titles for r in rows + name):
                return
            figures.append(figure)
            excluded.extend(rows)
            titles.extend(name)
    if not figures:
        return
    hidden = set(map(id, excluded))
    title_ids = set(map(id, titles))
    # Preserve captions during the full native-flow proof, so their source
    # glyphs can be filtered by location independently of the body text.
    lines = [dict(r, k='caption') if id(r) in title_ids else r for r in sheet['lines'] if id(r) not in hidden]
    revised = dict(sheet, lines=lines, _column_figures=tuple(f['box'] for f in figures))
    proof = _zoned_flow(revised, page, native)
    if not proof or not proof['full_coverage']:
        return
    proof['captions'] = list(proof.get('captions', ())) + titles
    proof['figure_regions'] = figures
    proof['illustration_lines'] = excluded
    proof['figure_encodings'] = [dict(f, lines=raw) for f in figures
                                 if (raw := [r for r in f['lines'] if '(cid:' in r['t']])]
    proof['archive_lines'] = tuple(r['t'] for r in body)
    return proof
