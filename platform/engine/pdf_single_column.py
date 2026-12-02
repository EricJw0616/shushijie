"""Attest ordinary PDF text when an old extraction detached numbers from their lines."""
from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import closing
import re

_MARK = re.compile(r'[①-⑳]|\[\d{1,2}\]')
_NUMERIC = re.compile(r'[0-9０-９.,，．:/%％—–+−-]+')
_CHINESE = re.compile(r'[\u3400-\u9fff]')
_PRIVATE = r'\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd'
UNREADABLE = re.compile(r'\(cid:\d+\)|[\ufffd\ufffe\x00-\x08\x0b\x0c\x0e-\x1f' + _PRIVATE + ']')
_FOLIO = re.compile(r'(?:([^|]+)\|(\d{1,5})|(\d{1,5})\|([^|]+))$')


def _text(value):
    return ''.join(value.split())


def _placed(row):
    return (isinstance(row, dict) and isinstance(row.get('t'), str)
            and all(isinstance(row.get(k), (int, float)) for k in ('x0', 'x1', 'top')))


def _lines(rows):
    """Attach separately painted superscript reference markers to their printed line."""
    marks = [r for r in rows if _MARK.fullmatch(r['t'].strip())]
    ordinary = [r for r in rows if r not in marks]
    attached = defaultdict(list)
    for mark in marks:
        hits = [r for r in ordinary if r['top'] - 3 <= mark['top'] <= r['bottom'] + 1
                and r['x0'] - 3 <= mark['x0'] <= r['x1'] + 8]
        if len(hits) != 1:
            return None
        attached[id(hits[0])].append(mark)
    return [(r, attached[id(r)]) for r in ordinary]


def _archive_matches(old, groups):
    """Compare every glyph per original line, including old numbers mislabelled 'header'."""
    content = defaultdict(list)
    for fragment in old:
        if not _placed(fragment):
            return False
        nearby = [(abs(r['top'] - fragment['top']), i) for i, (r, marks) in enumerate(groups)
                  if r['top'] - 2 <= fragment['top'] <= r['bottom'] + .5
                  and fragment['x0'] >= min([r['x0']] + [m['x0'] for m in marks]) - 2
                  and fragment['x1'] <= max([r['x1']] + [m['x1'] for m in marks]) + 2]
        if not nearby:
            return False
        index = min(nearby)[1]
        content[index].append(_text(fragment['t']))
    broken = 0
    for i, (row, markers) in enumerate(groups):
        archived = content[i]
        expected = _text(row['t']) + ''.join(_text(m['t']) for m in markers)
        if Counter(''.join(archived)) != Counter(expected):
            return False
        # Old fragments may omit offset numbers, but their surviving characters
        # must still progress through the same original line in the same order.
        for part in archived:
            stream = iter(_MARK.sub('', expected))
            if not all(char in stream for char in _MARK.sub('', part)):
                return False
        if (len(archived) >= 2 and _CHINESE.search(expected)
                and any(_NUMERIC.fullmatch(part) for part in archived)):
            broken += 1
    return broken >= 2


def _running_heads(doc, number, page, sheet, rows):
    """A small marginal folio accompanied by text repeated at the same place in the book."""
    height = sheet['h']
    heads = [r for r in rows if r['top'] < .12 * height]
    if not heads:
        return []
    numbers = [r for r in heads if r['t'].strip().isdecimal()]
    if not numbers:
        return [] if all(r['x0'] < .32 * sheet['w'] and r['x1'] > .55 * sheet['w'] for r in heads) else None
    if (len(numbers) != 1 or len(heads) > 5
            or len(rows) <= len(heads) or rows[len(heads)]['top'] - max(x['bottom'] for x in heads) < 14):
        return None
    for other in (number - 2, number + 2, number - 1, number + 1):
        if not 1 <= other <= len(doc):
            continue
        with closing(doc[other - 1]) as peer, closing(peer.get_textpage()) as native:
            if peer.get_mediabox() != page.get_mediabox() or peer.get_rotation() != page.get_rotation():
                continue
            for line in heads:
                target = _text(line['t'])
                words = _text(native.get_text_bounded(line['x0'] - 3, height - line['bottom'] + 1,
                                                      line['x1'] + 3, height - line['top'] - 1))
                if line is numbers[0]:
                    if not words.isdecimal() or int(words) - int(target) != other - number:
                        break
                elif words != target:
                    break
            else:
                return heads
    return None


def _footnote_boundary(page, sheet, ordered):
    from pypdfium2 import raw
    h, w = sheet['h'], sheet['w']
    left = min(r['x0'] for r, _ in ordered)
    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH], max_depth=1):
        x0, low, x1, high = obj.get_bounds()
        y = h - low
        if not (h * .65 <= y and high - low <= 2 and abs(x0-left) <= 12 and w * .08 <= x1-x0 <= w * .45):
            continue
        index = next((i for i, (r, _) in enumerate(ordered) if r['top'] > y), len(ordered))
        if index < len(ordered):
            if 1 <= ordered[index][0]['top'] - y <= 18 and _MARK.match(ordered[index][0]['t']):
                return index
            return None
    return len(ordered)


def _physical_gaps(page, native, groups, width, height):
    """Reject a gutter even if both PDF engines painted its columns as a single line."""
    from pypdfium2 import raw
    tops = [r['top'] for r, _ in groups]
    boxes = defaultdict(list)
    for i in range(native.count_chars()):
        char = chr(raw.FPDFText_GetUnicode(native, i))
        if char.isspace() or char == '\x00':
            continue
        x0, low, x1, high = native.get_charbox(i)
        y = height - (low + high) / 2
        index = bisect_left(tops, y + 1) - 1
        if index >= 0 and y <= groups[index][0]['bottom'] + 2:
            boxes[index].append((x0, x1))
    for i, (r, _) in enumerate(groups):
        spans = sorted(boxes[i])
        if not spans:
            return False
        end = spans[0][1]
        for a, b in spans[1:]:
            if a - end > width * .024 and end < width * .78 and a > width * .22:
                return False
            end = max(b, end)
    return True


def _ordered_text(native_body, ordered):
    """Read the complete native sequence, retaining spaces and the printed positions of notes."""
    offset = 0
    result = []
    for row, marks in ordered:
        text = row['t']
        wanted = _text(text)
        tokens = [_text(m['t']) for m in marks]
        length = len(wanted) + sum(map(len, tokens))
        chunk = native_body[offset:offset + length]
        offset += length
        if tokens:
            if len(tokens) != len(set(tokens)) or any(t in wanted or chunk.count(t) != 1 for t in tokens):
                return
            letters = 0
            insertions = []
            for match in _MARK.finditer(chunk):
                if match.group() in tokens:
                    insertions.append((match.start() - letters, match.group()))
                    letters += len(match.group())
            without = chunk
            for token in tokens:
                without = without.replace(token, '', 1)
            if without != wanted:
                return
            positions = [i for i, c in enumerate(text) if not c.isspace()] + [len(text)]
            for i, marker in reversed(insertions):
                text = text[:positions[i]] + marker + text[positions[i]:]
        elif chunk != wanted:
            return
        result.append(dict(row, t=text) if text != row['t'] else row)
    return result if offset == len(native_body) else None


def _proof(doc, number, sheet, previous):
    from pdf_column_verify import _paragraphs
    w, h = sheet['w'], sheet['h']
    if (not (0 < w < h) or abs(w - previous.get('w', 0)) > .2 or abs(h - previous.get('h', 0)) > .2
            or any(s.get(key) for s in (sheet, previous) for key in ('tables', 'ocr', 'layout_review', 'rotation'))
            or any(r.get('k') not in ('body', 'header', 'footer', 'refe') for r in sheet['lines'])):
        return
    rows = sorted(sheet['lines'], key=lambda r:r['top'])
    with closing(doc[number - 1]) as page, closing(page.get_textpage()) as native:
        if page.get_rotation() or any(abs(a-b) > .2 for a,b in zip(page.get_mediabox(), (0, 0, w, h))):
            return
        from pypdfium2 import raw
        if any(True for _ in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=1)):
            return
        heads = _running_heads(doc, number, page, sheet, rows)
        if heads is None:
            return
        ordered = _lines(rows[len(heads):])
        if not ordered or not _archive_matches(previous['lines'], [(r, []) for r in heads] + ordered):
            return
        boundary = _footnote_boundary(page, sheet, ordered)
        if boundary is None:
            return
        body = [r for r, _ in ordered[:boundary]]
        if (len(body) < 5 or any(r['x0'] > w * .34 for r in body) or sum(r['x0'] < .3*w and r['x1'] > .7*w for r in body) < max(5, len(body)/2)
                or any(b['top'] - a['top'] < 7 for a,b in zip(body, body[1:]))
                or not _physical_gaps(page, native, ordered[:boundary], w, h)):
            return
        source = _text(native.get_text_range())
        if any(ord(c) < 32 or c in '\ufffd\ufffe' for c in source) or '(cid:' in source:
            return
        # Folios can be painted at the very end even when printed above the text.
        header = ''.join(_text(r['t']) for r in heads)
        folio = next((_text(r['t']) for r in heads if r['t'].strip().isdecimal()), '')
        no_folio = ''.join(_text(r['t']) for r in heads if not r['t'].strip().isdecimal())
        if source.startswith(header):
            source = source[len(header):]
        elif folio and source.startswith(no_folio) and source.endswith(folio):
            source = source[len(no_folio):-len(folio)]
        else:
            return
        verified = _ordered_text(source, ordered)
        if verified is None:
            return
    notes = verified[boundary:]
    if not notes and any(m for _,m in ordered):
        return
    bands, sections = _paragraphs([], (verified[:boundary],), w / 2)
    return dict(native_flow=True, full_coverage=True, exact_body=True, verified_single_column=True, archive_aligned=True,
                sections=sections, bands=tuple(tuple(r['t'] for r in g) for g in bands),
                line_bands=tuple(tuple(g) for g in bands), prose_bands=(), headers=tuple(heads), footnotes=tuple(notes),
                captions=(), table_count=0, paired_figures=False, covered_lines=boundary, total_lines=boundary,
                archive_lines=tuple(r['t'] for r in previous['lines']))


def verify_single_column_pages(path, old_sheets_by_page):
    """Verify only pages whose archived reader detached numeric runs from ordinary text."""
    if not path or not old_sheets_by_page:
        return {}
    try:
        import atlas
        import pypdfium2 as pdf
        from pdfplumber.utils.exceptions import PdfminerException
        from pdf_column_verify import PDFIUM_LOCK, _stamp
    except ImportError:
        return {}
    try:
        stamp = _stamp(path)
        selected = {n:s for n,s in old_sheets_by_page.items() if type(n) is int and n > 0
                    and isinstance(s, dict) and s.get('page') == n and isinstance(s.get('lines'), (tuple, list))
                    and all(isinstance(s.get(k), (int, float)) for k in ('w', 'h')) and s['lines']
                    and all(_placed(r) for r in s['lines'])
                    and sum(bool(_NUMERIC.fullmatch(_text(r['t']))) for r in s['lines']) >= 2}
        if not selected:
            return {}
        layouts = atlas.layout_pdf(path, page_numbers=set(selected))
        result = {}
        with PDFIUM_LOCK, closing(pdf.PdfDocument(path)) as doc:
            for sheet in layouts:
                n = sheet['page']
                if n in selected and 1 <= n <= len(doc):
                    proof = _proof(doc, n, sheet, selected[n])
                    if proof:
                        result[n] = proof
        return result if _stamp(path) == stamp else {}
    except (OSError, RuntimeError, ValueError, PdfminerException):
        return {}


def _folio(text):
    if match := _FOLIO.fullmatch(_text(text)):
        left, number, first, right = match.groups()
        return left or right, int(number or first)
    return '', 0


def _prose_page(document, sheet):
    """Check native reading order against positioned fragments on ordinary pages."""
    from pypdfium2 import raw

    w, h, number = sheet['w'], sheet['h'], sheet['page']
    if not 0 < w < h or any(sheet.get(k) for k in ('tables', 'non_body', 'layout_review', 'picture_dominant')):
        return None
    fragments = sheet['lines']
    if (len(fragments) > 300 or not fragments or {r.get('col', 0) for r in fragments} != {0}
            or any(r.get('k') not in ('body', 'header', 'footer') for r in fragments)):
        return None
    with closing(document[number - 1]) as page, closing(page.get_textpage()) as native:
        if page.get_rotation() or any(abs(a - b) > .2 for a, b in zip(page.get_mediabox(), (0, 0, w, h))):
            return None
        native_lines = [line.strip() for line in native.get_text_bounded(0, 0, w, h).splitlines() if line.strip()]
        if Counter(_text(''.join(native_lines))) != Counter(_text(''.join(r['t'] for r in fragments))):
            return None
        objects = [obj for obj in page.get_objects(max_depth=1) if obj.type != raw.FPDF_PAGEOBJ_TEXT]
        rules = tuple(obj.get_bounds() for obj in objects if obj.type == raw.FPDF_PAGEOBJ_PATH)
        if len(rules) != len(objects) or len(rules) > 1:
            return None
        division = h
        if rules:
            left, low, right, high = rules[0]
            division = h - low
            if not (h * .60 <= division <= .91 * h and high - low <= 2
                    and w * .08 <= right - left <= w * .45):
                return None
        groups = []
        for row in sorted(fragments, key=lambda r: (r['top'], r['x0'])):
            if row['top'] > division:
                continue
            if not groups or row['top'] >= groups[-1]['bottom'] - 1:
                groups.append(dict(row, fragments=[]))
            group = groups[-1]
            group['fragments'].append(row)
            group['bottom'] = max(group['bottom'], row['bottom'])
            group['x0'] = min(group['x0'], row['x0'])
            group['x1'] = max(group['x1'], row['x1'])
        if not groups or len(groups) > len(native_lines):
            return None
        for group, text in zip(groups, native_lines):
            if Counter(_text(text)) != Counter(_text(''.join(r['t'] for r in group['fragments']))):
                return None
            group['t'] = text
        footnotes = [line for line in native_lines[len(groups):]]
        if bool(rules) != bool(footnotes):
            return None
        if rules and (not footnotes[0].startswith('①') or not any(0 < r['top'] - division <= 18 for r in fragments)):
            return None
        # Running heads can be tagged as body by a legacy import. Require a physical
        # gap and the same heading with its incremented folio on a neighboring page.
        if len(groups) > 1 and groups[0]['top'] < .14 * h and groups[1]['top'] - groups[0]['bottom'] >= 12:
            head = groups[0]
            heading, folio = _folio(head['t'])
            if heading:
                repeated = False
                for peer_number in (number - 2, number + 2, number - 1, number + 1):
                    if not 1 <= peer_number <= len(document):
                        continue
                    with closing(document[peer_number - 1]) as peer, closing(peer.get_textpage()) as peer_native:
                        if peer.get_mediabox() != page.get_mediabox() or peer.get_rotation():
                            continue
                        other = peer_native.get_text_bounded(0, h - head['bottom'] - 1, w, h - head['top'] + 1)
                        if _folio(other) == (heading, folio + peer_number - number):
                            repeated = True
                            break
                if not repeated:
                    return None
                groups.pop(0)
        if (len(groups) < 3 or any(r['x0'] > w * .40 for r in groups)
                or sum(r['x1'] - r['x0'] >= .44 * w for r in groups) < (len(groups) + 1) // 2
                or any(b['top'] - a['top'] < 7 for a, b in zip(groups, groups[1:]))
                or not any(re.search(r'[。！？.!?]', r['t']) for r in groups)
                or not _physical_gaps(page, native, [(r, []) for r in groups], w, h)):
            return None
        if any(all(r.get('k') in ('header', 'footer') for r in group['fragments']) for group in groups):
            if any(group['t'].strip().isdigit() and group['top'] > .85 * h for group in groups[:-1]):
                return None
            groups = [r for r in groups if not all(line.get('k') in ('header', 'footer') for line in r['fragments'])]
        # Some PDFs paint every superscript before their footnote text. Recover
        # that pairing, including a mapped composite marker in a numbered run.
        if footnotes and len(footnotes) % 2 == 0 and 2 <= len(footnotes) // 2 <= 20:
            split = len(footnotes) // 2
            markers, notes = footnotes[:split], footnotes[split:]
            expected = [chr(ord('①') + i) for i in range(split)]
            if (markers[:-1] == expected[:-1] and all(len(line) > 3 and not UNREADABLE.search(line) for line in notes)
                    and re.fullmatch('[' + _PRIVATE + ']+', markers[-1])
                    and sum(row['t'].count(markers[-1]) for row in groups) == 1):
                for row in groups:
                    if re.search(r'[。！？.!?]' + re.escape(markers[-1]) + r'(?:\s|$)', row['t']):
                        row['t'] = row['t'].replace(markers[-1], expected[-1])
                        markers[-1] = expected[-1]
                        break
            if markers == expected:
                footnotes = [mark + text for mark, text in zip(markers, notes)]
        return {'lines': tuple({k: group[k] for k in ('t', 'x0', 'top', 'x1', 'bottom')} for group in groups),
                'footnotes': tuple(footnotes), 'w': w, 'h': h}


def verify_prose_pages(path, page_numbers):
    """Read independently corroborated ordinary body lines from each selected PDF page."""
    try:
        import atlas
        import pypdfium2 as pdf
        from pdfplumber.utils.exceptions import PdfminerException
        from pdf_column_verify import PDFIUM_LOCK, _stamp
    except ImportError:
        return {}
    try:
        before = _stamp(path)
        sheets = atlas.layout_pdf(path, page_numbers=page_numbers)
        result = {}
        with PDFIUM_LOCK, closing(pdf.PdfDocument(path)) as document:
            for sheet in sheets:
                if sheet['page'] <= len(document) and (proof := _prose_page(document, sheet)):
                    result[sheet['page']] = proof
        return result if _stamp(path) == before else {}
    except (OSError, ValueError, RuntimeError, PdfminerException, pdf.PdfiumError):
        return {}
