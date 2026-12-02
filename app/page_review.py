"""Versioned editorial decisions for pages listed by the PDF check."""
import os
import re
from contextlib import closing
from functools import lru_cache
from urllib.parse import urlencode

import engine_bridge as E
import page_tables
from pdf_source_preview import rotation_value
from source_review import SourceChanged, _file_hash, _hash, _verification_fingerprint, derivative_markers
import store


GROUPS = ('failed', 'unavailable', 'review', 'layout_review', 'no_text')
ROLES = ('title', 'non_body', 'body', 'other', 'table')
_INVALID_TEXT = re.compile(r'\(cid:\d+\)|\ufffd|[\ue000-\uf8ff\x00-\x08\x0b\x0c\x0e-\x1f]')
_HEADING = re.compile(r'(?:第[一二三四五六七八九十百零〇\d]+[章节篇卷].*|[\u3400-\u9fff]{2,18}[篇章])$')


def _path(code):
    return os.path.join(store.DATA, 'source_reviews', code, 'pages.json')


def _source(record, book):
    return _hash([record.get('original_job'), record.get('source_pages'), book.get('source_version')])


def _groups(record, page):
    issues = record.get('source_page_issues') or {}
    if not isinstance(issues, dict):
        return []
    return [key for key in GROUPS if isinstance(issues.get(key), list)
            and any(type(value) is int and value == page for value in issues[key])]


def _links(code, page, has_pdf):
    return {'pdf_url': '/api/book/source?' + urlencode({'code': code}) + f'#page={page}' if has_pdf else '',
            'preview_url': '/api/book/source-page?' + urlencode({'code': code, 'page': page}) if has_pdf else ''}


def for_book(code, record, book):
    saved = store.read_json(_path(code), {}) or {}
    if not saved:
        return {}
    current = _source(record, book)
    has_pdf = bool(store.original_pdf(code))
    return {str(page): {**_links(code, page, has_pdf), 'status': _review_status(
                        row, row['source_edit']['pdf_hash'] == _original_hash(code) if row.get('source_edit') else False),
                        'role': row.get('role', ''), 'text': row.get('text', ''), 'at': row.get('at', ''),
                        **{key: row[key] for key in ('table', 'rotation') if key in row}}
            for page in store._source_issue_pages(record, GROUPS)
            if isinstance(row := saved.get(str(page)), dict) and row.get('source') == current
            and row.get('groups') == _groups(record, page)
            and row.get('status') in ('accepted', 'ignored', 'pending')}


def _review_status(row, applied=None):
    if (row.get('status') == 'accepted' and row.get('role') in ('title', 'body')
            and (not row.get('source_edit') or applied is False)):
        return 'pending'
    return row.get('status', 'pending')


def current_page_record(record, columns):
    recovered = set(columns.get('recovered_layout_pages', ()))
    issues = record.get('source_page_issues') or {}
    if not recovered or not isinstance(issues.get('layout_review'), list):
        return record
    return {**record, 'source_page_issues': {**issues, 'layout_review': [
        page for page in issues['layout_review'] if page not in recovered]}}


def count_pages(record, reviews, columns=None):
    pages = store._source_issue_pages(record, GROUPS)
    columns = columns or {}
    column_pages = set(columns.get('partial', ())) | set(columns.get('unresolved', ()))
    statuses = {page: (reviews.get(str(page)) or {}).get('status') for page in pages}
    return {'total': len(pages), 'pending': sum(s not in ('accepted', 'ignored', 'resolved')
                                               for page, s in statuses.items() if page not in column_pages),
            'automatically_resolved': sum(s == 'resolved' for s in statuses.values())}


def _layout(record, page):
    return next(iter(_layouts(record, {page})), {})


def _layout_path(record):
    title = os.path.basename(record.get('book') or '')
    return os.path.join(E.RAW, title + '.layout.jsonl')


def _layouts(record, pages):
    if not pages:
        return
    try:
        yield from (row for row in store.iter_jsonl(_layout_path(record))
                    if isinstance(row, dict) and row.get('page') in pages)
    except (OSError, ValueError):
        return


def _pdf_revision(pdf):
    try:
        stat = os.stat(pdf) if pdf else None
    except OSError:
        stat = None
    return [pdf, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino] if stat else [pdf]


def project_source(code, record, book, rows, *, pdf_path=None):
    from page_review_evidence import project

    pages = store._source_issue_pages(record, GROUPS)
    if not pages:
        return rows, {}
    decisions = for_book(code, record, book)
    pages = [page for page in pages if not (str(page) in decisions and decisions[str(page)]['status'] == 'accepted'
                                           and decisions[str(page)]['role'] not in ('body', 'title'))]
    return project(code, record, book, rows, _pdf_revision(pdf_path or store.original_pdf(code)), pages)


def _verified_dividers(record, pdf, pending):
    empty_pages = set(store._source_issue_pages(record, ('no_text',))) & pending
    if not pdf or not empty_pages or store.used_flat_pdf_fallback(record):
        return {}
    from pages import cached_verified_dividers
    return {item['page']: item['title'] for item in cached_verified_dividers(pdf, _layout_path(record))
            if item['page'] in empty_pages}


def book_status(code, record, book):
    saved = for_book(code, record, book)
    numbers = store._source_issue_pages(record, GROUPS)
    if not numbers:
        return saved, set(), []
    rows, evidence = project_source(code, record, book, store.base_source_rows(code))
    _, applied = project_source_edits(code, record, book, rows)
    for page, entry in saved.items():
        if entry['status'] == 'accepted' and entry['role'] in ('title', 'body'):
            entry['applied_to_source'] = int(page) in applied
            if not entry['applied_to_source']:
                entry.update(status='pending', text='')
    focused = set()
    for page, finding in evidence.items():
        decision = saved.get(str(page))
        if finding.get('status') == 'resolved' and (not decision or decision['status'] != 'accepted'):
            saved[str(page)] = {**_links(code, page, True), 'status': 'resolved', 'role': 'body',
                                'review_reason': finding['review_reason']}
            focused.add(page)
        elif finding.get('source_patch'):
            focused.add(page)
    pending = {page for page in numbers if (saved.get(str(page)) or {}).get('status') not in
               ('accepted', 'ignored', 'resolved')}
    work = []
    if pending and not store.used_flat_pdf_fallback(record):
        dividers = _verified_dividers(record, store.original_pdf(code), pending)
        for page, title in dividers.items():
            saved[str(page)] = {**_links(code, page, True), 'status': 'resolved', 'role': 'title',
                                'verified_title': title,
                                'review_reason': '系统已核实这是原书的独立分隔标题。'}
            focused.add(page)
        work, titles = _page_findings(code, record, evidence, pending - dividers.keys())
        for page, title in titles.items():
            previous = saved.get(str(page)) or {}
            saved[str(page)] = {**_links(code, page, True), 'status': 'pending', **previous,
                                'role': 'title', 'verified_title': title, 'diagnostic_only': True,
                                'review_reason': '已核实原页标题，章节位置可在解析报告中查看。'}
    return saved, focused, work


def _table_bounds(layout):
    tables = layout.get('tables') or []
    if (len(tables) == 1 and isinstance(tables[0], dict)
            and isinstance(bounds := tables[0].get('bounds'), (list, tuple)) and len(bounds) == 4
            and all(type(value) in (float, int) for value in bounds)
            and 0 <= bounds[0] < bounds[2] < float('inf') and 0 <= bounds[1] < bounds[3] < float('inf')):
        return bounds
    return None


def _page_findings(code, record, evidence, pending):
    pdf = store.original_pdf(code)
    stamp = tuple(_pdf_revision(pdf))
    if len(stamp) < 2:
        return [], {}
    work, titles = {}, {}
    for page in pending:
        finding = evidence.get(page) or {}
        if finding.get('can_confirm_body') and isinstance(patch := finding.get('source_patch'), dict) and patch.get('anchor'):
            work[page] = {'page': page, 'role': 'body', 'anchor': patch['anchor'],
                          'one_character': patch.get('before') == '〔待核字〕'}
    pdf_page_count = None
    for layout in _layouts(record, pending - work.keys()):
        page = layout['page']
        if _table_bounds(layout):
            if pdf_page_count is None:
                from source_review import _pdf
                pdf_page_count = (_pdf(code) or {}).get('pages', 0)
            if page <= pdf_page_count:
                work[page] = {'page': page, 'role': 'table'}
        elif title := _verified_title_on_page(layout, page, _groups(record, page), stamp):
            titles[page] = title
    return [work[page] for page in sorted(work)], titles


def _review_reason(groups, layout, pdf):
    if not pdf:
        return '原 PDF 暂不可用。找回原件后才能对照这页。', 'unavailable'
    if layout.get('tables'):
        return '原页检测到表格。请对照原页核对识别结果。', 'table'
    if 'layout_review' in groups:
        return '系统尚不能确认这页的阅读顺序。已核实的文字可以继续使用。', 'layout'
    if 'unavailable' in groups or 'failed' in groups:
        return '本页的文字识别未完成。可以打开原页查看。', 'unreadable'
    if 'review' in groups:
        return '识别结果的可靠性不足。请先查看原页和系统能定位的疑点。', 'unreadable'
    return '系统尚未读出可用文字。可以打开原页查看页面内容。', 'unreadable'


@lru_cache(maxsize=16)
def _pdf_content_hash(pdf, stamp):
    return _file_hash(pdf)


def _original_hash(code):
    pdf = store.original_pdf(code)
    stamp = tuple(_pdf_revision(pdf))
    return _pdf_content_hash(pdf, stamp) if len(stamp) > 1 else ''


@lru_cache(maxsize=32)
def _lone_title_verified(pdf_revision, page, title):
    if len(pdf_revision) < 2:
        return False
    import pypdfium2
    from pdf_source_preview import _RENDER_LOCK
    try:
        with _RENDER_LOCK, closing(pypdfium2.PdfDocument(pdf_revision[0])) as document:
            with closing(document[page - 1]) as original, closing(original.get_textpage()) as text:
                return ''.join(text.get_text_range().split()) == ''.join(title.split())
    except (IndexError, OSError, ValueError, RuntimeError, pypdfium2.PdfiumError):
        return False


def _source_edit_target(rows, page, edit):
    if edit['kind'] == 'replace':
        matches = [(index, row) for index, row in enumerate(rows) if row.get('id') == edit['anchor']]
        if len(matches) == 1:
            index, row = matches[0]
            if row.get('source_page') == page and _verification_fingerprint(row) == edit['row_version']:
                return index, row
        return None
    pages = [row.get('source_page') for row in rows]
    if (any(type(number) is not int for number in pages) or page in pages
            or any(first > second for first, second in zip(pages, pages[1:]))):
        return None
    index = next((i for i, number in enumerate(pages) if number > page), len(rows))
    text = ''.join(edit['text'].split())
    nearby = ''.join(''.join(str(row.get('文本') or '').split())
                     for row in rows[max(0, index - 2):index + 2])
    if text in nearby:
        return None
    return index, None


def _edited_row(code, book, rows, page, index, original, edit):
    if original is None:
        before = rows[index - 1] if index else {}
        after = rows[index] if index < len(rows) else {}
        chapter = ({key: before[key] for key in ('篇', '篇序', 'source_heading') if key in before}
                   if before and before.get('篇') == after.get('篇') else {'篇': '正文'})
        updated = {'id': f'pdf-page-review-{page}', '书': book.get('book') or code,
                   'source_page': page, 'source_method': 'pdf_page_review', '段': 1,
                   'source_kind': 'heading' if edit.get('role') == 'title' else 'body', **chapter}
        text = edit['text']
    else:
        updated = dict(original)
        text = original['文本'].replace(edit['before'], edit['text'], 1)
        cleared = (original.get('source_layout_issue') == 'formula_or_encoding'
                   or original.get('source_layout_issue') == 'ocr_review' and edit['before'] == original['文本'])
        if (cleared
                and not _INVALID_TEXT.search(text) and '〔待核字〕' not in text):
            updated.pop('source_layout_suspect', None)
            updated.pop('source_layout_issue', None)
            if updated.get('source_ocr_status'):
                updated['source_ocr_status'] = 'body'
    updated.update(文本=text, 字数=sum('\u3400' <= char <= '\u9fff' for char in text),
                   source_page_review=True)
    if edit.get('invalidations'):
        updated['source_review_invalidations'] = {**updated.get('source_review_invalidations', {}),
                                                  **edit['invalidations']}
    updated['source_review'] = {'id': f'pr-{page}-{_hash(edit)[:12]}', 'at': edit['at'], 'action': 'corrected',
                                'confirmed': True, 'verified_fingerprint': _verification_fingerprint(updated),
                                'version_source_method': updated.get('source_method'),
                                'version_ocr_status': updated.get('source_ocr_status')}
    return updated


def project_source_edits(code, record, book, rows, saved=None):
    """Apply only corrections still matching this PDF and the exact indexed target."""
    if saved is None:
        saved = store.read_json(_path(code), {})
    if not isinstance(saved, dict):
        return rows, set()
    source = _source(record, book)
    entries = [(key, row['source_edit']) for key, row in saved.items()
               if isinstance(row, dict) and row.get('source') == source and row.get('source_edit')
               and re.fullmatch(r'[1-9]\d{0,8}', key) and row.get('groups') == _groups(record, int(key))]
    if not entries or not (original_hash := _original_hash(code)):
        return rows, set()
    current, applied = list(rows), set()
    for page, edit in sorted((int(key), edit) for key, edit in entries):
        if edit['pdf_hash'] != original_hash:
            continue
        target = _source_edit_target(current, page, edit)
        if target is None:
            continue
        index, original = target
        updated = _edited_row(code, book, current, page, index, original, edit)
        if original is None:
            current.insert(index, updated)
        else:
            current[index] = updated
        applied.add(page)
    return current, applied


def _prepare_source_edit(code, record, book, item, body, text):
    if body.get('confirmed') is not True:
        raise ValueError('请对照原页确认这处文字后保存。')
    if '〔待核字〕' in text:
        raise ValueError('这处文字仍含待核字标记，请对照原页填入原字。')
    pdf_hash = _original_hash(code)
    if not pdf_hash:
        raise ValueError('原 PDF 暂不可用，请核对来源文件。')
    rows = store.source_rows_before_page_review(code, record, book)
    patch = body.get('patch')
    page = item['page']
    if patch is None and item.get('can_insert_text'):
        role = body.get('role')
        if item.get('allowed_text_roles') and role not in item['allowed_text_roles']:
            raise ValueError('请按原页核对已定位的独立标题。')
        if (title := item.get('verified_title')) and ''.join(text.split()) != ''.join(title.split()):
            raise ValueError('所填标题与可回查的原页文字不一致，请对照原页。')
        edit = {'kind': 'insert', 'role': role, 'text': title if title else text, 'at': store.now(),
                'pdf_hash': pdf_hash}
        if _source_edit_target(rows, page, edit) is None:
            raise SourceChanged('当前原文已变化，无法唯一补入这页。请刷新页面检查。')
        return edit
    expected = item.get('source_patch')
    if not expected or body.get('role') != 'body' or patch != {'anchor': expected['anchor'], 'before': expected['before']}:
        raise ValueError('请只核对系统定位的文字。暂未定位的页面可保留待查看。')
    anchor, before = patch['anchor'], patch['before']
    matches = [row for row in rows if row.get('id') == anchor]
    if len(matches) != 1 or matches[0].get('source_page') != page:
        raise SourceChanged('原文定位已变化，请重新打开核对。')
    original = matches[0]
    old = original.get('文本') or ''
    if not before or old.count(before) != 1:
        raise SourceChanged('待核文字已变化，请重新打开核对。')
    if (before == '〔待核字〕' and
            (not text[0].isprintable() or not re.fullmatch(r'[^\s][\ufe00-\ufe0f\U000e0100-\U000e01ef]?', text))):
        raise ValueError('请只填写标出的一个原字。')
    before_compact, text_compact = (''.join(value.split()) for value in (before, text))
    if (text_compact == before_compact or len(before_compact) >= 40 and len(text_compact) * 2 < len(before_compact)
            or len(text_compact) > max(12, len(before_compact) * 2)):
        raise ValueError('请填写该处完整的核对结果，保留其余原文字句。')
    left, right = old.split(before, 1)
    if len(text_compact) >= 12 and text_compact in ''.join((left + right).split()):
        raise ValueError('这段文字已在原文中，请仅填写标出的待核内容。')
    if (original.get('source_structure_suspect') or original.get('source_issue')
            or original.get('source_layout_suspect')
            and (original.get('source_layout_issue') not in ('formula_or_encoding', 'ocr_review')
                 or original.get('source_layout_issue') == 'ocr_review' and old != before)):
        raise ValueError('这处涉及阅读顺序或章节归属，请使用对应的原文检查入口。')
    return {'kind': 'replace', 'anchor': anchor, 'before': before, 'text': text,
            'row_version': _verification_fingerprint(original), 'pdf_hash': pdf_hash, 'at': store.now(),
            'invalidations': derivative_markers(code, anchor, original.get('锚点'))}


def _suggestion(layout, page, groups, pdf):
    partial = layout.get('column_order') == 'partial'
    blocked = any(layout.get(key) for key in ('layout_review', 'non_body'))
    lines = [row['t'].strip() for row in layout.get('lines') or [] if isinstance(row, dict) and row.get('k') == 'body'
             and isinstance(row.get('t'), str) and row['t'].strip()]
    result = {'partial': partial, 'retained_text': '', 'candidates': [], 'suggestion_note': '',
              'text': '', 'suggested_role': '', 'suggested_rotation': 0}
    if partial and not blocked:
        result['retained_text'] = '\n'.join(line for line in lines if not _INVALID_TEXT.search(line))
    tables = layout.get('tables') or []
    if pdf and (bounds := _table_bounds(layout)):
        rotation = page_tables.suggested_rotation(pdf, page, bounds)
        result.update(suggested_role='table', suggested_rotation=rotation)
        result['candidates'].append({'role': 'table', 'label': '原页检测到表格', 'text': '', 'rotation': rotation,
                                     'reason': '可先读取表格，再对照原页核对单元格。'})
    elif (not tables and not partial and not blocked and layout.get('column_order') != 'unresolved'
          and 'layout_review' not in groups and lines and not any(_INVALID_TEXT.search(line) for line in lines)):
        text = '\n'.join(lines)[:12000]
        if len(lines) == 1 and len(text) <= 150 and _HEADING.fullmatch(text):
            result.update(text=text, suggested_role='title')
            result['candidates'].append({'role': 'title', 'label': '可能是标题页', 'text': text,
                                         'reason': '本页只读到一行符合标题格式的文字。'})
        else:
            result['text'] = text
            result['candidates'].append({'role': 'body', 'label': '可核对的识别文字', 'text': text,
                                         'reason': '识别文字可作为录入起点，请对照原页确认。'})
    if partial and result['retained_text']:
        result['suggestion_note'] = '本页已保留核对通过的正文。下面只处理其余内容。'
    if not result['candidates']:
        result['suggestion_note'] += '其余内容暂时没有可靠候选，可先对照原页查看。' if partial else (
            '本页暂时没有可靠候选，可先对照原页查看。')
    return result


def _verified_title_on_page(layout, page, groups, stamp):
    if len(stamp) < 2 or _table_bounds(layout):
        return ''
    suggestion = _suggestion(layout, page, groups, stamp[0])
    title = suggestion['text']
    if suggestion['suggested_role'] == 'title' and title and _lone_title_verified(stamp, page, title):
        return title
    return ''


def _title_insert_candidate(layout, page, groups, stamp, rows):
    title = _verified_title_on_page(layout, page, groups, stamp)
    return title if title and _source_edit_target(rows, page, {'kind': 'insert', 'text': title}) else ''


def _context(code, page, saved=None):
    if not isinstance(code, str) or not store.is_code(code):
        raise ValueError('图书编号无效。')
    if isinstance(page, str) and re.fullmatch(r'[1-9]\d{0,8}', page):
        page = int(page)
    if type(page) is not int or page < 1:
        raise ValueError('请选择需要处理的 PDF 页码。')
    record = store.get_record(code)
    if not record:
        raise ValueError('找不到这本书。')
    groups = _groups(record, page)
    if not groups:
        raise SourceChanged('这一页的检查结果已更新，请回到页面检查刷新。')
    book = E.book_json(code) or {}
    source = _source(record, book)
    saved = (store.read_json(_path(code), {}) if saved is None else saved) or {}
    previous = saved.get(str(page)) or {}
    if previous.get('source') != source or previous.get('groups') != groups:
        previous = {}
    pdf = store.original_pdf(code)
    layout = _layout(record, page)
    suggestion = _suggestion(layout, page, groups, pdf)
    reason, kind = _review_reason(groups, layout, pdf)
    rows, evidence = project_source(code, record, book, store.base_source_rows(code))
    rows, applied_pages = project_source_edits(code, record, book, rows, saved)
    applied = page in applied_pages
    status = _review_status(previous, applied)
    finding = evidence.get(page) or {}
    divider = _verified_dividers(record, pdf, {page}).get(page) if status == 'pending' else None
    if divider:
        finding = {'status': 'resolved', 'review_kind': 'structure', 'verified_title': divider, 'text': divider,
                   'review_reason': '系统已核实这是原书的独立分隔标题。'}
    if status != 'accepted' and finding.get('status') == 'resolved':
        status = 'resolved'
    from understanding import supported_source

    current = [(row['id'], row['文本']) for row in rows if row.get('source_page') == page
               and row.get('id') and isinstance(row.get('文本'), str) and supported_source(row)]
    if status != 'pending':
        finding = {k: finding[k] for k in ('review_reason', 'review_kind', 'verified_title', 'text') if k in finding}
        if applied:
            finding.update(review_reason='已核对的文字已写入原文。', review_kind='text')
    candidate = finding.get('text', suggestion['text'] if suggestion.get('suggested_role') == 'title' else '')
    if (status == 'pending' and not finding.get('source_patch')
            and (title := _title_insert_candidate(layout, page, groups, tuple(_pdf_revision(pdf)), rows))):
        finding.update(can_insert_text=True, allowed_text_roles=['title'], verified_title=title,
                       review_reason='系统已定位独立标题。核对后可按 PDF 页序补入原文。', review_kind='text')
    links = _links(code, page, bool(pdf))
    source_anchor = previous['source_edit'].get('anchor', f'pdf-page-review-{page}') if applied else ''
    item = {**suggestion, 'review_reason': reason, 'review_kind': kind, 'suspected_spans': [],
            'can_confirm_body': False, 'can_insert_text': False, **finding, 'page': page, 'groups': groups,
            'current_text': '\n\n'.join(text for _, text in current)[:16000], 'applied_to_source': applied,
            'source_anchor': source_anchor,
            'revision': _hash([source, page, groups, previous, layout, _pdf_revision(pdf), current, finding]),
            'status': status, 'role': previous.get('role', '') if status == 'accepted' else '',
            'text': previous.get('text', '') if status == 'accepted' else candidate,
            'at': previous.get('at', ''), **links,
            **{key: previous[key] for key in ('table', 'rotation') if key in previous}}
    item['candidates'] = [choice for choice in item['candidates'] if choice['role'] != 'body']
    if finding.get('source_patch'):
        item['suggestion_note'] = ''
    return item, source, previous


def get(code, page):
    return _context(code, page)[0]


def table_preview(body):
    if not isinstance(body, dict):
        raise ValueError('请重新打开需要处理的页面。')
    code, page = body.get('code'), body.get('page')
    item = get(code, page)
    if item['revision'] != body.get('revision') or item['status'] not in ('pending', 'ignored'):
        raise SourceChanged('这页或处理记录已更新，请重新打开核对。')
    pdf = store.original_pdf(code)
    if not pdf:
        raise ValueError('原 PDF 暂不可用，请核对来源文件。')
    table = page_tables.read(pdf, item['page'], body.get('rotation', item['suggested_rotation']))
    if get(code, page)['revision'] != item['revision']:
        raise SourceChanged('这页或处理记录已更新，请重新打开核对。')
    return {'table': table, 'note': '已读取单元格文字，请对照原页核对表头、数字、单位和合并格。'}


def save(body):
    if not isinstance(body, dict):
        raise ValueError('请重新打开需要处理的页面。')
    code, action = body.get('code'), body.get('action')
    if not isinstance(code, str) or not store.is_code(code) or action not in ('accepted', 'ignored', 'pending'):
        raise ValueError('页面处理操作无效。')
    with store._lock('source-review-' + code), store._lock('asset-reviews'), store._lock('page-reviews-' + code):
        path = _path(code)
        saved = store.read_json(path, {}) or {}
        item, source, previous = _context(code, body.get('page'), saved)
        if item['revision'] != body.get('revision') or item['status'] == 'resolved':
            raise SourceChanged('这页或处理记录已更新，请重新打开核对。')
        table_fields = {}
        source_edit = previous.get('source_edit')
        if action == 'accepted':
            if not item['pdf_url']:
                raise ValueError('原 PDF 暂不可用，请核对来源文件。')
            role, text = body.get('role'), body.get('text', '')
            if role not in ROLES or not isinstance(text, str):
                raise ValueError('请选择这个页面的用途。')
            text = text.strip()
            if role in ('title', 'body') and not text:
                raise ValueError('请填写要保存的标题或正文文字。')
            if len(text) > (150 if role == 'title' else 12000) or _INVALID_TEXT.search(text):
                raise ValueError('文字过长或含有乱码，请对照 PDF 修正后保存。')
            if role in ('title', 'body'):
                record, book = store.get_record(code), E.book_json(code) or {}
                if not record or _source(record, book) != source:
                    raise SourceChanged('这页或处理记录已更新，请重新打开核对。')
                source_edit = _prepare_source_edit(code, record, book, item, body, text)
                text = source_edit['text']
            elif item.get('source_patch') or item.get('can_insert_text'):
                raise ValueError('原页有待核对的正文。可以核对原文，或暂时收起提醒。')
            if role == 'table':
                if body.get('confirmed') is not True:
                    raise ValueError('请确认已对照原页核对表格。')
                table_fields = {'table': page_tables.validate(body.get('table')),
                                'rotation': rotation_value(body.get('rotation', item['suggested_rotation']))}
        else:
            role, text = previous.get('role', ''), previous.get('text', '')
            table_fields = {key: previous[key] for key in ('table', 'rotation') if key in previous}
        page = item['page']
        saved[str(page)] = {'source': source, 'groups': item['groups'], 'status': action,
                            'role': role, 'text': text, 'at': store.now(), **table_fields,
                            **({'source_edit': source_edit} if source_edit else {})}
        store.write_json(path, saved)
        return _context(code, page, saved)[0]
