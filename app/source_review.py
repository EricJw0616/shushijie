"""Explicit, versioned proofreading of one paragraph against the uploaded original."""
import copy
from bisect import bisect_right
from functools import lru_cache
import hashlib
import json
import os
import re
import secrets
import threading
from urllib.parse import quote, urlencode

import engine_bridge as E
import store


class SourceChanged(ValueError):
    pass


_FORMULA_ISSUE = 'formula_or_encoding'
_UNREAD_GLYPHS = re.compile(r'\(cid:\d+\)|\ufffd')
_FORMULA_AUDIT_NOTE = re.compile(r'有\s*\d+\s*段公式或特殊字符需对照原书核对[。]?$')
_QUALITY_OCR_SLOT = threading.BoundedSemaphore(1)


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def _verification_fingerprint(segment):
    return _hash({k: v for k, v in segment.items()
                  if k not in ('source_review', 'source_review_invalidations')})


def valid_verification(segment):
    review = segment.get('source_review') or {}
    return bool(review.get('id') and review.get('verified_fingerprint') == _verification_fingerprint(segment))


def mark_invalidated_verifications(segments, assets):
    changed = {anchor for s in segments if s.get('source_review') and not valid_verification(s)
               for anchor in (s.get('id'), s.get('锚点')) if anchor}
    for asset in assets:
        if any(ev.get('anchor') in changed for ev in asset.get('evidence') or []):
            asset.update(needs_structure_review=True, status='review',
                         source_verification_note='原文在上次核对后已变化，请重新对照原版核对当前段落。',
                         quality_note='原文核对记录已过期，请重新核对当前段落')


def source_version_entry(segment):
    """Proofreading without text edits must not invalidate unrelated approvals."""
    review = segment.get('source_review') or {}
    if valid_verification(segment):
        method, status = review.get('version_source_method'), review.get('version_ocr_status')
    else:
        method, status = segment.get('source_method'), segment.get('source_ocr_status')
    return ((segment.get('id'), segment.get('文本'), method, status) if status
            else (segment.get('id'), segment.get('文本')))


def _file_hash(path):
    try:
        digest = hashlib.sha256()
        with open(path, 'rb') as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return ''


def _generation(path):
    if path.endswith('marketing.json'):
        return (store.read_json(path, {}) or {}).get('generated_at')
    if path.endswith('understanding.json'):
        return (store.read_json(path, {}) or {}).get('ts')
    return None


def derivative_markers(code, *anchors):
    """Identify existing generations that directly used the corrected source."""
    import assets_service
    files = {'marketing': 'marketing.json', 'summary': 'understanding.json', 'theme': 'understanding.json',
             'quote': 'understanding.json', 'fact': 'cards.jsonl'}
    targets = set(filter(None, anchors))
    markers, versions = {}, {}
    for asset in assets_service.all_assets(code):
        filename = files.get(asset['kind'])
        used = {ev.get('anchor') for ev in asset['evidence']}
        used.update(asset.get('sampled_sections') or [])
        if filename and targets.intersection(used):
            if filename not in versions:
                path = os.path.join(E.OUT, code, filename)
                versions[filename] = {'file': filename, 'version': _file_hash(path), 'generation': _generation(path)}
            markers[asset['id']] = versions[filename]
    return markers


def mark_derivatives_stale(code, segments, assets):
    markers = {}
    for segment in segments:
        for aid, marker in (segment.get('source_review_invalidations') or {}).items():
            markers.setdefault(aid, []).append(marker)
    versions = {}
    for a in assets:
        for marker in markers.get(a['id'], []):
            if marker.get('file') not in ('marketing.json', 'understanding.json', 'cards.jsonl'):
                continue
            filename = marker['file']
            if filename not in versions:
                path = os.path.join(E.OUT, code, filename)
                versions[filename] = (_file_hash(path), _generation(path))
            digest, generation = versions[filename]
            if (marker.get('version') and digest == marker['version'] or
                    marker.get('generation') is not None and generation == marker['generation']):
                a.update(stale=True, status='review', source_corrected=True,
                         quality_note='所引用的原文已人工修正，请重新生成这项成果后核对；旧引文不能直接沿用')
                break


def _load(code):
    if not isinstance(code, str) or not store.is_code(code) or not store.get_record(code):
        raise ValueError('找不到这本书。')
    path = os.path.join(E.OUT, code, 'segments.jsonl')
    try:
        with open(path, 'rb') as handle:
            raw = handle.read()
        lines = raw.decode('utf-8').splitlines(keepends=True)
        rows = [(index, json.loads(line)) for index, line in enumerate(lines) if line.strip()]
    except (OSError, ValueError, UnicodeError):
        raise ValueError('原文段落无法完整读取，请先处理图书来源。')
    return path, raw, lines, rows


def _pdf(code):
    path = store.original_pdf(code)
    if not path or not os.path.isfile(path):
        return None
    try:
        import pypdfium2
        from pdf_source_preview import _RENDER_LOCK
        with _RENDER_LOCK:
            document = pypdfium2.PdfDocument(path)
            try:
                pages = len(document)
            finally:
                document.close()
        stat = os.stat(path)
        return {'pages': pages, 'stamp': [stat.st_size, stat.st_mtime_ns], 'path': path}
    except Exception:
        return None


_TEXT_FORMATS = {'txt': 'TXT', 'md': 'Markdown', 'docx': 'Word'}


@lru_cache(maxsize=2)
def _read_document(path, source_format, stamp):
    import ingest
    if source_format == 'docx':
        text = ingest._docx_text(path)
    else:
        with open(path, 'rb') as handle:
            text = ingest._decode_bytes(handle.read())
        if source_format == 'md':
            text = ingest._md_to_text(text)
    text = ingest._normalize(text)
    lines, offsets, compact = [], [], []
    length = 0
    for line in text.splitlines():
        normalized = ''.join(line.split())
        if not normalized:
            continue
        lines.append(line)
        offsets.append(length)
        compact.append(normalized)
        length += len(normalized)
    return lines, offsets, ''.join(compact)


def _document(code, source_format):
    if source_format not in _TEXT_FORMATS:
        return None
    path = store.original_source(code, _TEXT_FORMATS)
    if not path:
        return None
    try:
        stat = os.stat(path)
        stamp = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)
        lines, offsets, compact = _read_document(path, source_format, stamp)
        latest = os.stat(path)
        if (latest.st_size, latest.st_mtime_ns, latest.st_ctime_ns, latest.st_ino) != stamp:
            return None
        return {'stamp': stamp, 'lines': lines, 'offsets': offsets, 'compact': compact}
    except (OSError, ValueError):
        return None


def _document_excerpt(segment, document):
    if not document or not isinstance(segment.get('文本'), str):
        return ''
    needle = ''.join(segment['文本'].split())
    if not needle:
        return ''
    source = document['compact']
    start = source.find(needle)
    if start < 0 or source.find(needle, start + 1) >= 0:
        return ''
    offsets = document['offsets']
    first = bisect_right(offsets, start) - 1
    last = bisect_right(offsets, start + len(needle) - 1) - 1
    excerpt = '\n'.join(document['lines'][first:last + 1])
    if len(excerpt) > 100000:
        return ''
    return excerpt


def _eligibility(segment, pdf, source_format='', document_excerpt=''):
    if source_format in _TEXT_FORMATS:
        if not document_excerpt:
            return '无法在上传原件中唯一定位这段文字。请检查来源和段落定位后再核对。'
    else:
        if not pdf:
            return '原始 PDF 不可用，暂不能对照确认。请检查图书来源。'
        page = segment.get('source_page')
        if type(page) is not int or not 1 <= page <= pdf['pages']:
            return '这段原文没有有效的原版页码，暂不能对照确认。请检查图书来源。'
    if not isinstance(segment.get('文本'), str) or not segment['文本'].strip():
        return '这段原文缺少文字，不能用确认操作补成正文。请跳过或停用资料。'
    if (segment.get('source_kind') in ('blank', 'non_body', 'missing', 'no_text') or
            segment.get('source_ocr_status') in ('blank', 'non_body', 'no_text', 'failed', 'unavailable')):
        return '来源为空白、缺失或未成功识别，不能通过本步骤确认为正文。请跳过或停用资料。'
    if segment.get('source_structure_suspect') or segment.get('source_issue'):
        return '这段原文存在章节结构或归属问题，文字核对不能解除。请跳过或停用资料，另行处理来源结构。'
    issue = segment.get('source_layout_issue')
    if segment.get('source_layout_suspect') and issue not in ('ocr_review', 'vertical_text_order', 'formula_or_encoding'):
        return '此处版面问题不能通过单段文字确认解决。请跳过或停用资料，另行处理来源结构。'
    return ''


def _revision(segment, pdf):
    return _hash([segment, pdf['stamp'] if pdf else None])


def _public_segment(code, segment, pdf, source_format='', document=None):
    document_excerpt = _document_excerpt(segment, document)
    reason = _eligibility(segment, pdf, source_format, document_excerpt)
    page = segment.get('source_page')
    issues = []
    if segment.get('source_ocr_status') not in (None, '', 'body'):
        issues.append('识别文字待核对')
    if segment.get('source_layout_suspect'):
        issues.append('版面文字与阅读顺序待核对')
    if segment.get('source_structure_suspect') or segment.get('source_issue'):
        issues.append('章节结构或归属待处理')
    if segment.get('source_review') and not valid_verification(segment):
        issues.append('原文在上次核对后已变化')
    review = segment.get('source_review') if valid_verification(segment) else None
    return {'anchor': segment['id'], 'revision': _revision(segment, document or pdf), 'text': segment.get('文本') or '',
            'chapter': segment.get('篇') or '', 'source_page': page,
            'document_label': _TEXT_FORMATS.get(source_format, ''), 'document_excerpt': document_excerpt,
            'source_url': '#/book/' + quote(code, safe='') + '/text/' + quote(segment['id'], safe=''),
            'pdf_url': ('/api/book/source?' + urlencode({'code': code}) + '#page=%d' % page
                        if pdf and type(page) is int and 1 <= page <= pdf['pages'] else ''),
            'preview_url': ('/api/book/source-page?' + urlencode({'code': code, 'page': page})
                            if pdf and type(page) is int and 1 <= page <= pdf['pages'] else ''),
            'can_verify': not reason, 'blocked_reason': reason, 'issues': issues, 'has_issue': bool(issues),
            'review': {k: review[k] for k in ('id', 'at', 'action')} if review else None}


def _page_corrections(code):
    from page_review import _path
    if not os.path.isfile(_path(code)):
        return {}
    return {row['id']: row for row in store.source_rows(code) if row.get('source_page_review')}


def get_context(code, asset_id):
    import assets_service as assets
    _, _, _, rows = _load(code)
    asset = assets.get_asset(asset_id)
    if not asset or asset.get('code') != code or asset.get('kind') != 'marketing':
        raise ValueError('营销资料已更新，请重新选择。')
    by_id = {s['id']: s for _, s in rows if s.get('id')}
    by_id.update({s['锚点']: s for _, s in rows if s.get('锚点')})
    current, current_ids, current_display = store.source_index(code)
    source_format = (store.get_record(code) or {}).get('source_format', '')
    pdf = _pdf(code) if source_format not in _TEXT_FORMATS else None
    document = _document(code, source_format)
    seen, segments, missing, evidence = set(), [], [], []
    for ev in asset.get('evidence') or []:
        anchor = ev.get('anchor') or ev.get('seg') or ''
        index = current_ids.get(anchor, current_display.get(anchor))
        persisted = by_id.get(anchor)
        segment = current[index] if index is not None else persisted
        if not segment:
            missing.append(anchor)
        else:
            corrected = segment.get('column_review_status') == 'confirmed'
            page_corrected = segment.get('source_page_review')
            public = _public_segment(code, segment if corrected or page_corrected else persisted or segment,
                                     pdf, source_format, document)
            native = segment.get('source_method') == 'pdf_native_columns'
            if page_corrected:
                public.update(can_verify=False, blocked_reason='这段文字已通过 PDF 页面核对写入原文。')
            elif native:
                public.update(can_verify=False, blocked_reason='这段引文按原版 PDF 分栏读取，可打开原页核对。')
            elif corrected:
                public.update(can_verify=False, blocked_reason='这段已对照原版修正分栏文字。')
            elif index is None or segment.get('source_layout_issue') == 'mixed_columns':
                issue = '此处旧识别文字存在串栏，须对照原版 PDF 页面重新核对。'
                public.update(can_verify=False, blocked_reason=issue, issues=[*public['issues'], issue], has_issue=True)
            evidence.append({'anchor': segment['id'], 'quote': ev.get('quote') or '',
                             'chapter': segment.get('source_heading') or segment.get('篇') or '',
                             'source_page': segment.get('source_page'), 'text': segment.get('文本') or '',
                             'source_url': public['source_url'], 'pdf_url': public['pdf_url']})
            if segment['id'] not in seen:
                seen.add(segment['id'])
                if asset['status'] == 'rejected':
                    public.update(can_verify=False, blocked_reason='这条营销资料已停用，当前仅供回顾处理记录。')
                if public['issues'] or public['review'] or native or corrected or page_corrected:
                    segments.append(public)
    segments.sort(key=lambda s: (not bool(s['issues']), s['source_page'] or 0))
    reasons = assets._approval_reasons(asset)
    return {'code': code, 'asset_id': asset['id'], 'revision': asset['revision'], 'title': asset['title'], 'text': asset['text'],
            'reason': asset.get('explanation') or '', 'basis': asset.get('basis') or '',
            'legacy_id': asset.get('legacy_id') or '', 'status': asset['status'],
            'segments': segments, 'evidence': evidence, 'missing_anchors': missing, 'has_original_pdf': bool(pdf),
            'pending_segments': [s for s in segments if s['has_issue']],
            'pending_count': sum(s['has_issue'] for s in segments) + len(missing),
            'report_url': '#/report/' + quote(code, safe=''),
            'requires_regeneration': bool(asset.get('stale')),
            'can_proceed': asset['status'] != 'rejected' and not reasons and not missing, 'blocked_reasons': reasons,
            'message': '逐段对照原版核对文字。完成原文核对后，仍需单独确认营销资料。'}


def _ignored_quality_path(code):
    return os.path.join(store.DATA, 'source_reviews', code, 'ignored-quality.json')


@lru_cache(maxsize=128)
def _quality_candidates(code, segment_file, modified, size, audited_anchors):
    # Keep only flagged rows across library visits. Re-parsing this book changes the cache key.
    issues = set(audited_anchors)
    candidates = []
    for segment in store._seg_rows(code)[0]:
        anchor = segment.get('id')
        if not anchor:
            continue
        review = segment.get('source_review') or {}
        audited = anchor in issues or (segment.get('篇序') or 0) > 0
        if audited and segment.get('source_layout_issue') == _FORMULA_ISSUE:
            candidates.append((segment, None))
        elif (anchor in issues or review.get('original_layout_issue') == _FORMULA_ISSUE) and valid_verification(segment):
            candidates.append((segment, review))
    return candidates


def quality_review(code, column_summary=None):
    """Read current paragraph decisions for the formula/encoding audit."""
    empty = {'items': [], 'pending': 0}
    if not isinstance(code, str) or not store.is_code(code) or not store.get_record(code):
        return empty
    segment_file = os.path.join(E.OUT, code, 'segments.jsonl')
    try:
        stat = os.stat(segment_file)
    except FileNotFoundError:
        return empty
    report = store.read_json(os.path.join(E.OUT, code, 'quality.json'), {}) or {}
    issues = (report.get('structure') or {}).get('公式或字符待核对段') or []
    candidates = _quality_candidates(code, segment_file, stat.st_mtime_ns, stat.st_size, tuple(issues))
    if not candidates:
        return empty
    if column_summary is None:
        from column_evidence import review_summary
        book = E.book_json(code) or {}
        column_summary = review_summary(code, book.get('book') or store.get_record(code).get('book') or '')
    recovered = set(column_summary.get('recovered_encoding_anchors', ()))
    pdf = _pdf(code)
    ignored = store.read_json(_ignored_quality_path(code), {}) or {}
    items = []
    page_corrections = _page_corrections(code)
    for segment, reviewed in candidates:
        page_corrected = page_corrections.get(segment['id'])
        if page_corrected and valid_verification(page_corrected):
            segment, reviewed = page_corrected, page_corrected['source_review']
        if segment['id'] in recovered and not reviewed:
            continue
        item = _public_segment(code, segment, pdf)
        dismissed = ignored.get(item['anchor']) or {}
        if dismissed.get('revision') != item['revision']:
            dismissed = {}
        unread = bool(_UNREAD_GLYPHS.search(item['text']))
        item.update(page=item['source_page'], has_original_pdf=bool(item['pdf_url']),
                    status='confirmed' if reviewed else 'ignored' if dismissed else 'pending',
                    updated_at=(reviewed or dismissed).get('at'),
                    issue_label='文字编码异常' if unread else '公式或特殊字符待核对',
                    can_confirm_unchanged=item['can_verify'] and not unread)
        items.append(item)
    return {'items': items, 'pending': sum(item['status'] == 'pending' for item in items),
            **({'recovered_encoding_anchors': sorted(recovered)} if recovered else {})}


def book_alerts(record, book, report, review, page_reviews=None, columns=None):
    """Project current actions while keeping the original audit and approval intact."""
    from page_review import count_pages
    audit = report.get('structure') or book.get('结构审计') or {}
    audit_flag = bool(audit.get('异常') or audit.get('结构待复核'))
    notes = list(report.get('issues') or [])
    if audit_flag:
        notes.append(audit.get('说明') or '')
    parts = list(dict.fromkeys(part.strip() for note in notes if isinstance(note, str)
                               for part in re.split(r'[；;\n]+', note) if part.strip()))
    audited_anchors = set(audit.get('公式或字符待核对段') or [])
    review_anchors = {item.get('anchor') for item in (review.get('items') or [])}
    review_anchors.update(review.get('recovered_encoding_anchors', ()))
    live_formula = bool(review_anchors) and (audited_anchors <= review_anchors if audited_anchors else
                                            any(_FORMULA_AUDIT_NOTE.fullmatch(part) for part in parts))
    if live_formula:
        parts = [part for part in parts if not _FORMULA_AUDIT_NOTE.fullmatch(part)
                 and not part.startswith('重复篇名')]
    other = bool(parts or audit.get('结构待复核') or audit.get('破损正文段') or audit.get('图片为主正文页')
                 or report.get('invalid_anchors')
                 or (audit_flag and not live_formula))
    archive_pending = not record.get('confirmed') and (
        record.get('classification_review_requested') or book.get('拒判') or (record.get('type_source') != 'manual' and book.get('置信') in ('中', '低'))
        or (record.get('status') == 'pending' and not book.get('置信') and not audit_flag
            and not other and not review.get('items') and not record.get('source_page_issues')))
    return {'archive_pending': bool(archive_pending),
            'has_other_audit': other, 'audit_detail': '；'.join(parts),
            'page_pending': count_pages(record, page_reviews or {}, columns)['pending']}


def _reader_queue(code, record, book, alerts, pages, page_work, columns, column_work, text_review):
    """Present only a located decision the reviewer can make now."""
    from page_review import GROUPS

    if record.get('status') == 'failed':
        return {'items': [], 'diagnostics_count': 0}
    base = '#/report/' + quote(code, safe='')
    book_route = '#/book/' + quote(code, safe='')
    items = []
    resolved = {'accepted', 'ignored', 'resolved'}
    waiting_pages = {page for page in store._source_issue_pages(record, GROUPS)
                     if (pages.get(str(page)) or {}).get('status') not in resolved}
    column_pages = set(columns.get('partial', ())) | set(columns.get('unresolved', ()))
    located_work = set()

    def locate(identifier, kind, page, title, reason, action_label, href, outcome, anchor=None):
        items.append({'id': identifier, 'kind': kind, 'title': title, 'location': f'PDF 第 {page} 页',
                      'page': page, 'reason': reason, 'action_label': action_label, 'href': href,
                      'outcome': outcome, **({'anchor': anchor} if anchor else {})})
        located_work.add((page, anchor))

    for work in page_work:
        page, role = work['page'], work['role']
        if page not in waiting_pages:
            continue
        if role == 'body':
            title = '核对标出的原字' if work.get('one_character') else '核对标出的文字'
            reason = '系统已恢复可读正文，标出了一处需要对照原页的文字。'
            outcome = '保存后更新入库原文，保留这处的 PDF 页码。'
        elif role == 'table':
            title = '核对这张表格'
            reason = '系统在原页定位了一张表格，可以逐格对照表头、数字和单位。'
            outcome = '保存本页表格和核对记录。'
        else:
            continue
        locate(f'page:{page}', 'page', page, title, reason, '打开核对',
               base + '?' + urlencode({'review': 1, 'page': page}), outcome, work.get('anchor'))

    for work in column_work:
        page, anchor = work['page'], work['anchor']
        if page not in column_pages or (page, anchor) in located_work:
            continue
        locate(f'column:{page}:{anchor}', 'column', page, '核对标出的公式',
               '原页已标出公式的位置，请核对上标和单位。', '打开核对',
               base + '?' + urlencode({'review': 1, 'column': page, 'anchor': anchor}),
               '保存后更新这段入库原文，并保留核对记录。', anchor)

    blocked_text = 0
    for work in text_review.get('items') or []:
        if work.get('status') != 'pending':
            continue
        page, anchor = work.get('page'), work.get('anchor')
        if (page, anchor) in located_work:
            continue
        if not (work.get('can_verify') and type(page) is int and page > 0 and anchor):
            blocked_text += 1
            continue
        reason = ('这段识别文字含乱码，请先定位原页文字再核对。' if not work.get('can_confirm_unchanged') else
                  '这段有公式或特殊字符。请对照原页检查读法和字符。')
        locate(f'text:{anchor}', 'text', page, '核对这一段原文', reason, '打开核对',
               book_route + '/quality?' + urlencode({'anchor': anchor}),
               '保存核对结果；修订的文字会更新到入库原文。', anchor)

    covered_pages = {item['page'] for item in items if item['kind'] == 'page'}
    covered_columns = {item['page'] for item in items if item['kind'] == 'column'}
    diagnostics_count = (len(waiting_pages - column_pages - covered_pages) + len(column_pages - covered_columns)
                         + blocked_text + bool(alerts['has_other_audit']))
    items.sort(key=lambda item: (item['page'], item['id']))
    if alerts['archive_pending']:
        prototype = record.get('prototype_override') or book.get('原型')
        label = E.PROTO_NAMES.get(prototype)
        if (label and book.get('依据') and not book.get('拒判')) or record.get('classification_review_requested'):
            items.append({'id': 'classification', 'kind': 'classification', 'title': '确认参考书型',
                          'location': '图书档案',
                          'reason': f'当前建议为「{label}」。可采用建议或更改书型。' if label else
                          '此前已重新打开书型核对。可在档案中选择参考书型。',
                          'action_label': '查看书型依据', 'href': book_route + '/audit',
                          'outcome': '保存你采用的书型。调整后可按该书型重新处理。'})
        else:
            diagnostics_count += 1
    return {'items': items, 'diagnostics_count': diagnostics_count}


def book_checks(code, record, book):
    """All book views use the same current decisions, including reopened reminders."""
    import page_review
    from column_review import review_tasks
    from column_evidence import review_summary
    quality = store.read_json(os.path.join(E.OUT, code, 'quality.json'), {}) or {}
    title = book.get('book') or record.get('book') or ''
    columns = dict(review_summary(code, title, None))
    column_candidates = columns.pop('_formula_work', {})
    review = quality_review(code, columns)
    pages, focused, page_work = page_review.book_status(code, record, book)
    if focused:
        columns = {**columns, **{key: [page for page in columns.get(key, ()) if page not in focused]
                                 for key in ('partial', 'unresolved', 'historical') if key in columns}}
    record = page_review.current_page_record(record, columns)
    alerts = book_alerts(record, book, quality, review, pages, columns)
    structure = None
    if alerts['has_other_audit']:
        audit = quality.get('structure') or book.get('结构审计') or {}
        segment_file = os.path.join(E.OUT, code, 'segments.jsonl')
        try:
            stamp = os.stat(segment_file).st_mtime_ns
        except FileNotFoundError:
            stamp = None
        evidence = _hash([record.get('original_job'), book.get('source_version'), stamp, audit,
                          quality.get('issues'), quality.get('invalid_anchors')])
        saved = store.read_json(_structure_decision_path(code), {}) or {}
        ignored = saved.get('evidence') == evidence and saved.get('status') == 'ignored'
        structure = {'status': 'ignored' if ignored else 'pending', 'detail': alerts['audit_detail'],
                     'revision': _hash([evidence, saved]), 'evidence': evidence}
        if ignored:
            alerts = {**alerts, 'has_other_audit': False, 'audit_detail': ''}
    actions = []
    if alerts['archive_pending']:
        actions.append({'kind': 'classification', 'label': '确认参考书型'})
    if alerts['page_pending']:
        actions.append({'kind': 'pages', 'label': f"{alerts['page_pending']} 页待查看"})
    handled_pages = {int(page) for page, row in pages.items() if row.get('status') in ('accepted', 'ignored')}
    # Page classification decisions do not resolve individual legacy interleavings.
    handled_pages.difference_update(columns.get('anchors', {}))
    pending_columns = len((set(columns.get('partial', [])) | set(columns.get('unresolved', []))) - handled_pages)
    if pending_columns:
        actions.append({'kind': 'columns', 'label': f'{pending_columns} 页分栏待核对'})
    if review['pending']:
        actions.append({'kind': 'text', 'label': f"{review['pending']} 段原文待核对"})
    if alerts['has_other_audit']:
        actions.append({'kind': 'structure', 'label': '查看章节和出处问题'})
    column_work = review_tasks(code, record, {page: rows for page, rows in column_candidates.items()
                                              if page not in focused and page not in handled_pages})
    queue = _reader_queue(code, record, book, alerts, pages, page_work, columns, column_work, review)
    return {'quality': quality, 'review': review, 'pages': pages, 'columns': columns,
            'alerts': alerts, 'structure': structure, 'actions': actions, 'review_queue': queue}


def _structure_decision_path(code):
    return os.path.join(store.DATA, 'source_reviews', code, 'structure-reminder.json')


def save_structure_reminder(body):
    code, action = body.get('code'), body.get('action')
    if not isinstance(code, str) or not store.is_code(code) or action not in ('ignored', 'pending'):
        raise ValueError('请选择要处理的章节提醒。')
    with store._lock('quality-review-' + code):
        record = store.get_record(code)
        if not record:
            raise ValueError('找不到这本书。')
        current = book_checks(code, record, E.book_json(code))['structure']
        if not current or current['revision'] != body.get('revision'):
            raise SourceChanged('章节检查已更新，请重新查看。')
        store.write_json(_structure_decision_path(code), {'evidence': current['evidence'], 'status': action,
                                                          'at': store.now()})


def handled_upload_reminders(job, checks, record):
    """Only resolve a job whose entire outstanding work was a documented reminder."""
    if (job.get('kind') != 'upload' or job.get('status') != 'partial' or not record
            or job.get('error') or job.get('historical_quality_warning')
            or (record.get('original_job') or record.get('last_job')) != (job.get('original_job') or job.get('id'))
            or checks['actions']):
        return False
    if any(state not in ('done', 'not_requested') for state in (job.get('outputs') or {}).values()):
        return False
    clauses = list(job.get('warnings') or [])
    for step in job.get('steps') or []:
        if step.get('status') in ('done', 'skipped', 'not_applicable'):
            continue
        if step.get('key') != 'audit' or step.get('status') != 'partial':
            return False
        clauses.append(step.get('detail') or '')
    for note in clauses:
        note = re.sub(r'^[⚠！!\s]*(?:本书质量待复核[：:]\s*)?', '', str(note))
        for part in re.split('[；;\n]', note):
            structure = checks.get('structure') or {}
            if structure.get('status') == 'ignored' and part.strip() in structure['detail'].split('；'):
                continue
            if _FORMULA_AUDIT_NOTE.fullmatch(part.strip()) and checks['review']['items']:
                continue
            if (re.fullmatch(r'有 \d+ 页的图片文字未能识别，建议对照 PDF 原页检查。?', part.strip())
                    and checks['pages']):
                continue
            return False
    return bool(clauses)


def _current_quality_item(body):
    code, anchor = body.get('code'), body.get('anchor')
    item = next((row for row in quality_review(code)['items'] if row['anchor'] == anchor), None)
    if not item or item['revision'] != body.get('revision'):
        raise SourceChanged('原文或底本已变化，请重新打开核对。')
    return item


@lru_cache(maxsize=16)
def _recognize_scope(path, page, revision, text):
    import pdf_ocr
    if not _QUALITY_OCR_SLOT.acquire(blocking=False):
        raise RuntimeError('正在识别另一段文字，请稍后重试。')
    try:
        return pdf_ocr.paragraph_preview(text, pdf_ocr.read_page(path, page))
    finally:
        _QUALITY_OCR_SLOT.release()


def _quality_preview(code, item):
    path = store.original_pdf(code)
    if not item['can_verify'] or not path:
        raise ValueError(item['blocked_reason'] or '原 PDF 暂不可用，请核对来源文件。')
    result = _recognize_scope(path, item['page'], item['revision'], item['text'])
    if not result:
        raise ValueError('没有从原页可靠地定位这段文字。可重试，或暂时忽略这条提醒。')
    return result


def recognize_quality(body):
    if not isinstance(body, dict):
        raise ValueError('请重新打开待核对的段落。')
    item = _current_quality_item(body)
    if item['status'] != 'pending' or not _UNREAD_GLYPHS.search(item['text']):
        raise ValueError('这段文字的处理状态已变化，请刷新任务。')
    preview = _quality_preview(body['code'], item)
    if _current_quality_item(body)['status'] != 'pending':
        raise SourceChanged('这段文字的处理状态已变化，请刷新任务。')
    note = ('这段文字已从原页重新识别。对照原页检查文字和顺序后，可以保存。' if preview['can_replace']
            else '入库时把相邻文字拼在一起，已识别出其中一段供参考。原页需要重新按版面整理，可先忽略提醒。')
    return {**preview, 'note': note}


def save_quality_review(body):
    if not isinstance(body, dict):
        raise ValueError('请重新打开待核对的段落。')
    code, action, anchor = body.get('code'), body.get('action'), body.get('anchor')
    if not isinstance(code, str) or not store.is_code(code) or action not in ('confirmed', 'ignored', 'pending'):
        raise ValueError('核对操作无效。')
    with store._lock('quality-review-' + code):
        item = _current_quality_item(body)
        if item['status'] == 'confirmed':
            raise SourceChanged('这段文字已完成核对，请刷新任务。')
        if action == 'confirmed':
            if body.get('confirmed') is not True:
                raise ValueError('请明确勾选已对照原版核对这段文字。')
            if _UNREAD_GLYPHS.search(item['text']) and isinstance(body.get('text'), str) and not _UNREAD_GLYPHS.search(body['text']):
                if not _quality_preview(code, item)['can_replace']:
                    raise ValueError('原页需要重新按版面整理，请先忽略提醒或保留待核对。')
            update = {key: body[key] for key in ('code', 'anchor', 'revision', 'confirmed', 'text') if key in body}
            result = verify(update, quality_only=True)
            return {'quality_review': quality_review(code), 'changed': result['changed']}
        path = _ignored_quality_path(code)
        ignored = store.read_json(path, {}) or {}
        if action == 'ignored':
            ignored[anchor] = {'revision': item['revision'], 'at': store.now()}
        else:
            ignored.pop(anchor, None)
        store.write_json(path, ignored)
        return {'quality_review': quality_review(code)}


def verify(body, *, quality_only=False, actor='本地编辑'):
    import assets_service as assets
    from column_evidence import mixed_columns
    if not isinstance(body, dict) or body.get('confirmed') is not True:
        raise ValueError('请明确勾选已对照原版核对这段文字。')
    code, anchor = body.get('code'), body.get('anchor')
    if not isinstance(code, str) or not store.is_code(code) or not isinstance(anchor, str) or len(anchor) > 200:
        raise ValueError('原文定位无效，请重新打开核对步骤。')
    with store._lock('source-review-' + code), store._lock('asset-reviews'):
        if anchor in _page_corrections(code):
            raise SourceChanged('这段原文已通过页面核对更新，请重新打开。')
        path, raw, lines, rows = _load(code)
        hits = [(index, s) for index, s in rows if s.get('id') == anchor]
        if len(hits) != 1:
            raise ValueError('原文段落已变化或无法唯一定位，请重新打开核对步骤。')
        index, original = hits[0]
        if body.get('asset_id'):
            asset = assets.get_asset(body['asset_id'])
            if (not asset or asset['code'] != code or asset['kind'] != 'marketing' or asset['status'] == 'rejected' or
                    not any(ev.get('anchor') in (anchor, original.get('锚点')) for ev in asset['evidence'])):
                raise ValueError('这段原文不属于当前营销资料，请重新打开核对步骤。')
        source_format = (store.get_record(code) or {}).get('source_format', '')
        pdf = _pdf(code) if source_format not in _TEXT_FORMATS else None
        document = _document(code, source_format)
        source = document or pdf
        if body.get('revision') != _revision(original, source):
            raise SourceChanged('原文或底本已变化，请重新打开当前段落核对，之前的操作未保存。')
        title = E.book_json(code).get('book') or original.get('书')
        if mixed_columns(title, original, original.get('文本')):
            raise ValueError('此处旧识别文字存在串栏，须对照原版 PDF 页面重新核对。')
        layout_issue = original.get('source_layout_issue')
        if quality_only and layout_issue != _FORMULA_ISSUE:
            raise SourceChanged('这段文字的核对状态已变化，请刷新任务。')
        excerpt = _document_excerpt(original, document)
        reason = _eligibility(original, pdf, source_format, excerpt)
        if reason:
            raise ValueError(reason)
        text = body.get('text', original['文本'])
        if not isinstance(text, str) or not text.strip() or len(text) > 100000 or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', text):
            raise ValueError('请填写完整且有效的单段文字，不能保存空白或控制字符。')
        if layout_issue == _FORMULA_ISSUE and _UNREAD_GLYPHS.search(text):
            raise ValueError('这段文字还有未读出的字符，请对照原页修正后再保存。')
        changed = text != original['文本']
        if changed and document and ''.join(text.split()) != ''.join(original['文本'].split()):
            raise ValueError('这处原件与已定位段落的文字内容一致。请通过重新解析处理文字缺失或内容差异。')
        updated = copy.deepcopy(original)
        invalidated = []
        if changed:
            markers = derivative_markers(code, anchor, original.get('锚点'))
            updated.setdefault('source_review_invalidations', {}).update(markers)
            invalidated = list(markers)
            updated.update(文本=text, 字数=len(re.findall(r'[\u3400-\u9fff]', text)))
        updated.pop('source_layout_suspect', None)
        updated.pop('source_layout_issue', None)
        if updated.get('source_ocr_status'):
            updated['source_ocr_status'] = 'body'
        old_review = original.get('source_review') if valid_verification(original) else {}
        rid, at = 'sr-' + secrets.token_hex(12), store.now()
        review = {'id': rid, 'at': at, 'action': 'corrected' if changed else 'verified',
                  'actor': actor, 'confirmed': True,
                  'version_source_method': (old_review or {}).get('version_source_method', original.get('source_method')),
                  'version_ocr_status': (old_review or {}).get('version_ocr_status', original.get('source_ocr_status'))}
        original_issue = (old_review or {}).get('original_layout_issue') or layout_issue
        if original_issue:
            review['original_layout_issue'] = original_issue
        review['verified_fingerprint'] = _verification_fingerprint(updated)
        updated['source_review'] = review
        # The audit record contains the complete previous paragraph. The commit
        # marker in segments.jsonl distinguishes applied records from interrupted
        # attempts without requiring a second post-commit write.
        audit = {'id': rid, 'code': code, 'anchor': anchor, 'at': at, 'action': review['action'],
                 'actor': review['actor'], 'confirmed': True, 'before': original, 'after': updated,
                 'source_revision': body['revision'], 'source_stamp': source['stamp'],
                 'pdf_stamp': pdf['stamp'] if pdf else None,
                 'invalidated_asset_ids': invalidated}
        store.write_json(os.path.join(store.DATA, 'source_reviews', code, rid + '.json'), audit)
        if _file_hash(path) != hashlib.sha256(raw).hexdigest():
            raise SourceChanged('保存前发现原文已更新，请重新打开核对步骤；此次未改写原文。')
        newline = '\r\n' if lines[index].endswith('\r\n') else '\n' if lines[index].endswith('\n') else ''
        lines[index] = json.dumps(updated, ensure_ascii=False) + newline
        store._atomic_write(path, ''.join(lines))
    return {'code': code, 'anchor': anchor, 'revision': _revision(updated, source), 'changed': changed,
            'review': {k: review[k] for k in ('id', 'at', 'action')},
            'requires_regeneration': changed, 'invalidated_asset_ids': invalidated,
            'segment': _public_segment(code, updated, pdf, source_format, document),
            'message': ('原文修正已保存。请重新生成受影响的营销资料后核对；当前旧资料尚未确认。' if changed else
                        '这段原文的核对已保存。其他异常段仍需逐段处理，之后再确认营销资料。')}


def _only_digits_inserted(before, after):
    if not isinstance(after, str) or not len(before) < len(after) <= 100000:
        return False
    position = 0
    for char in after:
        if position < len(before) and char == before[position]:
            position += 1
        elif char not in '0123456789':
            return False
    return position == len(before)


def apply_number_repairs(code, segment_sha256, pdf_sha256, candidates):
    """Apply a native-PDF repair plan under the same lock as editor changes."""
    import assets_service as assets
    if not candidates:
        return {'applied': 0, 'backup': None}
    if not isinstance(code, str) or not store.is_code(code):
        raise ValueError('修复书码无效。')
    with store._lock('enqueue-book-job'), store._lock('source-review-' + code), store._lock('asset-reviews'):
        if any(job['status'] in ('running', 'queued') for job in store.list_jobs(500)):
            raise ValueError('还有任务运行。请在空闲维护时段执行存量修复。')
        path, raw, lines, rows = _load(code)
        pdf = _pdf(code)
        if hashlib.sha256(raw).hexdigest() != segment_sha256 or not pdf or _file_hash(pdf['path']) != pdf_sha256:
            raise SourceChanged('修复计划与当前段落或 PDF 原件不一致。请重新生成计划。')
        by_anchor = {}
        for index, segment in rows:
            anchor = segment.get('id')
            if anchor:
                by_anchor.setdefault(anchor, []).append((index, segment))
        prepared = {}
        for candidate in candidates:
            anchor, page = candidate['anchor'], candidate['page']
            hits = by_anchor.get(anchor, [])
            if anchor in prepared or len(hits) != 1 or type(page) is not int or not 1 <= page <= pdf['pages']:
                raise ValueError('修复计划中的段落或 PDF 页不唯一。')
            index, before = hits[0]
            text = before.get('文本')
            if (not isinstance(text, str) or text != candidate['before'] or
                    before.get('source_page') != candidate.get('current_page') or
                    before.get('source_page') not in (None, page) or
                    before.get('source_review') or
                    any(before.get(key) for key in ('source_structure_suspect', 'source_layout_suspect', 'source_issue')) or
                    not _only_digits_inserted(text, candidate.get('after'))):
                raise SourceChanged('存在段落变化、既有审校或不符合数字补回规则的候选。请重新检查计划。')
            updated = copy.deepcopy(before)
            updated['文本'] = candidate['after']
            prepared[anchor] = (index, updated)
        filenames = {'marketing': 'marketing.json', 'summary': 'understanding.json',
                     'quote': 'understanding.json', 'theme': 'understanding.json', 'fact': 'cards.jsonl'}
        versions = {}
        display_to_id = {segment.get('锚点'): segment['id'] for _, segment in rows
                         if segment.get('锚点') and segment.get('id')}
        for asset in assets.all_assets(code):
            filename = filenames.get(asset['kind'])
            if not filename or not asset.get('evidence'):
                continue
            hits = {display_to_id.get(ev['anchor'], ev['anchor']) for ev in asset['evidence'] if ev.get('anchor')}
            for anchor in hits.intersection(prepared):
                if filename not in versions:
                    artifact = os.path.join(E.OUT, code, filename)
                    versions[filename] = {'file': filename, 'version': _file_hash(artifact),
                                          'generation': _generation(artifact)}
                prepared[anchor][1].setdefault('source_review_invalidations', {})[asset['id']] = versions[filename]
        if _file_hash(path) != segment_sha256 or _file_hash(pdf['path']) != pdf_sha256:
            raise SourceChanged('文件在修复过程中发生变化。此次未写入。')
        repair_id = 'number-' + secrets.token_hex(12)
        backup_dir = os.path.join(store.DATA, 'source_backups', code, repair_id)
        os.makedirs(backup_dir, mode=0o700)
        backup = os.path.join(backup_dir, 'segments.jsonl')
        store._atomic_write(backup, raw.decode('utf-8'))
        store.write_json(os.path.join(backup_dir, 'repair.json'),
                         {'id': repair_id, 'code': code, 'at': store.now(), 'original_pdf_sha256': pdf_sha256,
                          'segments_sha256': segment_sha256, 'candidates': candidates})
        for index, updated in prepared.values():
            newline = '\r\n' if lines[index].endswith('\r\n') else '\n' if lines[index].endswith('\n') else ''
            lines[index] = json.dumps(updated, ensure_ascii=False) + newline
        store._atomic_write(path, ''.join(lines))
        return {'applied': len(prepared), 'backup': backup}
