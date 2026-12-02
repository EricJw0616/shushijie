"""Versioned editorial decisions for pages listed by the PDF check."""
import os
import re
from urllib.parse import urlencode

import engine_bridge as E
import page_tables
from pdf_source_preview import rotation_value
from source_review import SourceChanged, _hash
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
    return {str(page): {**_links(code, page, has_pdf), 'status': row['status'],
                        'role': row.get('role', ''), 'text': row.get('text', ''), 'at': row.get('at', ''),
                        **{key: row[key] for key in ('table', 'rotation') if key in row}}
            for page in store._source_issue_pages(record, GROUPS)
            if isinstance(row := saved.get(str(page)), dict) and row.get('source') == current
            and row.get('groups') == _groups(record, page)
            and row.get('status') in ('accepted', 'ignored', 'pending')}


def current_page_record(record, columns):
    recovered = set(columns.get('recovered_layout_pages', ()))
    issues = record.get('source_page_issues') or {}
    if not recovered or not isinstance(issues.get('layout_review'), list):
        return record
    return {**record, 'source_page_issues': {**issues, 'layout_review': [
        page for page in issues['layout_review'] if page not in recovered]}}


def count_pages(record, reviews):
    pages = store._source_issue_pages(record, GROUPS)
    handled = sum((reviews.get(str(page)) or {}).get('status') in ('accepted', 'ignored') for page in pages)
    return {'total': len(pages), 'pending': len(pages) - handled}


def _layout(record, page):
    title = os.path.basename(record.get('book') or '')
    path = os.path.join(E.RAW, title + '.layout.jsonl')
    try:
        return next((row for row in store.iter_jsonl(path) if isinstance(row, dict) and row.get('page') == page), {})
    except (OSError, ValueError):
        return {}


def _pdf_revision(pdf):
    try:
        stat = os.stat(pdf) if pdf else None
    except OSError:
        stat = None
    return [pdf, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino] if stat else [pdf]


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
    if len(tables) == 1 and pdf and isinstance(tables[0], dict) and isinstance(
            bounds := tables[0].get('bounds'), (list, tuple)) and len(bounds) == 4:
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
        result['suggestion_note'] += '其余内容暂时没有可靠候选，可对照原页手填或跳过。' if partial else (
            '本页暂时没有可靠候选，可对照原页手填或跳过。')
    return result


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
    source = _source(record, E.book_json(code) or {})
    saved = (store.read_json(_path(code), {}) if saved is None else saved) or {}
    previous = saved.get(str(page)) or {}
    if previous.get('source') != source or previous.get('groups') != groups:
        previous = {}
    pdf = store.original_pdf(code)
    layout = _layout(record, page)
    suggestion = _suggestion(layout, page, groups, pdf)
    links = _links(code, page, bool(pdf))
    item = {**suggestion, 'page': page, 'groups': groups,
            'revision': _hash([source, page, groups, previous, layout, _pdf_revision(pdf)]),
            'status': previous.get('status', 'pending'), 'role': previous.get('role', ''),
            'text': previous.get('text', '') if previous.get('status') == 'accepted'
            else previous.get('text') or suggestion['text'], 'at': previous.get('at', ''), **links,
            **{key: previous[key] for key in ('table', 'rotation') if key in previous}}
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
    with store._lock('page-reviews-' + code):
        path = _path(code)
        saved = store.read_json(path, {}) or {}
        item, source, previous = _context(code, body.get('page'), saved)
        if item['revision'] != body.get('revision'):
            raise SourceChanged('这页或处理记录已更新，请重新打开核对。')
        table_fields = {}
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
                            'role': role, 'text': text, 'at': store.now(), **table_fields}
        store.write_json(path, saved)
        return _context(code, page, saved)[0]
