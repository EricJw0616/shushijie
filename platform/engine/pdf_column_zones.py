"""Reading zones around independently located non-prose on a physical PDF page."""
from bisect import bisect_left
from collections import Counter, defaultdict
import re


def _text(value):
    return ''.join((value or '').split())


def _table_matches(table, native, height):
    """Check each grid cell against its own PDFium rectangle, including empty cells."""
    rows = table.get('rows') or []
    cells = table.get('_cells') or []
    if len(rows) < 2 or len(cells) != len(rows) or sum(bool(box) for r in cells for box in r) < 6:
        return False
    for row, boxes in zip(rows, cells):
        if len(row) != len(boxes):
            return False
        for value, box in zip(row, boxes):
            if box is None:
                if value:
                    return False
                continue
            left, top, right, bottom = box
            actual = native.get_text_bounded(left, height - bottom, right, height - top)
            if _text(value) != _text(actual):
                return False
    return True


_TABLE_TITLE = re.compile(r'^(?:[图表]\s*\d+(?:[-－—.．]\d+)*\s+\S|续表\s*$|单位\s*[：:])')


def table_titles(captions, tables):
    """Attach only an unambiguous printed title immediately above its ruled grid."""
    result = []
    for row in captions:
        if not re.match(r'^表\s*\d+', row['t']):
            continue
        matches = [i for i, table in enumerate(tables)
                   for left, top, right, _ in [table['bounds']]
                   if left - 2 <= row['x0'] < row['x1'] <= right + 2 and -1 <= top - row['bottom'] <= 20]
        if len(matches) == 1:
            result.append({'table_index': matches[0], 'title': row['t']})
    counts = Counter(r['table_index'] for r in result)
    return [r for r in result if counts[r['table_index']] == 1]


def _table_endnote(rows, tables, native, height, middle):
    """A spanning note immediately below the final ruled table has its own reading order."""
    from pdf_column_verify import _verify

    if not tables:
        return ()
    left, top, right, bottom = max((t['bounds'] for t in tables), key=lambda box: box[3])
    remaining = [r for r in rows if r['top'] >= bottom]
    if not remaining:
        return ()
    first = remaining[0]
    size = first['bottom'] - first['top']
    if (not left < middle < right or not first['x0'] < middle < first['x1']
            or not re.match(r'^(?:注|表注|备注|说明|Notes?)\s*[:：]', first['t'], re.I)
            or first['top'] - bottom > size * 1.5):
        return ()
    for row in remaining:
        if (abs(row['bottom'] - row['top'] - size) > size * .2 or row['x0'] < left - 3
                or row['x1'] > right + 3 or not (proof := _verify([row], native, height)) or not proof[1]):
            return ()
    if any(not 0 < b['top'] - a['bottom'] <= size * 1.5 for a, b in zip(remaining, remaining[1:])):
        return ()
    text = ''.join(_text(row['t']) for row in remaining)
    return tuple(remaining) if _text(native.get_text_range()).count(text) == 1 else ()


def verified_zones(sheet, page, native, body, middle):
    from pdf_column_verify import _verify

    height = sheet['h']
    captions = []
    tables = sheet.get('tables') or ()
    for table in tables:
        if not _table_matches(table, native, height):
            return
    figures = sheet.get('_column_figures', ())
    boxes = [table['bounds'] for table in tables] + list(figures)
    boundaries = sorted(top for left, top, right, bottom in boxes if left < middle < right)
    regions = defaultdict(lambda: ([], []))
    body = sorted(body, key=lambda row: (row['top'], row['x0']))
    if figures and not tables and body and all(a['bottom'] <= b['top'] + 1 for a, b in zip(body, body[1:])):
        # Once the side panels and their captions are accounted for, the
        # remaining prose may be a single column that widens below a picture.
        sequence = ''.join(_text(row['t']) for row in body)
        if (_text(native.get_text_range()).count(sequence) == 1
                and all(not any(x0 < row['x1'] and row['x0'] < x1 and y0 < row['bottom']
                                and row['top'] < y1 for x0, y0, x1, y1 in figures) for row in body)
                and all((check := _verify([r], native, height)) and check[1] for r in body)):
            return [], [(body, [])], []
    prefix = []
    endnote = _table_endnote(body, tables, native, height, middle)
    for row in body:
        if row in endnote:
            continue
        exact = _verify([row], native, height)
        if (any((-1 <= top - row['bottom'] <= 20 or -1 <= row['top'] - bottom <= 20)
                and left - 2 <= row['x0'] < row['x1'] <= right + 2
                for left, top, right, bottom in (table['bounds'] for table in tables))
                and _TABLE_TITLE.match(row['t']) and exact and exact[1]):
            captions.append(row)
            continue
        pieces = row.get('_gutter_parts')
        if (pieces and pieces[0]['x1'] <= middle <= pieces[1]['x0']
                and _text(row['t']) == ''.join(_text(r['t']) for r in pieces)):
            lines = [dict(part, k='body', col=0) for part in pieces]
        else:
            lines = [row]
        for line in lines:
            if line['x0'] < middle < line['x1']:
                # A full-width introduction before the first column pair. A
                # bridging paragraph below the columns needs a different proof.
                earlier = [r for r in body if r['top'] <= line['top']]
                if (line is not row or row.get('_gutter_parts') or
                        any(a['bottom'] > b['top'] + 1 for a, b in zip(earlier, earlier[1:])) or
                        any(r['bottom'] >= y for r in earlier for y in boundaries)):
                    return
                if not exact or not exact[1]:
                    return
                prefix = earlier
                regions.clear()
                continue
            if any(x0 < line['x1'] and line['x0'] < x1 and y0 < line['bottom'] and line['top'] < y1
                   for x0, y0, x1, y1 in boxes):
                return
            if not line.get('_formula_review'):
                check = exact if line is row else _verify([line], native, height)
                if not check or not check[1]:
                    return
            region = bisect_left(boundaries, line['top'])
            regions[region][int(line['x0'] >= middle)].append(line)
    if not regions:
        return
    source = _text(native.get_text_range())
    ordered = []
    for _, sides in sorted(regions.items()):
        for side in sides:
            side.sort(key=lambda r: (r['top'], r['x0']))
            if any(a['bottom'] > b['top'] + 1 for a, b in zip(side, side[1:])):
                return
        ordered.append(sides)
    if endnote:
        ordered.append((list(endnote), []))
    if _attested_order(ordered, source):
        return prefix, ordered, captions
    # Captions and their diagram labels can be painted inside the native
    # paragraph stream. Remove only glyphs whose physical coordinates are in
    # those independently verified regions. Table data stay in their own grid.
    if not figures:
        return
    labels = captions + [r for r in sheet['lines'] if r['k'] == 'caption']
    exclusions = list(boxes) + [(r['x0'] - .5, r['top'] - .5, r['x1'] + .5, r['bottom'] + .5) for r in labels]
    chars, side_text = [], ([], [])
    for i in range(native.count_chars()):
        x0, y0, x1, y1 = native.get_charbox(i)
        x, y = (x0 + x1) / 2, height - (y0 + y1) / 2
        if not any(left <= x <= right and top <= y <= bottom for left, top, right, bottom in exclusions):
            char = native.get_text_range(i, 1)
            chars.append(char)
            side_text[int(x >= middle)].append(char)
    source = _text(''.join(chars))
    if _attested_order(ordered, source):
        return prefix, ordered, captions
    # A compositor can paint complete left/right lines alternately. Keep the
    # existing numbered-section proof and separately verifiable, spaced prose
    # paragraphs available after the figure glyphs have been accounted for.
    from pdf_illustration_flow import row_painted_prose
    if (not tables and len(ordered) == 1 and
            (paragraphs := row_painted_prose(prefix, ordered[0], source, side_text))):
        return prefix, paragraphs, captions
    # A new section can begin underneath both columns. Try a single common
    # blank strip per region; an ordinary line break cannot create one. Accept
    # only a unique split that changes the sequence and matches the source.
    from statistics import median
    alternatives = []
    for index, sides in enumerate(ordered):
        rows = sorted((r for side in sides for r in side), key=lambda r: r['top'])
        threshold = 2 * median(row['bottom'] - row['top'] for row in rows)
        floor = rows[0]['bottom']
        for row in rows[1:]:
            if row['top'] - floor >= threshold:
                before = tuple([r for r in side if r['top'] < row['top']] for side in sides)
                after = tuple([r for r in side if r['top'] >= row['top']] for side in sides)
                if before[1] and after[0]:
                    seq = ordered[:index] + [before, after] + ordered[index+1:]
                    if _attested_order(seq, source):
                        alternatives.append(seq)
            floor = max(floor, row['bottom'])
    if len(alternatives) == 1:
        return prefix, alternatives[0], captions


def _attested_order(regions, source):
    end = 0
    for sides in regions:
        runs = ['']
        for side in sides:
            for row in side:
                if row.get('_formula_review'):
                    runs.append('')
                else:
                    runs[-1] += _text(row['t'])
        for text in filter(None, runs):
            start = source.find(text)
            if start < end or source.find(text, start + 1) >= 0:
                return False
            end = start + len(text)
    return True


def diagram_number(line, native, height):
    """Recover rotated or adjacent numeric labels only within a verified diagram."""
    from pypdfium2 import raw

    printed = _text(line['t'])
    if not re.fullmatch(r'[0-9]{2,6}', printed):
        return
    left, right = line['x0'], line['x1']
    bottom, top = height - line['bottom'], height - line['top']
    tokens = native.get_text_bounded(left, bottom, right, top).split()
    if (not tokens or not all(re.fullmatch(r'[0-9]{1,3}', t) for t in tokens)
            or Counter(''.join(tokens)) != Counter(printed)):
        return
    digits = []
    tilted = False
    for i in range(native.count_chars()):
        x0, y0, x1, y1 = native.get_charbox(i)
        if not (left <= (x0 + x1) / 2 <= right and bottom <= (y0 + y1) / 2 <= top):
            continue
        char = native.get_text_range(i, 1)
        if char and char.isdigit():
            digits.append(char)
            tilted |= abs(raw.FPDFText_GetCharAngle(native, i)) > .05
    if ''.join(digits) == ''.join(tokens) and (len(tokens) > 1 or tilted):
        return '\n'.join(tokens)


def overlapping_numbers(rows, native, height):
    """Separate numeric labels whose rotated characters share row bounds."""
    rows = [r for r in rows if re.fullmatch(r'[0-9]{1,6}', r['t'])]
    while rows:
        group = [rows.pop()]
        for row in group:
            near = [r for r in rows if row['x0'] < r['x1'] and r['x0'] < row['x1']
                    and row['top'] < r['bottom'] and r['top'] < row['bottom']]
            group.extend(near)
            rows = [r for r in rows if r not in near]
        if len(group) < 2:
            continue
        left, top = min(r['x0'] for r in group), min(r['top'] for r in group)
        right, bottom = max(r['x1'] for r in group), max(r['bottom'] for r in group)
        tokens = native.get_text_bounded(left, height - bottom, right, height - top).split()
        saved = ''.join(r['t'] for r in group)
        if (tokens and all(re.fullmatch(r'[0-9]{1,3}', text) for text in tokens)
                and Counter(''.join(tokens)) == Counter(saved)):
            yield group, dict(group[0], t='\n'.join(tokens), x0=left, x1=right, top=top, bottom=bottom, k='caption')


def repair_spacing(sheet, native):
    """A PDFminer backspace can be a positioning glyph. Require exact PDFium text."""
    height = sheet['h']
    rows = []
    for row in sheet['lines']:
        if row.get('k') == 'body' and '\x08' in row['t']:
            bounded = native.get_text_bounded(row['x0'], height - row['bottom'], row['x1'], height - row['top'])
            # Keep every printed character. Only an actual space or the end of a
            # printed line may stand in for this particular positioning code.
            if bounded.strip() and _text(row['t'].replace('\x08', '')) == _text(bounded):
                row = dict(row, t=bounded.strip())
        rows.append(row)
    return dict(sheet, lines=rows) if any(a is not b for a, b in zip(rows, sheet['lines'])) else sheet


def horizontal_panels(artwork, native_boxes, lines, caption, exact, width):
    """A sequence of lettered images under a single printed figure caption."""
    panels = []
    letters = [r['t'].strip() for r in lines if 0 < caption['top'] - r['top'] <= 25
               and re.fullmatch('[a-f]', r['t'].strip())]
    if len(letters) < 2 or sorted(letters) != list('abcdef'[:len(letters)]):
        return ()
    for letter in sorted(letters):
        options = [(row, box) for row in lines if row['t'].strip() == letter
                   and 0 < caption['top'] - row['top'] <= 25 and exact([row])
                   for box in artwork if -2 <= row['top'] - box[3] <= 8
                   and abs((row['x0'] + row['x1'] - box[0] - box[2]) / 2) < (box[2] - box[0]) * .25
                   and any(max(abs(a - b) for a, b in zip(box, peer)) <= 2 for peer in native_boxes)]
        if len(options) != 1:
            return ()
        panels.append(options[0])
    if any(not -width * .025 <= right[0] - left[2] <= width * .12 or abs(a['top'] - b['top']) > 4
           for (a, left), (b, right) in zip(panels, panels[1:])):
        return ()
    left, right = panels[0][1], panels[-1][1]
    span = right[2] - left[0]
    if abs((caption['x0'] + caption['x1'] - left[0] - right[2]) / 2) > span * .15:
        return ()
    return tuple(tuple(box) for _, box in panels)


def partial_illustrated_prose(sheet, page, native):
    """Retain complete native sentences in normal columns around unproved artwork."""
    from atlas import _FIGURE_CAPTION
    from pdf_column_verify import _body, _complete_lines, _verify, gutter
    from pypdfium2 import raw
    from statistics import median

    if sheet.get('_paired_figures') or not any(_FIGURE_CAPTION.match(r['t']) for r in sheet['lines']):
        return
    width, height = sheet['w'], sheet['h']
    if page.get_rotation() or any(abs(a - b) > .2 for a, b in zip(page.get_bbox(), (0, 0, width, height))):
        return
    body = _body(sheet, width, height)
    middle = gutter(body, width)
    if not middle:
        return
    obstacles = [t['bounds'] for t in sheet.get('tables', ())]
    for obj in page.get_objects(max_depth=1):
        if obj.type != raw.FPDF_PAGEOBJ_TEXT:
            x0, bottom, x1, top = obj.get_bounds()
            obstacles.append((x0, height - top, x1, height - bottom))
    printed = _text(native.get_text_range())
    bands = []
    for rows in ([r for r in body if r['x0'] < middle], [r for r in body if r['x0'] >= middle]):
        rows.sort(key=lambda r: (r['top'], r['x0']))
        long_rows = [r for r in rows if .26 * width <= r['x1'] - r['x0'] <= width * .47
                     and len(_text(r['t'])) >= 14 and not _FIGURE_CAPTION.match(r['t'])]
        if len(long_rows) < 4:
            continue
        size = median(r['bottom'] - r['top'] for r in long_rows)
        margin = min(r['x0'] for r in long_rows)
        group = []

        def save():
            if len(group) < 2 or not any(r in long_rows for r in group):
                return
            joined = ''.join(_text(r['t']) for r in group)
            if printed.count(joined) != 1:
                return
            # A flush line may continue an earlier page/paragraph. Keep only
            # material between two original end marks. With a printed indent,
            # preserve a complete paragraph from its first line.
            if (group[0]['x0'] - margin >= .9 * size and re.search(r'[。！？][”’」』）】]*$', joined)):
                bands.append(tuple(group))
            else:
                whole_sentences = _complete_lines(group)
                if whole_sentences:
                    bands.append(whole_sentences)

        for row in rows:
            clear = (row['x0'] >= margin - size * .3 and row['x0'] <= margin + size * 3.5
                     and (row['x1'] <= middle or row['x0'] >= middle)
                     and abs(row['bottom'] - row['top'] - size) <= size * .12
                     and not _FIGURE_CAPTION.match(row['t'])
                     and not any(x0 < row['x1'] and row['x0'] < x1 and y0 < row['bottom']
                                 and row['top'] < y1 for x0, y0, x1, y1 in obstacles))
            check = _verify([row], native, height) if clear else None
            if not check or not check[1]:
                save()
                group = []
                continue
            if group and (not -1 <= row['top'] - group[-1]['bottom'] <= 1.5 * size
                          or row['x0'] - margin >= .9 * size):
                save()
                group = []
            group.append(row)
        save()
    if bands:
        return {'full_coverage': False, 'exact_body': False, 'verified_prose': True,
                'covered_lines': sum(map(len, bands)), 'total_lines': len(body), 'table_count': len(sheet.get('tables', ())),
                'paired_figures': False, 'prose_bands': tuple(bands), 'line_bands': tuple(bands),
                'bands': tuple(tuple(r['t'] for r in band) for band in bands)}
