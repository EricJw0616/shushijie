"""Locate pieces of an old interleaved paragraph on a physical PDF page."""
from contextlib import closing
from functools import lru_cache
import math

import column_evidence as columns
from pdf_column_verify import PDFIUM_LOCK, gutter


def _bounds(boxes):
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _unique(haystack, needle):
    at = haystack.find(needle)
    return at if at >= 0 and haystack.find(needle, at + 1) < 0 else -1


def _grid_matches(page, width, height):
    # The preview includes the physical page's rotation and crop. Historical
    # layouts have no transform for these; decline unsupported coordinate frames.
    return (page.get_rotation() == 0 and
            max(abs(a - b) for a, b in zip(page.get_bbox(), (0, 0, width, height))) < .2 and
            max(abs(a - b) for a, b in zip(page.get_cropbox(), page.get_mediabox())) < .2)


@lru_cache(maxsize=12)
def _read_lines(path, stamp, number, width, height, middle):
    import pypdfium2 as pdfium
    from pypdfium2 import raw

    with PDFIUM_LOCK, closing(pdfium.PdfDocument(path)) as doc:
        if number > len(doc):
            return ()
        with closing(doc[number - 1]) as page, closing(page.get_textpage()) as text:
            if not _grid_matches(page, width, height) or text.count_chars() > 18000:
                return ()
            lines, run = [], []
            # Keep physical line breaks. Some PDFs paint same-baseline columns
            # without a newline, so split a jump across the proven gutter too.
            for index in range(text.count_chars()):
                ch = chr(raw.FPDFText_GetUnicode(text, index))
                if ch.isspace() and ch not in '\r\n':
                    continue
                if ch in '\r\n' or ch in '\0\ufffd' or abs(raw.FPDFText_GetCharAngle(text, index)) > .01:
                    if run:
                        lines.append(run)
                        run = []
                    continue
                x0, y0, x1, y1 = text.get_charbox(index, loose=True)
                box = x0, height - y1, x1, height - y0
                if not (0 <= x0 < x1 <= width and 0 <= box[1] < box[3] <= height):
                    if run:
                        lines.append(run)
                        run = []
                    continue
                if run:
                    prev = run[-1][1]
                    if (x0 < prev[0] - 1 or abs(box[1] - prev[1]) > max(3, (prev[3] - prev[1]) * .6)
                            or (prev[2] <= middle <= x0 and x0 - prev[2] > .018 * width)):
                        lines.append(run)
                        run = []
                run.append((ch, box))
            if run:
                lines.append(run)
    if columns._pdf_stamp(path) != stamp:
        return ()
    return tuple((''.join(ch for ch, _ in run), [box for _, box in run]) for run in lines)


def _match_lines(sheet, lines):
    archive = []
    offset = 0
    for row in columns._body_lines(sheet):
        words = ''.join(row['t'].split())
        archive.append((offset, words, row))
        offset += len(words)
    source = ''.join(words for words, _ in lines)
    located = []
    for words, boxes in lines:
        if len(words) < 3 or _unique(source, words) < 0:
            continue
        left, top, right, _ = _bounds(boxes)
        # Require agreement between the stored layout and the current PDF.
        # An old row may swallow both columns; compare each native line within it.
        matches = [offset + at for offset, old, row in archive
                   if (at := _unique(old, words)) >= 0 and abs(row['top'] - top) < 6
                   and row['x0'] - 3 <= left and right <= row['x1'] + 3]
        if len(matches) == 1:
            located.append((matches[0], words, boxes))
    return ''.join(words for _, words, _ in archive), located


def _locations(text, archive, lines, width, height, middle):
    keep = [i for i, ch in enumerate(text) if not ch.isspace()]
    compact = ''.join(text[i] for i in keep)
    if not compact:
        return []
    base = _unique(archive, compact)
    results = []
    for at, words, boxes in lines:
        if base >= 0:
            start = max(0, at - base)
            end = min(len(compact), at + len(words) - base)
            if end <= start:
                continue
            boxes = boxes[start + base - at:end + base - at]
        else:
            # If the older importer changed some text, show only complete,
            # uniquely proven lines still present verbatim in this paragraph.
            start = _unique(compact, words)
            if len(words) < 8 or start < 0:
                continue
            end = start + len(words)
        x0, y0, x1, y1 = _bounds(boxes)
        side = 'left' if x1 <= middle else 'right' if x0 >= middle else ''
        if not side:
            continue
        start, end = keep[start], keep[end - 1] + 1
        results.append({'start': start, 'end': end, 'text': text[start:end], 'side': side,
                        'box': [round(v / axis, 7) for v, axis in zip((x0, y0, x1, y1), (width, height, width, height))]})
    results.sort(key=lambda piece: (piece['start'], piece['end']))
    # Conflicting sub-ranges cannot provide an unambiguous marker.
    return [piece for i, piece in enumerate(results)
            if (i == 0 or results[i - 1]['end'] <= piece['start'])
            and (i + 1 == len(results) or results[i + 1]['start'] >= piece['end'])]


def attach(path, layout, stamps, page, segments):
    """Decorate the read-only old text. Never supply replacement prose or approval."""
    for segment in segments:
        segment['locations'] = []
    pdf_stamp, layout_stamp = stamps
    if not segments or not path or not pdf_stamp or not layout_stamp or pdf_stamp[2] > layout_stamp[2]:
        return
    try:
        match = columns._joins(layout, layout_stamp[2], layout_stamp[1])[0].get(page)
        if not match:
            return
        sheet = match[1]
        width, height = sheet['w'], sheet['h']
        middle = gutter(columns._body_lines(sheet), width)
        if middle is None or not all(math.isfinite(v) and v > 0 for v in (width, height)):
            return
        lines = _read_lines(path, pdf_stamp, page, width, height, middle)
        if not lines or columns._pdf_stamp(layout) != layout_stamp or columns._pdf_stamp(path) != pdf_stamp:
            return
        archive, verified = _match_lines(sheet, lines)
        for segment in segments:
            segment['locations'] = _locations(segment['original_text'], archive, verified, width, height, middle)
    except (ImportError, OSError, RuntimeError, ValueError):
        # The editor and the link to the physical page remain available.
        return
