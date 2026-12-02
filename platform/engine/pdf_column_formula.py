"""Reunite detached exponent digits with a printed formula using two text engines."""
import ctypes
import re

_DIGITS = re.compile(r'[0-9０-９]{1,6}')
_EXPONENT = str.maketrans('0123456789０１２３４５６７８９', '⁰¹²³⁴⁵⁶⁷⁸⁹' * 2)


def _compact(text):
    return ''.join(text.split())


def _formula_text(base, marks, native, height):
    from pypdfium2 import raw

    top = min(row['top'] for row in marks)
    bottom = base['bottom']
    size = base['bottom'] - base['top']
    text, exponent_chars, baselines, raised_baselines = [], [], [], []
    for i in range(native.count_chars()):
        x0, y0, x1, y1 = native.get_charbox(i)
        x, y = (x0 + x1) / 2, height - (y0 + y1) / 2
        if not (base['x0'] - .5 <= x <= base['x1'] + .5 and top - .5 <= y <= bottom + .5):
            continue
        char = native.get_text_range(i, 1)
        if not char or char.isspace():
            continue
        matrix = raw.FS_MATRIX()
        origin_x, origin_y = ctypes.c_double(), ctypes.c_double()
        if (not raw.FPDFText_GetMatrix(native, i, matrix) or abs(matrix.b) > .01 or abs(matrix.c) > .01
                or matrix.a <= 0 or matrix.d <= 0 or not raw.FPDFText_GetCharOrigin(native, i, origin_x, origin_y)):
            return
        font_size = raw.FPDFText_GetFontSize(native, i) * matrix.d
        if font_size < size * .8:
            if (not _DIGITS.fullmatch(char) or not any(
                    r['x0'] - .5 <= x <= r['x1'] + .5 and r['top'] - .5 <= y <= r['bottom'] + .5
                    for r in marks)):
                return
            raised_baselines.append(origin_y.value)
            exponent_chars.append((x, char))
            text.append((x, char, True))
        else:
            baselines.append(origin_y.value)
            text.append((x, char, False))
    # Never turn an ordinary digit into an exponent or move it to a different base.
    if (not baselines or not raised_baselines or max(baselines) - min(baselines) > size * .15
            or not all(.15 * size <= y - max(baselines) <= size for y in raised_baselines)
            or ''.join(c for _, c, raised in text if not raised) != _compact(base['t'])
            or ''.join(c for _, c in sorted(exponent_chars)) !=
               ''.join(_compact(r['t']) for r in sorted(marks, key=lambda r: r['x0']))
            or any(a[0] >= b[0] for a, b in zip(text, text[1:]))):
        return
    source = ''.join(c for _, c, _ in text)
    bounded = native.get_text_bounded(base['x0'] - .5, height - bottom - .5,
                                      base['x1'] + .5, height - top + .5)
    if _compact(bounded) != source:
        return
    glyphs = iter(c.translate(_EXPONENT) if raised else c for _, c, raised in text)
    display = ''.join(c if c.isspace() else next(glyphs) for c in bounded.strip())
    return dict(base, top=top, t=bounded.strip(), source_text=bounded.strip(), _formula_display=display)


def table_formula_rows(body, middle, native, height):
    """Split fused column pairs before placing a superscript, never across the gutter."""
    rows = []
    for row in body:
        parts = row.get('_gutter_parts')
        if (parts and parts[0]['x1'] <= middle <= parts[1]['x0']
                and _compact(row['t']) == ''.join(_compact(part['t']) for part in parts)):
            rows.extend(dict(part, k='body', col=0) for part in parts)
        else:
            rows.append(row)
    marks = [row for row in rows if _DIGITS.fullmatch(_compact(row['t']))]
    bases = [row for row in rows if re.search('[=＝]', row['t']) and not row['x0'] < middle < row['x1']]
    groups = {}
    for mark in marks:
        possible = []
        for base in bases:
            size = base['bottom'] - base['top']
            if (.35 * size <= mark['bottom'] - mark['top'] <= .78 * size
                    and 0 < base['top'] - mark['top'] <= size * .8
                    and base['top'] < mark['bottom'] < base['top'] + .7 * size
                    and base['x0'] <= mark['x0'] < mark['x1'] <= base['x1'] + 1):
                possible.append(base)
        if len(possible) == 1:
            groups.setdefault(id(possible[0]), []).append(mark)
    if not groups:
        return body
    consumed = {id(mark) for group in groups.values() for mark in group}
    result = []
    for row in rows:
        if id(row) in consumed:
            continue
        group = groups.get(id(row))
        if group:
            replacement = _formula_text(row, group, native, height)
            if replacement:
                row = replacement
            else:
                # The location is known even if the readings disagree. Keep the
                # physical evidence; no unverified formula text enters the body.
                top = min(r['top'] for r in group)
                row = dict(row, top=top, _formula_review={
                    'kind': 'formula', 'text': row['t'], 'box': [row['x0'], top, row['x1'], row['bottom']],
                    'marks': [r['t'] for r in group]})
        result.append(row)
    return result
