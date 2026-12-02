"""Identify a ruled note block and return its literal, independently verified lines."""
import re
from statistics import median


_MARKER = re.compile(r'[\[［]([0-9]{1,3})[\]］]')


def _compact(text):
    return ''.join(text.split())


def _bounded(native, line, height):
    return native.get_text_bounded(line['x0'] - .3, height - line['bottom'] - .25,
                                   line['x1'] + .3, height - line['top'] + .5).strip()


def separate_footnotes(rows, page, native, width, height, middle):
    """Return (body rows, notes, native body stream) only for a fully matched footer."""
    from pypdfium2 import raw

    numbered = [r for r in rows if r['top'] > height * .60 and r['x0'] < middle < r['x1']
                and _MARKER.match(r['t'].strip())]
    if not numbered:
        return
    first = min(numbered, key=lambda r: r['top'])
    # A left-aligned, short, horizontal rule separates the body from the notes.
    for obj in page.get_objects(max_depth=1):
        if obj.type != raw.FPDF_PAGEOBJ_PATH:
            continue
        left, low, right, high = obj.get_bounds()
        if (abs(left - first['x0']) <= 3 and high - low <= 2
                and width * .075 <= right - left <= width * .42
                and 1 <= first['top'] - (height - low) <= 16):
            rule = height - low
            break
    else:
        return
    body = [r for r in rows if r['bottom'] < rule]
    notes = sorted((r for r in rows if r['top'] > rule), key=lambda r: r['top'])
    if (not body or len(body) + len(notes) != len(rows) or notes[0] is not first):
        return
    body_size = median(r['bottom'] - r['top'] for r in body)
    note_size = first['bottom'] - first['top']
    if not 0 < note_size <= body_size * .85:
        return
    numbers = []
    previous = None
    for line in notes:
        size = line['bottom'] - line['top']
        if (abs(size - note_size) > max(1, note_size * .15)
                or (previous and not 0 <= line['top'] - previous['bottom'] <= 1.6 * note_size)
                or _compact(_bounded(native, line, height)) != _compact(line['t'])):
            return
        marker = _MARKER.match(line['t'].strip())
        if marker:
            number = int(marker[1])
            if (abs(line['x0'] - first['x0']) > 2 or (numbers and number != numbers[-1] + 1)):
                return
            numbers.append(number)
        elif (not previous or line['x0'] <= first['x0'] + 2
              or line['x0'] > first['x0'] + 4 * size):
            return
        previous = line

    # Some PDF authors paint notes between columns in the native stream. Remove
    # precisely the verified block before attesting the uninterrupted body order.
    source = _compact(native.get_text_range())
    block = ''.join(_compact(line['t']) for line in notes)
    if not block or source.count(block) != 1:
        return

    # Restore raised reference marks to their printed positions. Each source
    # text line must retain all its characters, in order, around the added mark.
    markers = [r for r in body if _MARKER.fullmatch(r['t'].strip())
               and r['bottom'] - r['top'] < body_size * .85]
    if len(markers) != len(numbers) or sorted(int(_MARKER.fullmatch(r['t'].strip())[1]) for r in markers) != numbers:
        return
    joined = {}
    for mark in markers:
        size = mark['bottom'] - mark['top']
        peers = [r for r in body if abs(r['top'] - mark['top']) <= size
                 and r['bottom'] - r['top'] > size * 1.15
                 and r['x0'] - size <= mark['x0'] <= r['x1'] + size
                 and (r['x1'] <= middle and mark['x1'] <= middle
                      or r['x0'] >= middle and mark['x0'] >= middle)]
        if len(peers) != 1:
            return
        row = peers[0]
        if id(row) in joined:
            return
        combined = dict(row, x0=min(row['x0'], mark['x0']), x1=max(row['x1'], mark['x1']))
        text = _bounded(native, combined, height)
        base, tag = _compact(row['t']), mark['t'].strip()
        if ('\n' in text or '\r' in text or text.count(tag) != 1 or _compact(text.replace(tag, '', 1)) != base):
            return
        # Carry the layout extractor's spacing; the independent reader supplies
        # the exact insertion point within that same literal source.
        before = len(_compact(text.split(tag, 1)[0]))
        indices = [i for i, char in enumerate(row['t']) if not char.isspace()]
        offset = indices[before] if before < len(indices) else len(row['t'])
        combined['t'] = row['t'][:offset] + tag + row['t'][offset:]
        joined[id(row)] = combined

    skipped = {id(mark) for mark in markers}
    return [joined.get(id(r), r) for r in body if id(r) not in skipped], notes, source.replace(block, '', 1)
