"""Check stored quotations against side-by-side lines on older PDF imports."""
import collections
import hashlib
import os
import re
import unicodedata
from functools import lru_cache
from threading import Lock

import engine_bridge as E
import store
from pdf_column_verify import COLUMN_ORDER_VERSION, interleaved_runs as _page_runs


@lru_cache(maxsize=12)
def _joins(path, mtime, size):
    result, sparse, gutters = {}, {}, {}
    statuses = {'resolved': [], 'partial': [], 'unresolved': [], 'anchors': {}}
    for page in store.iter_jsonl(path):
        if not isinstance(page, dict) or type(page.get('page')) is not int:
            continue
        status = page.get('column_order')
        if status == 'verified' and page.get('column_order_version') != COLUMN_ORDER_VERSION:
            # The old reader already reordered its saved rows. Recover their physical
            # baselines to check whether any of the *published* prose crosses a gutter.
            body = [dict(line, col=0) for line in page.get('lines', ()) if line.get('k') == 'body']
            scan = dict(page, column_order='', lines=sorted(body, key=lambda line: (line.get('top', 0), line.get('x0', 0))))
            runs = _page_runs(scan)
            result[page['page']] = runs, page
            statuses.setdefault('historical', []).append(page['page'])
        elif status in ('verified', 'partial', 'unresolved'):
            statuses['resolved' if status == 'verified' else status].append(page['page'])
            if status != 'verified' and (not page.get('layout_review') or page.get('column_review_partition')):
                result[page['page']] = None, page
        elif runs := _page_runs(page):
            number = page['page']
            result[number] = runs, page
            gutters[number] = _gutter_fraction(page, 3)
        elif (not status and any(re.match(r'^图\s*\d+', line.get('t') or '') for line in page.get('lines', ()))
              and (len({line.get('col', 0) for line in page['lines'] if line.get('k') == 'body'}) > 1
                   or any(_CID.search(line.get('t') or '') for line in page['lines']))):
            # Historical column numbers say nothing about labels inside a diagram.
            result[page['page']] = None, page
        elif runs := _page_runs(page, min_pairs=1):
            sparse[page['page']] = (runs, page)
    # One short pair in isolation can be a form label or caption. Check that the
    # same physical gutter recurs on nearby pages before treating it as columns.
    for number, (runs, page) in sparse.items():
        middle = _gutter_fraction(page, 1)
        matches = sum(abs(other - number) <= 8 and abs(gutter - middle) <= .045
                      for other, gutter in gutters.items())
        if matches >= 2:
            result[number] = runs, page
    return result, statuses


def _gutter_fraction(page, minimum):
    from pdf_column_verify import gutter
    lines = [line for line in page['lines'] if line.get('k') == 'body' and isinstance(line.get('t'), str)]
    return gutter(lines, page['w'], min_pairs=minimum) / page['w']


def _layout_path(book):
    return os.path.join(E.RAW, os.path.basename(book) + '.layout.jsonl') if isinstance(book, str) and book else ''


def _mixed(runs, quote):
    if not runs or not isinstance(quote, str):
        return False
    needle = ''.join(quote.split())
    rows, columns, boundaries, crossed_text = runs
    if len(needle) < 8 or any(needle in column for column in columns):
        return False
    index = rows.find(needle)
    return ((index >= 0 and any(index + 2 <= cut <= index + len(needle) - 2 for cut in boundaries))
            or any(s in needle for s in crossed_text))


def mixed_columns(book, segment, quote):
    page = segment.get('source_page')
    if not isinstance(book, str) or not book or not isinstance(page, int) or not quote:
        return ''
    if segment.get('source_method') == 'pdf_native_columns':
        return ''
    path = _layout_path(book)
    try:
        stat = os.stat(path)
        detected = _joins(path, stat.st_mtime_ns, stat.st_size)[0].get(page)
    except OSError:
        return ''
    if detected and _mixed(detected[0], quote):
        return 'PDF 第 %d 页的这段摘录接上了相邻栏的文字。请对照原页分别按栏阅读，重新整理这段文字后再使用。' % page
    return ''


_NATIVE_HEADING = re.compile(r'^\d{1,3}(?:[.．]\d{1,3}){1,5}\s+\S')
_VERIFIED_HEADING = re.compile(r'^\d{1,3}[A-Za-z]?(?:[.．]\d{1,3}){1,5}\s+\S')
_PAGE_ANCHOR = re.compile(r'^pdf-column-([1-9][0-9]{0,5})-([a-f0-9]{24})$')
_UNREADABLE = re.compile(r'\(cid:\d+\)|\ufffd|[\x00-\x08\x0b\x0c\x0e-\x1f]')
_SENTENCE_END = re.compile(r'[。！？]+[”’」』）】]*')
_ASCII_WORD = re.compile(r'[a-zA-Z0-9]')
_VERIFY_LOCK = Lock()


def _stamp(path):
    stat = os.stat(path)
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def _paragraphs(page, columns, keep_headings=False):
    import wash

    result = []
    for column, lines in sorted(columns.items()):
        heading, body = '', []

        def append_paragraphs():
            for index, text in enumerate(wash.segment(wash.join_to_paras(body), lo=70, hi=260) or ([heading] if keep_headings and heading else [])):
                if not text.strip():
                    continue
                position = len(result) + 1
                version = hashlib.sha256(f'{column}:{position}:{heading}:{text}'.encode()).hexdigest()[:24]
                result.append({'id': f'pdf-column-{page}-{version}', '篇': heading,
                               '段': position, '文本': text, 'source_page': page,
                               'source_method': 'pdf_native_columns'})
                if keep_headings and heading and text != heading and index == 0:
                    result[-1]['source_heading'] = heading

        for line in lines:
            if _NATIVE_HEADING.match(line):
                append_paragraphs()
                heading, body = line, []
            else:
                body.append(line)
        append_paragraphs()
    return tuple(result)


def _body_lines(sheet):
    width = sheet['w']
    return [line for line in sheet['lines'] if isinstance(line, dict) and line.get('k') == 'body' and
            isinstance(line.get('t'), str) and line['t'].strip() and
            all(isinstance(line.get(k), (int, float)) for k in ('x0', 'x1', 'top')) and
            not (len(line['t'].strip()) <= 4 and (line['x0'] >= width * .90 or line['x1'] <= width * .10))]


def _reordered_page(sheet):
    """Re-order already extracted native lines using the current ingestion geometry."""
    import atlas

    if any(sheet.get(k) for k in ('tables', 'non_body', 'layout_review', 'picture_dominant', 'ocr')):
        return ()
    lines = _body_lines(sheet)
    if any(_UNREADABLE.search(line['t']) for line in lines):
        return ()
    columns = atlas._portrait_columns([dict(line, text=line['t']) for line in lines], sheet['w'], sheet['h'])
    if not columns:
        return ()
    text = {key: [line['t'].strip() for line in values] for key, values in columns.items()}
    return _paragraphs(sheet['page'], text, keep_headings=True)


@lru_cache(maxsize=8)
def _verify_pdf(path, fingerprint, pages, prefer_paragraphs=False):
    from pdf_column_verify import verify_pages

    try:
        checked = verify_pages(path, pages, prefer_paragraphs=True) if prefer_paragraphs else verify_pages(path, pages)
        return checked if _pdf_stamp(path) == fingerprint else {}
    except (ImportError, OSError, RuntimeError, ValueError):
        return {}


@lru_cache(maxsize=8)
def _verify_single_columns(pdf, pdf_stamp, layout, layout_stamp, numbers):
    """Verify the original and the archived glyph positions against the same page."""
    try:
        from pdf_single_column import verify_single_column_pages
        selected = _joins(layout, *layout_stamp[:2])[0]
        old = {page: selected[page][1] for page in numbers}
        proofs = verify_single_column_pages(pdf, old)
        if _pdf_stamp(pdf) == pdf_stamp and _stamp(layout) == layout_stamp:
            return proofs
    except (ImportError, OSError, ValueError, RuntimeError):
        pass
    return {}


def _pdf_stamp(path):
    stat = os.stat(path)
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def verified_original_quote(code, page, quote):
    """Return whether the current physical PDF proves this contiguous excerpt."""
    if type(page) is not int or page < 1 or not (needle := ''.join((quote or '').split())):
        return False
    path = store.original_pdf(code)
    if not path:
        return False
    try:
        with _VERIFY_LOCK:
            stamp = _pdf_stamp(path)
            for paragraphs in (True, False):
                proof = _verify_pdf(path, stamp, (page,), paragraphs).get(page)
                if not proof:
                    book = (E.book_json(code) or {}).get('book')
                    layout = _layout_path(book)
                    if layout and os.path.isfile(layout):
                        layout_stamp = _stamp(layout)
                        if page in _joins(layout, *layout_stamp[:2])[0]:
                            proof = _verify_single_columns(path, stamp, layout, layout_stamp, (page,)).get(page)
                if proof and any(needle in ''.join(''.join(band).split()) for band in proof['bands']):
                    return True
                if proof and proof.get('native_flow'):
                    break
    except OSError:
        return False
    return False


def _positioned_lines_match_archive(proof, sheet):
    # Older PDF readers split raised markers and range symbols from their lines.
    # Check archived characters both across the page and at each original line.
    saved = [r for r in sheet.get('lines', ()) if r.get('k') in ('body', 'column_pending', 'refe')
             and isinstance(r.get('t'), str) and all(isinstance(r.get(k), (int, float)) for k in ('x0', 'x1', 'top'))]
    verified = [row for band in proof['line_bands'] for row in band] + list(proof.get('footnotes', ()))

    archived_ocr = any('ocr_score' in line for line in saved)

    def letters(lines):
        chars = unicodedata.normalize('NFKC', ''.join(''.join(r['t'].split()) for r in lines))
        # Older OCR lost punctuation (e.g. 、 at the end of a line). Words and
        # numbers must still match at the physical position. Publish the native PDF.
        return collections.Counter(c for c in chars if not (archived_ocr and unicodedata.category(c).startswith('P')))

    if not verified or any(not isinstance(row.get('t'), str) or not all(isinstance(row.get(k), (int, float))
                               for k in ('x0', 'x1', 'top', 'bottom')) for row in verified):
        return False
    if archived_ocr and proof.get('full_coverage') and proof.get('native_flow'):
        # OCR sometimes starts exactly at the title and misses the section
        # number to its left. Require the whole printed title at the same
        # baseline/right edge and a separate physical space for the number.
        titles = proof.get('sections', {})
        for row in verified:
            if row['t'] not in titles:
                continue
            number = re.fullmatch(r'(\d+(?:[.．]\d+)+)\s+(.{5,})', row['t'].strip())
            if not number:
                continue
            size = row['bottom'] - row['top']
            exact = [r for r in saved if 'ocr_score' in r and abs(r['top'] - row['top']) <= size * .3
                     and abs(r['x1'] - row['x1']) <= size * .5
                     and size <= r['x0'] - row['x0'] <= size * (len(number[1]) + 1)
                     and ''.join(r['t'].split()) == ''.join(number[2].split())]
            if len(exact) == 1:
                saved.append(dict(row, t=number[1], x1=exact[0]['x0']))
    if letters(verified) - letters(saved):
        return False
    for row in verified:
        beside = [r for r in saved if r['top'] < row['bottom'] + 2 and r.get('bottom', r['top'] + 8) > row['top'] - 2
                  and r['x0'] < row['x1'] + 2 and r['x1'] > row['x0'] - 2]
        if letters((row,)) - letters(beside):
            return False
    return True


def _proof_matches_layout(proof, previous, sheet=None):
    if proof.get('verified_single_column') and proof.get('archive_aligned'):
        # This verifier checks the original and archived glyph runs, including
        # digits in the old margin/header classification.
        return True
    lines = [''.join(text.split()) for band in proof['bands'] for text in band]
    if proof.get('native_flow'):
        # Published superscripts may be separate archived PDF lines.
        if proof.get('archive_lines'):
            lines = [''.join(text.split()) for text in proof['archive_lines']]
        if lines and all(line and line in previous[0] for line in lines):
            return True
        return bool(sheet and proof.get('line_bands') and _positioned_lines_match_archive(proof, sheet))
    if len([line for line in lines if len(line) >= 12]) >= 4 and all(line and line in previous[0] for line in lines):
        return True
    return bool(sheet and proof.get('line_bands') and _positioned_lines_match_archive(proof, sheet))


def _retain_existing_anchors(rows, proof):
    """Retain old IDs only when their text and headings reproduce every verified glyph in order."""
    if not rows or any(line.strip().isdecimal() for band in proof['bands'] for line in band):
        return []
    bands = [''.join(''.join(band).split()) for band in proof['bands']]
    published = []
    for row in rows:
        if not any(''.join(row['文本'].split()) in band for band in bands):
            return []
        if heading := row.get('source_heading'):
            digest = hashlib.sha256(('heading:' + row['id']).encode()).hexdigest()[:24]
            published.append(dict(row, id=f"pdf-column-{row['source_page']}-{digest}", 文本=heading))
        published.append(row)
    actual = ''.join(''.join(row['文本'].split()) for row in published)
    return published if actual == ''.join(bands) else []


def _join_band(lines):
    parts, previous = [], ''
    for text in lines:
        text = text.strip()
        if not text:
            continue
        if previous and (previous.isdecimal() or text.isdecimal()
                         or (_ASCII_WORD.fullmatch(previous[-1]) and _ASCII_WORD.fullmatch(text[0]))):
            parts.append('\n')
        parts.append(text)
        previous = text
    return ''.join(parts)


def _verified_blocks(bands):
    for band in bands:
        heading, lines = '', []
        for line in band:
            if _VERIFIED_HEADING.match(line):
                if heading or lines:
                    yield heading, lines
                heading, lines = line, []
            else:
                lines.append(line)
        if heading or lines:
            yield heading, lines


def _verified_rows(page, proof, partial):
    """Keep independent bands separate and retain their verified glyphs."""
    rows = []
    for band_index, (heading, lines) in enumerate(_verified_blocks(proof['bands'])):
        text = _join_band(lines)
        ends = [m.end() for m in _SENTENCE_END.finditer(text)]
        if partial and not proof.get('verified_prose'):
            if not ends:
                continue
            # A local band may begin or end in the middle of a sentence.
            text = text[0 if heading else ends[0]:ends[-1]].strip()
            if len(text) < 16:
                continue
        start = 0
        cuts = [m.end() for m in _SENTENCE_END.finditer(text)] + [len(text)]
        chunks = []
        end = 0
        for boundary in cuts:
            if end > start and boundary - start > 360:
                chunks.append(text[start:end])
                start = end
            end = boundary
        if text[start:].strip():
            chunks.append(text[start:])
        if heading and (not partial or proof.get('verified_prose')):
            chunks = [heading, *chunks]
        for index, chunk in enumerate(chunks):
            version = hashlib.sha256(f'verified:{band_index}:{index}:{heading}:{chunk}'.encode()).hexdigest()[:24]
            rows.append({'id': f'pdf-column-{page}-{version}', '文本': chunk,
                         '篇': heading, '段': len(rows) + 1, 'source_page': page,
                         'source_method': 'pdf_native_columns',
                         **({'source_partial_page': True} if partial else {})})
    return rows


def _chapter_metadata(group):
    base = group[0][1]
    metadata = {key: base[key] for key in ('篇序', '篇', '书', 'source_kind', 'source_chapters', 'chapter_status')
                if key in base}
    chapters = {row['篇']: row.get('篇序') for _, row in group if row.get('篇')}
    for _, row in group:
        chapters.update({item['title']: item['order'] for item in row.get('source_chapters') or []})
    if len(chapters) > 1:
        metadata.update(chapter_status='crossing',
                        source_chapters=[{'title': title, 'order': order} for title, order in chapters.items()])
    return metadata


def _flow_rows(page, proof, group, book):
    """A complete native flow supplies paragraph boundaries, including turns across columns."""
    known = {}
    for _, source in group:
        if source.get('篇'):
            known[''.join(source['篇'].split())] = (source['篇'], source.get('篇序'))
        for chapter in source.get('source_chapters', ()):
            known[''.join(chapter['title'].split())] = (chapter['title'], chapter['order'])
    chapter, order = next(iter(known.values()), ('正文', None))
    heading = chapter
    rows = []
    sections = {''.join(label.split()): title for label, title in (proof.get('sections') or {}).items()}
    for position, band in enumerate(proof['bands'], start=1):
        text = _join_band(band)
        key = ''.join(text.split())
        if key in sections:
            heading = sections[key]
            chapter, order = known.get(''.join(heading.split()), (heading, None))
            if order is None and (number := re.match(r'[\d.．]+', heading)):
                # An older book may index only a parent section. Keep the most specific one.
                number = number.group().replace('．', '.')
                parents = [(len(m.group()), entry) for k, entry in known.items()
                           if (m := re.match(r'[\d.．]+', k)) and number.startswith(m.group().replace('．', '.') + '.')]
                if parents:
                    chapter, order = max(parents, key=lambda pair: pair[0])[1]
        elif key in known:
            chapter, order = known[key]
            heading = chapter
        token = hashlib.sha256(f'native-flow:{position}:{text}'.encode()).hexdigest()[:24]
        rows.append({'id': f'pdf-column-{page}-{token}', '文本': text, '字数': sum('\u3400' <= c <= '\u9fff' for c in text),
                     '书': book, '篇': chapter, '段': position, 'source_page': page,
                     'source_heading': heading, 'source_method': 'pdf_native_columns', 'source_native_flow': True,
                     **({'篇序': order} if order is not None else {})})
    if rows and proof.get('footnotes'):
        rows[0]['source_page_footnotes'] = [note['t'] for note in proof['footnotes']]
    return rows


def figure_locations(sheet, regions, *, labels=False):
    """Project PDF point coordinates and readable figure labels to the original-page viewer."""
    width, height = sheet.get('w'), sheet.get('h')
    if not width or not height:
        return []
    result = []
    for region in regions:
        caption, box = region.get('caption'), region.get('box')
        if (not isinstance(caption, str) or not isinstance(box, (tuple, list)) or len(box) != 4
                or any(type(v) not in (int, float) for v in box)
                or not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height)):
            continue
        item = {'caption': caption, 'box': [round(v / size, 7) for v, size in zip(box, (width, height, width, height))]}
        if labels:
            item['labels'] = [label for label in region.get('labels', ())
                              if isinstance(label, str) and label.strip() and not _UNREADABLE.search(label)]
        result.append(item)
    return result


def _page_elements(rows, proof, sheet):
    if rows:
        if proof.get('captions'):
            rows[0]['source_page_captions'] = [c['t'] for c in proof['captions']]
        if proof.get('table_count'):
            rows[0]['source_page_table_count'] = proof['table_count']
        if proof.get('figure_encodings'):
            rows[0]['source_page_figure_encodings'] = figure_locations(sheet, proof['figure_encodings'])
        if proof.get('figure_regions'):
            rows[0]['source_page_illustrations'] = figure_locations(sheet, proof['figure_regions'], labels=True)
    return rows


def _is_printed_header(text, lines):
    """Match consecutive header lines in one physical column, apart from a neighboring page number."""
    found = 0
    for start, first in enumerate(lines):
        value, previous = '', first
        for row in lines[start:]:
            if row['x0'] >= first['x1'] or first['x0'] >= row['x1']:
                continue
            if row['top'] - previous['bottom'] > first['bottom'] - first['top']:
                break
            value += ''.join(row['t'].split())
            if value == text:
                found += 1
                break
            if not text.startswith(value):
                break
            previous = row
    return found == 1


def _place_corrections(rows, decisions, proof=None):
    """Place exact, unique editorial spans in the physical flow without losing the rest of the page."""
    confirmed = [(old, entry) for old, entry in decisions.values() if entry['status'] == 'confirmed']
    if not confirmed:
        return rows
    from column_review import _confirmed
    page = rows[0]['source_page']
    native = ''.join(row['文本'] for row in rows)
    positions = [i for i, ch in enumerate(native) if not ch.isspace()]
    letters = ''.join(native[i] for i in positions)
    edits, header_decisions = [], []
    headers = (proof or {}).get('headers', ())
    for old, entry in confirmed:
        # A full stop at an editorial line break can have been intentionally removed.
        # Any change to words or numbers needs a separate editorial decision.
        reference = entry.get('_source_match', entry['text'])
        lines = [''.join(line.split()) for line in reference.splitlines() if line.strip()]
        if not lines or sum(map(len, lines)) > len(letters):
            return []
        pattern = re.compile('。?'.join(map(re.escape, lines)))
        match = pattern.search(letters)
        if match is None and _is_printed_header(''.join(lines), headers):
            # An earlier correction may have explicitly retained only a running
            # header. Keep the user's text and ID, but never offer it as prose.
            header_decisions.append(dict(_confirmed(old, entry), source_role='header', source_kind='header'))
            continue
        if match is None or pattern.search(letters, match.start() + 1):
            return []
        edits.append((positions[match.start()], positions[match.end() - 1] + 1, _confirmed(old, entry)))
    edits.sort(key=lambda item: item[0])
    if any(previous[1] > following[0] for previous, following in zip(edits, edits[1:])):
        return []
    offset, result = 0, []
    chapters = collections.defaultdict(dict)
    for row in rows:
        stop = offset + len(row['文本'])
        cursor = offset

        def keep(start, end):
            text = native[start:end]
            if not text.strip():
                return
            if (start, end) == (offset, stop):
                result.append(row)
                return
            digest = hashlib.sha256(f"slice:{row['id']}:{start-offset}:{end-offset}".encode()).hexdigest()[:24]
            result.append(dict(row, id=f'pdf-column-{page}-{digest}', 文本=text,
                               字数=sum('\u3400' <= ch <= '\u9fff' for ch in text)))
        for start, end, correction in edits:
            if end <= offset or start >= stop:
                continue
            keep(cursor, max(start, cursor))
            if row.get('source_native_flow') and row.get('篇'):
                chapters[correction['id']].setdefault(row['篇'], row.get('篇序'))
            if start >= offset:
                merged = {**row, **correction, 'source_method': 'pdf_native_columns',
                          'source_heading': row.get('source_heading') or row.get('篇', '')}
                if row.get('source_native_flow'):
                    for key in ('篇', '篇序', 'source_chapters', 'chapter_status'):
                        merged.pop(key, None)
                        if key in row:
                            merged[key] = row[key]
                result.append(merged)
            cursor = max(cursor, end)
        keep(min(cursor, stop), stop)
        offset = stop
    for item in result:
        members = chapters.get(item['id'], {})
        if len(members) > 1:
            item.update(chapter_status='crossing', source_chapters=[{'title': title, 'order': order}
                        for title, order in members.items()])
    if rows[0].get('source_page_footnotes'):
        footnotes = rows[0]['source_page_footnotes']
        result = [{k: v for k, v in row.items() if k != 'source_page_footnotes'} for row in result]
        result[0]['source_page_footnotes'] = footnotes
    return header_decisions + result


def _partitioned_flow(page, proof, group, book, sheet):
    """Insert only unresolved formulas into their place between verified paragraphs."""
    if not (proof.get('complete_partition') and proof.get('native_flow') and proof.get('review_regions')):
        return []
    width, height = sheet.get('w'), sheet.get('h')
    rows = _flow_rows(page, proof, group, book)
    if not rows or not width or not height:
        return []
    gaps = collections.defaultdict(list)
    for region in proof['review_regions']:
        box, position, text = region.get('box'), region.get('before_band'), region.get('text')
        if (region.get('kind') != 'formula' or not isinstance(text, str) or not text.strip()
                or type(position) is not int or not 0 <= position <= len(rows)
                or not isinstance(box, (tuple, list)) or len(box) != 4
                or not all(type(x) in (int, float) for x in box)
                or not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height)):
            return []
        normalized = [round(x / size, 7) for x, size in zip(box, (width, height, width, height))]
        marks = [str(mark) for mark in region.get('marks', ())]
        token = hashlib.sha256(f'formula:{normalized}:{text}:{marks}'.encode()).hexdigest()[:24]
        prev = rows[max(0, position - 1)]
        gaps[position].append({'id': f'pdf-column-{page}-{token}', '书': book, '篇': prev['篇'],
                               'source_heading': prev.get('source_heading'), '段': position + 1,
                               **({'篇序': prev['篇序']} if '篇序' in prev else {}),
                               '文本': text, 'source_page': page, 'source_method': 'pdf_native_columns',
                               'source_layout_suspect': True, 'source_layout_issue': 'mixed_columns',
                               'source_formula_box': normalized, 'source_formula_marks': marks})
    result = []
    for i, row in enumerate(rows):
        result.extend(gaps[i])
        result.append(row)
    result.extend(gaps[len(rows)])
    return _page_elements(result, proof, sheet)


def _saved_page_proof(sheet, proof):
    """Match the newly proven page against the upload's retained pre-correction lines."""
    archive = ''.join(''.join(line['t'].split()) for line in sheet['lines']
                      if line.get('k') in ('body', 'column_pending') and isinstance(line.get('t'), str))
    return _proof_matches_layout(proof, (archive,), sheet)


_CID = re.compile(r'\(cid:\d+\)')


def _continue_printed_sections(rows, proofs, layouts):
    """Carry a printed heading across an evidenced page break at an open sentence."""
    by_page = collections.defaultdict(list)
    for index, row in enumerate(rows):
        n = row.get('source_page')
        if n in proofs and row.get('source_native_flow'):
            by_page[n].append(index)
    for n, following in by_page.items():
        previous = by_page.get(n - 1)
        if not previous:
            continue
        old, new = proofs[n - 1], proofs[n]
        if not all(p.get('full_coverage') and p.get('line_bands') for p in (old, new)):
            continue
        end, start = rows[previous[-1]], rows[following[0]]
        heading = end.get('source_heading')
        if not heading or heading not in old.get('sections', {}).values():
            continue
        last, first = old['line_bands'][-1][-1], new['line_bands'][0][0]
        if not all(k in line for line in (last, first) for k in ('x0', 'x1', 'top', 'bottom', 'col')):
            continue
        text = end['文本'].rstrip()
        opening = start['文本'].lstrip()
        if (end.get('column_review_status') or start.get('column_review_status') or
                not text.endswith(last['t'].strip()) or not opening.startswith(first['t'].strip()) or
                not text or not opening or re.search(r'[。！？.!?：:；;”’）】]$', text)
                or re.match(r'^(?:[①-⑳（(]|[0-9]+[.、])', opening)
                or _VERIFIED_HEADING.match(opening) or opening in new.get('sections', {})):
            continue
        size = first['bottom'] - first['top']
        margin = min(r['x0'] for band in new['line_bands'] for r in band if r.get('col') == first['col'])
        edge = max(r['x1'] for band in old['line_bands'] for r in band if r.get('col') == last['col'])
        if (last['bottom'] < layouts[n-1][1]['h'] * .78 or first['top'] > layouts[n][1]['h'] * .22
                or first['x0'] > margin + .45 * size or last['x1'] < edge - 1.3 * size):
            continue
        for index in following:
            row = rows[index]
            if row.get('column_review_status') or row.get('source_heading') != start.get('source_heading'):
                break
            if row['文本'] in new.get('sections', {}):
                break
            current = dict(row, 篇=end['篇'], source_heading=heading)
            current.pop('篇序', None)
            if '篇序' in end:
                current['篇序'] = end['篇序']
            rows[index] = current


def _figure_encoding_anchors(group, sheet, proof):
    """Bind old encoding flags to the printed diagram that contains every unreadable glyph."""
    if not proof.get('full_coverage') or not proof.get('native_flow') or not proof.get('figure_encodings'):
        return set()
    flagged = [row for _, row in group if row.get('source_layout_suspect')]
    if (not flagged or any(row.get('source_layout_issue') != 'formula_or_encoding' or not row.get('id')
                           or not _CID.search(row.get('文本', '')) for row in flagged)):
        return set()
    # Match glyphs from the actual *published* old paragraphs as well as the
    # archived layout. A similarly named or numbered figure on another page is
    # not evidence for removing a formula warning in this text.
    raw = ''.join(r.get('文本', '') for _, r in group)
    if _UNREADABLE.search(_CID.sub('', raw)):
        return set()
    # Old layouts store three printed coordinates and omit the line bottom.
    # Use exactly those common coordinates plus the original glyph sequence.
    coords = ('x0', 'top', 'x1')

    def located(line):
        return tuple(round(line[k], 1) for k in coords), ''.join(line['t'].split())

    physical = collections.Counter(located(line) for region in proof['figure_encodings'] for line in region['lines'])
    unread = [line for line in sheet['lines'] if _UNREADABLE.search(line.get('t') or '')]
    if any(not all(isinstance(line.get(k), (float, int)) for k in coords) for line in unread):
        return set()
    if not physical or physical != collections.Counter(map(located, unread)):
        return set()
    if collections.Counter(_CID.findall(raw)) != collections.Counter(_CID.findall(''.join(line['t'] for line in unread))):
        return set()
    return {row['id'] for row in flagged}


def _project(code, book, rows):
    """Project proven evidence once and preserve older paragraph IDs on disk."""
    path = _layout_path(book)
    try:
        layout_stamp = _stamp(path)
        modified, size, _ = layout_stamp
    except OSError:
        return rows, {}
    pages, saved_statuses = _joins(path, modified, size)
    summary = {key: value.copy() for key, value in saved_statuses.items()}
    if not any(summary.values()):
        summary = {}
    if not pages:
        return rows, summary
    if rows is None:
        rows = store.chapter_rows(code)
    original = store.original_pdf(code)
    try:
        pdf_stamp = _pdf_stamp(original) if original else None
    except OSError:
        pdf_stamp = None
    layout_matches = bool(pdf_stamp and pdf_stamp[2] <= modified)
    groups = collections.defaultdict(list)
    for index, row in enumerate(rows):
        if row.get('source_page') in pages:
            groups[row['source_page']].append((index, row))
    replacements, replaced, pending, additions = {}, set(), {}, {}
    historical = set(summary.get('historical', ()))
    modern = {page for page, (runs, _) in pages.items() if runs is None}
    for page, group in groups.items():
        runs, _ = pages[page]
        if page in modern:
            continue
        unsafe = [index for index, row in group if not row.get('source_review')
                  and _mixed(runs, row.get('文本') or '')]
        if not unsafe:
            # An older upload may already have the right reading order, yet have
            # inserted encoded diagram labels into the neighboring paragraph.
            if any(row.get('source_layout_issue') == 'formula_or_encoding' for _, row in group):
                modern.add(page)
            continue
        first = group[0][0]
        protected = any(row.get(key) for _, row in group for key in
                        ('source_review', 'source_review_invalidations', 'source_issue',
                         'source_structure_suspect', 'source_ocr_status'))
        clean = not protected and not any(row.get('source_layout_suspect') for _, row in group)
        whole = clean and group[-1][0] - first + 1 == len(group)
        pending[page] = (unsafe, whole, not protected)

    diagrams = {page for page in modern if not pages[page][1].get('column_order')}
    modern.update(historical.difference(pending))
    if historical:
        summary['historical'] = sorted(historical.difference(pending))
    blocked = set()
    insertions = collections.defaultdict(list)
    if pending or modern:
        summary = summary or {'resolved': [], 'partial': [], 'unresolved': [], 'anchors': {}}
        candidates = tuple(sorted(modern | {page for page, (_, _, eligible) in pending.items() if eligible}))
        proofs = {}
        if layout_matches and candidates:
            with _VERIFY_LOCK:
                proofs = (_verify_pdf(original, pdf_stamp, candidates, True) if historical
                          else _verify_pdf(original, pdf_stamp, candidates))
                unproved = tuple(n for n in candidates if n not in proofs)
                if unproved:
                    proofs = {**proofs, **_verify_single_columns(original, pdf_stamp, path, layout_stamp, unproved)}
        recovered_encodings = {page: anchors for page, proof in proofs.items()
                               if (anchors := _figure_encoding_anchors(groups.get(page, ()), pages[page][1], proof))}
        for page, anchors in recovered_encodings.items():
            if page in pending:
                unsafe, _, eligible = pending[page]
                group = groups[page]
                whole = eligible and group[-1][0] - group[0][0] + 1 == len(group)
                pending[page] = unsafe, whole, eligible
        for page in sorted(diagrams | set(pending)):
            proof = proofs.get(page)
            group = groups.get(page, ())
            if not proof or not group or not _saved_page_proof(pages[page][1], proof):
                continue
            if proof['full_coverage']:
                continue
            if not proof.get('verified_prose') or any(row.get('source_review') or row.get('source_review_invalidations')
                                                      for _, row in group):
                continue
            # Prose can be in the right column yet contain a graph's internal labels.
            # Only independently verified native bands can certify the old row.
            bands = [''.join(''.join(band).split()) for band in proof['bands']]
            unsafe = [i for i, row in group if not any(''.join((row.get('文本') or '').split()) in band for band in bands)]
            if unsafe:
                pending[page] = unsafe, False, True
                modern.discard(page)
        from column_review import current_decisions
        segment_decisions = current_decisions(code, book, pending, rows, proofs, pages)
        if modern:
            import page_review
            record = store.load_library()['books'].get(code) or {}
            decisions = {page: row for page, row in page_review.for_book(code, record, E.book_json(code)).items()
                         if row.get('role') not in ('title', 'body')}
        for page, proof in proofs.items():
            if not proof.get('complete_partition') or proof.get('full_coverage'):
                continue
            group = groups.get(page, ())
            sheet = pages[page][1]
            if (not group or group[-1][0] - group[0][0] + 1 != len(group)
                    or segment_decisions.get(page)
                    or (page in modern and decisions.get(str(page), {}).get('status') == 'accepted')
                    or any(row.get(k) for _, row in group for k in ('source_review', 'source_review_invalidations',
                               'source_issue', 'source_structure_suspect', 'source_layout_suspect'))
                    or any(row.get('source_ocr_status') not in (None, '', 'body') for _, row in group)
                    or not _saved_page_proof(sheet, proof)):
                continue
            fresh = _partitioned_flow(page, proof, group, book, sheet)
            if not fresh:
                continue
            insertions[group[0][0]].extend(fresh)
            replaced.update(i for i, _ in group)
            pending.pop(page, None)
            modern.discard(page)
            for key in ('historical', 'unresolved', 'resolved'):
                if page in summary.get(key, ()):
                    summary[key].remove(page)
            if page not in summary['partial']:
                summary['partial'].append(page)
            summary['anchors'][page] = next(r['id'] for r in fresh if r.get('source_formula_box'))
            if sheet.get('column_order') in ('partial', 'unresolved'):
                summary.setdefault('recovered_layout_pages', []).append(page)
        for page in sorted(modern):
            proof = proofs.get(page)
            group = groups.get(page, [])
            if (not proof or not (page in historical or proof.get('native_flow') or proof.get('figure_roles'))
                    or not proof['full_coverage']
                    or decisions.get(str(page), {}).get('status') == 'accepted'
                    or any(row.get(k) for _, row in group for k in ('source_review', 'source_review_invalidations',
                               'source_issue', 'source_structure_suspect'))
                    or any(row.get('source_layout_suspect') and row.get('id') not in recovered_encodings.get(page, ())
                           for _, row in group)
                    or any(row.get('source_ocr_status') not in (None, '', 'body') for _, row in group)
                    or not _saved_page_proof(pages[page][1], proof)):
                continue
            if (page in historical or page in diagrams) and group:
                existing = ''.join(''.join(row['文本'].split()) for _, row in group)
                proven = ''.join(''.join(''.join(band).split()) for band in proof['bands'])
                if existing and existing == proven and not segment_decisions.get(page) and page not in recovered_encodings:
                    if page in historical:
                        summary['historical'].remove(page)
                    summary['resolved'].append(page)
                    if proof.get('figure_regions'):
                        first, row = group[0]
                        replacements[first] = _page_elements([dict(row)], proof, pages[page][1])
                    continue
            if group:
                index = group[0][0]
                if group[-1][0] - index + 1 != len(group):
                    continue
            else:
                # The former reader may have published no paragraphs for this page.
                # Preserve the sequence of all existing physical pages.
                numbered = [(i, row['source_page']) for i, row in enumerate(rows) if type(row.get('source_page')) is int]
                if rows and (not numbered or any(a[1] > b[1] for a, b in zip(numbered, numbered[1:]))):
                    continue
                index = next((i for i, number in numbered if number > page), len(rows))
            if proof.get('native_flow'):
                fresh = _flow_rows(page, proof, group, book)
            else:
                metadata = _chapter_metadata(group) if group else {'书': book, '篇': '正文'}
                fresh = [dict(row, source_heading=row['篇'], **metadata) for row in _verified_rows(page, proof, partial=False)]
            if fresh and segment_decisions.get(page):
                fresh = _place_corrections(fresh, segment_decisions[page], proof)
                if fresh:
                    summary.setdefault('recovered_decisions', {})[page] = list(segment_decisions[page])
            if not fresh:
                continue
            insertions[index].extend(_page_elements(fresh, proof, pages[page][1]))
            replaced.update(i for i, _ in group)
            summary['resolved'].append(page)
            summary.setdefault('recovered_layout_pages', []).append(page)
            for key in ('partial', 'unresolved', 'historical'):
                if page in summary.get(key, ()):
                    summary[key].remove(page)
        for page, (unsafe, whole, _) in sorted(pending.items()):
            group = groups[page]
            proof = proofs.get(page)
            if proof and page not in diagrams and not _proof_matches_layout(proof, *pages[page]):
                prior = proof.get('prior')
                proof = prior if prior and _proof_matches_layout(prior, *pages[page]) else None
                if page in recovered_encodings:
                    whole = False
            full = bool(whole and proof and proof['full_coverage'])
            decisions_for_page = segment_decisions.get(page, {})
            if full and proof.get('native_flow'):
                fresh = _flow_rows(page, proof, group, book)
            else:
                fresh = (_retain_existing_anchors(_reordered_page(pages[page][1]), proof)
                         if full and not (proof.get('paired_figures') or proof.get('figure_roles')) else [])
                fresh = fresh or (_verified_rows(page, proof, partial=not full) if proof else [])
                if fresh:
                    metadata = _chapter_metadata(group)
                    fresh = [dict(row, source_heading=row['篇'], **metadata) for row in fresh]
            if full and fresh:
                fresh = _place_corrections(fresh, decisions_for_page, proof)
                if fresh:
                    replacements[group[0][0]] = _page_elements(fresh, proof, pages[page][1])
                    replaced.update(index for index, _ in group[1:])
                    summary['resolved'].append(page)
                    if decisions_for_page:
                        summary.setdefault('recovered_decisions', {})[page] = list(decisions_for_page)
                    continue
                # No unique mapping for an editor's passage. Preserve their decision and
                # the previously verified partial excerpts without publishing a second copy.
                prior = proof.get('prior')
                fresh = _verified_rows(page, prior, partial=True) if prior and _proof_matches_layout(prior, *pages[page]) else []
            if fresh and proof and proof.get('verified_prose'):
                # Each independent band is already a whole verified sentence or
                # paragraph. Publish it once and retain exact older paragraph IDs.
                intact = {''.join(row['文本'].split()): row for index, row in group if index not in unsafe}
                for row in fresh:
                    original_row = intact.get(''.join(row['文本'].split()))
                    if original_row:
                        row['id'] = original_row['id']
                        if original_row.get('锚点'):
                            row['锚点'] = original_row['锚点']
                insertions[group[0][0]].extend(fresh)
                replaced.update(i for i, _ in group if i not in unsafe)
                blocked.update(unsafe)
                summary['partial'].append(page)
                summary['anchors'][page] = rows[unsafe[0]].get('id')
                continue
            if fresh:
                intact = [''.join(str(row.get('文本') or '').split()) for index, row in group if index not in unsafe]
                intact.extend(''.join(entry['text'].split()) for _, entry in decisions_for_page.values()
                              if entry['status'] == 'confirmed')
                fresh = [row for row in fresh if not any(''.join(row['文本'].split()) in text for text in intact)]
            if fresh:
                additions[unsafe[0]] = fresh
            blocked.update(unsafe)
            summary['partial' if fresh else 'unresolved'].append(page)
            summary['anchors'][page] = rows[unsafe[0]].get('id')
        repaired = sorted(anchor for page in summary['resolved'] for anchor in recovered_encodings.get(page, ()))
        if repaired:
            summary['recovered_encoding_anchors'] = repaired
    if not replacements and not blocked and not insertions:
        return rows, summary
    current = []
    for index, row in enumerate(rows):
        current.extend(insertions.get(index, ()))
        if index in replacements:
            current.extend(replacements[index])
        elif index in blocked:
            current.extend(additions.get(index, ()))
            current.append(dict(row, source_layout_suspect=True, source_layout_issue='mixed_columns'))
        elif index not in replaced:
            current.append(row)
    current.extend(insertions.get(len(rows), ()))
    summary['resolved'].sort()
    if any(row.get('source_native_flow') for row in current):
        _continue_printed_sections(current, proofs, pages)
        summary['recovered_sections'] = True
    return current, summary


def source_rows(code, book, rows):
    from column_review import apply
    projected = apply(code, book, *_project(code, book, rows))[0]
    layout = _layout_path(book)
    if projected and layout and os.path.isfile(layout):
        from pdf_side_captions import repair_side_caption_rows
        try:
            projected = repair_side_caption_rows(store.original_pdf(code), layout, projected)
        except (OSError, ValueError, RuntimeError, ImportError):
            pass
    return projected


def review_summary(code, book, rows=None):
    from column_review import apply
    return apply(code, book, *_project(code, book, rows))[1]


@lru_cache(maxsize=24)
def _native_columns(path, stamp, page):
    """Resolve citations emitted by older releases against their exact native text."""
    import atlas

    layout = atlas.layout_pdf(path, page_numbers=[page])
    if len(layout) != 1 or _stamp(path) != stamp:
        return ()
    sheet = layout[0]
    if sheet.get('non_body') or sheet.get('layout_review'):
        return ()
    columns = collections.defaultdict(list)
    for line in _body_lines(sheet):
        text = line['t'].strip()
        if _UNREADABLE.search(text):
            return ()
        columns[line.get('col', 0)].append(text)
    return _paragraphs(page, columns) if sum(len(lines) >= 6 for lines in columns.values()) >= 2 else ()


def native_column_rows(code, page):
    """Read a historical citation from the original, independently of current layout."""
    try:
        path = store.original_pdf(code)
        return _native_columns(path, _stamp(path), page) if path else ()
    except (OSError, ValueError, RuntimeError):
        return ()


@lru_cache(maxsize=24)
def _historic_illustration_fragments(path, stamp, number):
    """Reproduce formerly published fragment IDs from the unchanged original, on demand."""
    import atlas
    from contextlib import closing
    from pdfplumber.utils.exceptions import PdfminerException
    from pdf_column_verify import PDFIUM_LOCK
    from pdf_column_zones import partial_illustrated_prose, repair_spacing
    import pypdfium2 as pdfium

    try:
        sheets = atlas.layout_pdf(path, page_numbers=[number])
        if not sheets:
            return ()
        with PDFIUM_LOCK, closing(pdfium.PdfDocument(path)) as doc, closing(doc[number-1]) as page, closing(page.get_textpage()) as native:
            prior = partial_illustrated_prose(repair_spacing(sheets[0], native), page, native)
        return tuple(_verified_rows(number, prior, True)) if prior and _pdf_stamp(path) == stamp else ()
    except (OSError, ValueError, IndexError, RuntimeError, PdfminerException):
        return ()


def native_context(code, anchor, radius=2):
    """Resolve a page-native citation without treating it as a stored segment."""
    match = _PAGE_ANCHOR.fullmatch(str(anchor or ''))
    if not match or not store.is_code(code):
        return None
    page = int(match[1])
    rows = native_column_rows(code, page)
    hit = next((index for index, row in enumerate(rows) if row['id'] == anchor), None)
    if hit is None and (path := store.original_pdf(code)):
        try:
            with _VERIFY_LOCK:
                prior_proof = _verify_pdf(path, _pdf_stamp(path), (page,)).get(page)
        except OSError:
            prior_proof = None
        if prior_proof:
            # A previously published clean fragment can have a different ID after
            # complete paragraphs become available. Check its original proof.
            if 'prior' in prior_proof:
                prior_proof = prior_proof.get('prior')
        if prior_proof:
            for partial in (False, True) if prior_proof['full_coverage'] else (True,):
                rows = _verified_rows(page, prior_proof, partial=partial)
                hit = next((index for index, row in enumerate(rows) if row['id'] == anchor), None)
                if hit is not None:
                    break
    if hit is None and path:
        try:
            rows = _historic_illustration_fragments(path, _pdf_stamp(path), page)
        except (ImportError, OSError):
            rows = ()
        hit = next((i for i, row in enumerate(rows) if row['id'] == anchor), None)
    if hit is None:
        return None
    try:
        radius = min(5, max(0, int(radius)))
    except (TypeError, ValueError):
        radius = 2
    return {'anchor': anchor, 'found_by': 'pdf_native_columns', 'seg_id': anchor,
            '篇': rows[hit]['篇'], '段': rows[hit]['段'], 'index': hit, 'total': len(rows),
            'chapter_index': hit, 'chapter_total': len(rows), 'chapter_offset': 0, 'radius': radius,
            'source_page': page, 'source_method': 'pdf_native_columns', 'has_original_pdf': True,
            'items': [{**row, 'seg_id': row['id'], 'hit': index == hit}
                      for index, row in enumerate(rows) if abs(index - hit) <= radius]}
