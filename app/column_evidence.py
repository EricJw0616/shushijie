"""Check stored quotations against side-by-side lines on older PDF imports."""
import collections
import hashlib
import os
import re
from functools import lru_cache
from threading import Lock

import engine_bridge as E
import store
from pdf_column_verify import interleaved_runs as _page_runs


@lru_cache(maxsize=12)
def _joins(path, mtime, size):
    result = {}
    statuses = {'resolved': [], 'partial': [], 'unresolved': [], 'anchors': {}}
    for page in store.iter_jsonl(path):
        if not isinstance(page, dict):
            continue
        status = page.get('column_order')
        if status in ('verified', 'partial', 'unresolved'):
            statuses['resolved' if status == 'verified' else status].append(page['page'])
        elif runs := _page_runs(page):
            result[page.get('page')] = runs, page
    return result, statuses


def _layout_path(book):
    return os.path.join(E.RAW, os.path.basename(book) + '.layout.jsonl') if isinstance(book, str) and book else ''


def _mixed(runs, quote):
    if not isinstance(quote, str):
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
def _verify_pdf(path, fingerprint, pages):
    from pdf_column_verify import verify_pages

    try:
        checked = verify_pages(path, pages)
        return checked if _pdf_stamp(path) == fingerprint else {}
    except (ImportError, OSError, RuntimeError, ValueError):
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
            proof = _verify_pdf(path, _pdf_stamp(path), (page,)).get(page)
    except OSError:
        return False
    return bool(proof and any(needle in ''.join(''.join(band).split()) for band in proof['bands']))


def _proof_matches_layout(proof, previous):
    lines = [''.join(text.split()) for band in proof['bands'] for text in band]
    probes = [text for text in lines if len(text) >= 12]
    hits = sum(text in previous[0] for text in probes)
    return hits >= 4 and hits * 10 >= len(probes) * 9


def _retain_existing_anchors(rows, proof):
    """Keep historical IDs when their entire content is inside a verified band."""
    if any(line.strip().isdecimal() for band in proof['bands'] for line in band):
        return []
    spans = [''.join(''.join(band).split()) for band in proof['bands']]
    return rows if rows and all(any(''.join(row['文本'].split()) in span for span in spans) for row in rows) else []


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
        if partial:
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
        if heading and not partial:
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


def _project(code, book, rows):
    """Project proven evidence once and preserve older paragraph IDs on disk."""
    path = _layout_path(book)
    try:
        modified, size, _ = _stamp(path)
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
    for page, group in groups.items():
        runs, _ = pages[page]
        unsafe = [index for index, row in group if not row.get('source_review')
                  and _mixed(runs, row.get('文本') or '')]
        if not unsafe:
            continue
        first = group[0][0]
        protected = any(row.get(key) for _, row in group for key in
                        ('source_review', 'source_review_invalidations', 'source_issue',
                         'source_structure_suspect', 'source_ocr_status'))
        clean = not protected and not any(row.get('source_layout_suspect') for _, row in group)
        whole = clean and group[-1][0] - first + 1 == len(group)
        pending[page] = (unsafe, whole, not protected)

    blocked = set()
    if pending:
        summary = summary or {'resolved': [], 'partial': [], 'unresolved': [], 'anchors': {}}
        candidates = tuple(sorted(page for page, (_, _, eligible) in pending.items() if eligible))
        proofs = {}
        if layout_matches and candidates:
            with _VERIFY_LOCK:
                proofs = _verify_pdf(original, pdf_stamp, candidates)
        for page, (unsafe, whole, _) in sorted(pending.items()):
            group = groups[page]
            proof = proofs.get(page)
            if proof and not _proof_matches_layout(proof, pages[page][0]):
                proof = None
            full = bool(whole and proof and proof['full_coverage'])
            fresh = _retain_existing_anchors(_reordered_page(pages[page][1]), proof) if full else []
            fresh = fresh or (_verified_rows(page, proof, partial=not full) if proof else [])
            if not full:
                intact = [''.join(str(row.get('文本') or '').split()) for index, row in group if index not in unsafe]
                fresh = [row for row in fresh if not any(''.join(row['文本'].split()) in text for text in intact)]
            if fresh:
                metadata = _chapter_metadata(group)
                fresh = [dict(row, source_heading=row['篇'], **metadata) for row in fresh]
            if full and fresh:
                replacements[group[0][0]] = fresh
                replaced.update(index for index, _ in group[1:])
                summary['resolved'].append(page)
                continue
            if fresh:
                additions[unsafe[0]] = fresh
            blocked.update(unsafe)
            summary['partial' if fresh else 'unresolved'].append(page)
            summary['anchors'][page] = rows[unsafe[0]].get('id')
    if not replacements and not blocked:
        return rows, summary
    current = []
    for index, row in enumerate(rows):
        if index in replacements:
            current.extend(replacements[index])
        elif index in blocked:
            current.extend(additions.get(index, ()))
            current.append(dict(row, source_layout_suspect=True, source_layout_issue='mixed_columns'))
        elif index not in replaced:
            current.append(row)
    return current, summary


def source_rows(code, book, rows):
    return _project(code, book, rows)[0]


def review_summary(code, book, rows=None):
    return _project(code, book, rows)[1]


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
            for partial in (False, True) if prior_proof['full_coverage'] else (True,):
                rows = _verified_rows(page, prior_proof, partial=partial)
                hit = next((index for index, row in enumerate(rows) if row['id'] == anchor), None)
                if hit is not None:
                    break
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
