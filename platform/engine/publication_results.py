"""Use current, attributable publication results for both old and new book records."""
import hashlib
import json
import os
import re
from copy import deepcopy
from functools import lru_cache

import pages
import paths as P
import publication


_FIELDS = ('book', 'author', 'publisher', 'source_format', 'source_pages', 'original_job')
_NAMES = ('publication.json', 'page_roles.json')
_INPUT_ERRORS = (OSError, ValueError, TypeError, KeyError)


def _read(path):
    try:
        with open(path, encoding='utf-8') as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _stamp(path):
    try:
        stat = os.stat(path) if path else None
        return (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino) if stat and stat.st_size else ()
    except OSError:
        return ()


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def _metadata(code, record):
    if record is None:
        library = _read(os.path.join(P.ROOT, 'app', 'data', 'library.json'))
        record = (library.get('books') or {}).get(code) or {}
    return tuple((key, record.get(key)) for key in _FIELDS)


def _original_pdf(metadata, preferred):
    record = dict(metadata)
    identifier = str(record.get('original_job') or '')
    uploads = os.path.join(P.ROOT, 'app', 'data', 'uploads')
    path = preferred
    if not path and record.get('source_format') == 'pdf' and re.fullmatch(r'\d{8}-\d{6}-[a-f0-9]{6}', identifier):
        path = os.path.join(uploads, identifier, 'original.pdf')
    if not path or os.path.islink(path) or not os.path.isfile(path):
        return None
    root, resolved = os.path.realpath(uploads), os.path.realpath(path)
    relative = os.path.relpath(path, uploads)
    if (not re.fullmatch(r'\d{8}-\d{6}-[a-f0-9]{6}/original\.pdf', relative.replace(os.sep, '/'))
            or os.path.relpath(resolved, root) != relative):
        return None
    return resolved


def _inputs(code, metadata, book, source_pdf):
    folder = os.path.join(P.OUT, code)
    name = book.get('book') or dict(metadata).get('book') or ''
    layout = os.path.join(P.RAW, os.path.basename(name) + '.layout.jsonl') if name else ''
    files = ('book.json', 'segments.jsonl', 'outline.jsonl', 'ocr/fields.json', 'ocr/publication.json', 'ocr/pages.jsonl')
    engine = [_stamp(os.path.join(folder, file)) for file in files]
    layout_stamp = _stamp(layout)
    original = _stamp(source_pdf)
    parsed = layout_stamp or engine[1]
    readable = bool(parsed and (not original or original[0] <= parsed[0]))
    revision = _digest([metadata, book.get('source_version'), layout_stamp, engine, original])
    origins = {'archive': _digest([book.get('source_version'), layout_stamp, engine[1]]),
               'pdf': _digest(original) if original else ''}
    return revision, readable, origins


def build_publication(code, record, book=None, *, source_pdf=None):
    metadata = _metadata(code, record)
    source_pdf = _original_pdf(metadata, source_pdf)
    current = book if book is not None else publication._book(code)
    revision, readable, origins = _inputs(code, metadata, current, source_pdf)
    if not readable:
        return {**_unavailable('publication', metadata, current), 'code': code, 'input_revision': revision}
    return {**_build(code, metadata, revision, 'publication', source_pdf), 'input_origins': origins}


def build_page_roles(code, record, book=None, *, source_pdf=None):
    metadata = _metadata(code, record)
    source_pdf = _original_pdf(metadata, source_pdf)
    current = book if book is not None else publication._book(code)
    revision, readable, origins = _inputs(code, metadata, current, source_pdf)
    if not readable:
        return {**_unavailable('pages', metadata, current), 'code': code, 'input_revision': revision}
    return {**_build(code, metadata, revision, 'pages', source_pdf), 'input_origins': origins}


def _build(code, metadata, revision, kind, source_pdf):
    record = dict(metadata)
    if kind == 'publication':
        result = publication.build(code, {code: record}, source_pdf=source_pdf)
    else:
        result = pages.build(code, source_format=record.get('source_format'), source_pdf=source_pdf)
    result['input_revision'] = revision
    return result


def _unavailable(kind, metadata, book):
    record = dict(metadata)
    name = book.get('book') or record.get('book') or ''
    if kind == 'publication':
        result = {'book': name, 'items': {key: publication._item(key, status='not_checked') for key in publication.TAGS},
                  'source': {'format': record.get('source_format'), 'pages': record.get('source_pages')},
                  'stats': {'found': 0, 'not_found': 0, 'needs_review': 0, 'not_checked': len(publication.TAGS)}}
    else:
        result = pages.classify_pages([], name, source_format=record.get('source_format'))
        result['source_format'] = record.get('source_format') or ''
    return {**result, 'read_state': 'source_unavailable'}


def _with_unreadable_metadata(pub, page_roles):
    source = pub.get('source') or {}
    if any(source.get(key) for key in ('cip_page', 'cip_seg', 'ocr_cip_page')) or pub.get('read_state') == 'source_unavailable':
        return pub
    unreadable = next((role for role in page_roles.get('roles') or []
                       if role.get('role') == 'copyright' and role.get('status') == 'unreadable'), None)
    if not unreadable:
        return pub
    changed = dict(pub)
    note = unreadable.get('note') or '疑似版权页的文字暂时无法完整读取。'
    for name in ('items', 'extra_items'):
        if name in pub:
            changed[name] = {
                key: {**item, 'status': 'unreadable', 'evidence': unreadable.get('evidence') or [], 'note': note}
                if item.get('status') == 'not_found' else item
                for key, item in pub[name].items()
            }
    stats = dict.fromkeys(pub.get('stats') or {}, 0)
    for item in changed.get('items', {}).values():
        status = item['status']
        stats[status] = stats.get(status, 0) + 1
    return {**changed, 'stats': stats}


_rebuild = lru_cache(maxsize=96)(_build)


def read_results(code, record=None, book=None, *, out=None, source_pdf=None):
    """Resolve stale products in memory, without changing the stored record or the original."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,24}', str(code or '')):
        return {}, {}
    root = out or P.OUT
    saved = [_read(os.path.join(root, code, name)) for name in _NAMES]
    if os.path.realpath(root) != os.path.realpath(P.OUT):
        # The engine must never rebuild a same-code book from a different library.
        return tuple(saved)
    current = book if book is not None else _read(os.path.join(root, code, 'book.json'))
    metadata = _metadata(code, record)
    source_pdf = _original_pdf(metadata, source_pdf)
    revision, readable, origins = _inputs(code, metadata, current, source_pdf)
    for snapshot in saved:
        prior = snapshot.get('input_origins') or {}
        if prior.get('archive') == origins['archive'] and prior.get('pdf') and prior['pdf'] != origins['pdf']:
            readable = False

    def read(kind, snapshot, version, expected):
        if readable and snapshot.get(version) == expected and snapshot.get('input_revision') == revision:
            return snapshot
        if readable:
            try:
                return deepcopy(_rebuild(code, metadata, revision, kind, source_pdf))
            except _INPUT_ERRORS:
                pass
        return _unavailable(kind, metadata, current)

    pub = read('publication', saved[0], 'rule_version', publication.PUBLICATION_RULE_VERSION)
    roles = read('pages', saved[1], 'schema_version', pages.PAGE_ROLES_VERSION)
    return _with_unreadable_metadata(pub, roles), roles
