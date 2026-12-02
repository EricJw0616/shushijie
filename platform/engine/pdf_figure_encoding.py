"""Locate unmapped font glyphs inside a captioned, layered vector figure."""
import re


_CID_LINE = re.compile(r'(?:\s*\(cid:\d{1,5}\))+\s*')


def encoded_layers(base, artwork, native_boxes, lines, caption, native, height):
    """Return the printed figure boundary and raw labels, never inferred Unicode."""
    # A stack of centered, nested-width bands with a caption under the base.
    # Only accept boundaries independently supplied by both PDF engines.
    layers = [base]
    while len(layers) < 16:
        left, top, right, _ = layers[0]
        adjacent = [box for box in artwork if -.5 <= top - box[3] <= 8
                    and left < box[0] < box[2] < right
                    and abs((box[0] + box[2] - left - right) / 2) <= 4
                    and any(max(abs(a - b) for a, b in zip(box, other)) <= 2 for other in native_boxes)]
        if len(adjacent) != 1:
            break
        layers.insert(0, adjacent[0])
    if len(layers) < 2:
        return
    box = [base[0], layers[0][1], base[2], base[3]]
    entries = [r for r in lines if r['x0'] < box[2] and r['x1'] > box[0]
               and r['top'] < box[3] and r['bottom'] > box[1]]
    if not entries:
        return
    occupied = set()
    for row in entries:
        inside = [i for i, (x0, top, x1, bottom) in enumerate(layers)
                  if x0 - .5 <= row['x0'] < row['x1'] <= x1 + .5
                  and top - .5 <= row['top'] < row['bottom'] <= bottom + .5]
        if len(inside) != 1 or not _CID_LINE.fullmatch(row['t']):
            return
        codes = [int(s) for s in re.findall(r'\(cid:(\d+)\)', row['t'])]
        # Some unmapped subset fonts expose the numeric CID itself as Unicode
        # in PDFium. Match that inventory at this location without treating
        # the resulting arbitrary code points as the printed characters.
        sample = native.get_text_bounded(row['x0'] - .2, height - row['bottom'] - .2,
                                         row['x1'] + .2, height - row['top'] + .2)
        if list(map(ord, sample)) != codes:
            return
        occupied.add(inside[0])
    if len(occupied) == len(layers):
        return dict(caption=caption['t'], box=box, labels=[],
                    lines=[{k: r[k] for k in ('t', 'x0', 'top', 'x1', 'bottom')} for r in entries]), entries
