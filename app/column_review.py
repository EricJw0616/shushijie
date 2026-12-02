"""Decisions on individual interleaved paragraphs, shared by reports, reading and search."""
import os
import re
import secrets
from collections import Counter

import column_evidence as columns
import column_locations
import engine_bridge as E
import page_review
import source_review
import store


_SENTENCE_END = re.compile(r'[。！？!?；;.…][”’」』）》】\)\]"\']*$')


def _path(code):
    return os.path.join(store.DATA, 'source_reviews', code, 'columns.json')


def _stamps(code, book):
    def stamp(path):
        try:
            return columns._pdf_stamp(path) if path else None
        except OSError:
            return None
    return stamp(store.original_pdf(code)), stamp(columns._layout_path(book))


def _version(code, row, stamps):
    if row.get('source_formula_box'):
        return source_review._hash([code, row['id'], row['source_page'], row['文本'],
                                    row['source_formula_box'], row.get('source_formula_marks', []), stamps])
    return source_review._hash([code, row, stamps])


def _state(row, saved, version):
    entry = saved.get(row['id']) or {}
    return entry if entry.get('version') == version else {}


def current_decisions(code, book, pending, rows, proofs=None, layouts=None):
    """Match decisions to this exact source revision. Restoring a reminder clears the decision."""
    saved = store.read_json(_path(code), {})
    if not saved:
        return {}
    stamps = _stamps(code, book)
    decisions = {}
    for page, (indices, _, _) in pending.items():
        for index in indices:
            row = rows[index]
            anchor = row.get('id')
            if anchor in saved:
                before = dict(row, source_layout_suspect=True, source_layout_issue='mixed_columns')
                entry = _state(before, saved, _version(code, before, stamps))
                if entry.get('status') in ('confirmed', 'ignored'):
                    decisions.setdefault(page, {})[anchor] = (before, entry)
    # A formula may become machine-readable in a later release. Bind the editor's
    # saved text to the same rectangle of the unchanged original before reflow.
    for anchor, entry in saved.items():
        before = entry.get('formula_source')
        if not before or entry.get('status') not in ('confirmed', 'ignored'):
            continue
        page = before['source_page']
        proof = (proofs or {}).get(page) or {}
        if not proof.get('full_coverage') or not _state(before, saved, _version(code, before, stamps)):
            continue
        sheet = layouts[page][1]
        scale = (sheet['w'], sheet['h'], sheet['w'], sheet['h'])
        target = [v * size for v, size in zip(before['source_formula_box'], scale)]
        matches = [r['t'] for band in proof.get('line_bands', ()) for r in band
                   if all(abs(r.get(key, -100) - pos) <= 1 for key, pos in zip(('x0', 'top', 'x1', 'bottom'), target))]
        decisions.setdefault(page, {})[anchor] = (before, {**entry, '_source_match': matches[0]} if len(matches) == 1 else entry)
    return decisions


def _confirmed(row, entry):
    text = entry['text']
    current = dict(row, 文本=text, 字数=sum('\u3400' <= char <= '\u9fff' for char in text),
                   column_review_status='confirmed', column_before_version=source_review.source_version_entry(row),
                   source_review_invalidations={**row.get('source_review_invalidations', {}),
                                                **entry.get('invalidations', {})})
    current.pop('source_layout_issue', None)
    current.pop('source_layout_suspect', None)
    return current


def apply(code, book, rows, summary):
    """Keep ignored rows quarantined. Only an explicit correction supplies usable text."""
    if not summary.get('anchors'):
        return rows, summary
    saved = store.read_json(_path(code), {})
    stamps = _stamps(code, book) if saved else None
    effective = []
    counts, anchors, previews, findings = {}, {}, {}, {}
    for row in rows:
        if row.get('source_layout_issue') != 'mixed_columns' or not row.get('id'):
            effective.append(row)
            continue
        anchor, page = row['id'], row['source_page']
        entry = _state(row, saved, _version(code, row, stamps)) if anchor in saved else {}
        status = entry.get('status', 'pending')
        current = dict(row, column_review_status=status)
        if status == 'confirmed':
            current = _confirmed(row, entry)
        if status == 'pending' and row.get('source_formula_box'):
            findings.setdefault(page, []).append(row)
        if status == 'pending' and page not in anchors:
            anchors[page] = anchor
            text = ' '.join((row.get('文本') or '').split())
            if text:
                previews[page] = text[:64] + ('…' if len(text) > 64 else '')
        counts.setdefault(page, Counter(pending=0, ignored=0, confirmed=0))[status] += 1
        effective.append(current)
    handled = {page for page, count in counts.items() if not count['pending']}
    return effective, {**summary, 'segment_counts': counts, 'pending_previews': previews,
                       **({'_formula_work': findings} if findings else {}),
                       'handled': sorted(handled),
                       'anchors': {**summary.get('anchors', {}), **anchors},
                       'partial': [p for p in summary.get('partial', []) if p not in handled],
                       'unresolved': [p for p in summary.get('unresolved', []) if p not in handled]}


def _confirmation_block(original, pdf, record, formula_box):
    if store.used_flat_pdf_fallback(record):
        return '这本书的原页定位尚未核实，请先检查图书来源。'
    if formula_box:
        original = {**original, 'source_layout_suspect': False, 'source_layout_issue': ''}
    reason = source_review._eligibility(original, pdf)
    if not reason and (original.get('source_layout_suspect')
                       or original.get('source_ocr_status') not in ('', None, 'body')):
        return '本段还有识别或版面问题，请在对应的原文检查中处理。'
    return reason


def review_tasks(code, record, candidates):
    """Only formulas marked at a specific original position need a reader decision."""
    if not candidates or not (pdf := source_review._pdf(code)):
        return []
    persisted, raw_by_id, _ = store._seg_rows(code)
    work = []
    for page, rows in candidates.items():
        for row in rows:
            anchor = row['id']
            index = raw_by_id.get(anchor)
            original = persisted[index] if index is not None else row
            if row.get('source_formula_box') and not _confirmation_block(original, pdf, record, row['source_formula_box']):
                work.append({'page': page, 'anchor': anchor})
    return work


def _context(code, page):
    if not isinstance(code, str) or not store.is_code(code) or not (record := store.get_record(code)):
        raise ValueError('找不到这本书。')
    if not (type(page) is int or isinstance(page, str) and page.isascii() and page.isdecimal()) or not 1 <= int(page) <= 999999:
        raise ValueError('页码无效。')
    page = int(page)
    book = E.book_json(code).get('book') or record.get('book') or ''
    rows, summary = columns._project(code, book, store.chapter_rows(code))
    group = next((k for k in ('partial', 'unresolved', 'resolved') if page in summary.get(k, [])), None)
    if not group:
        raise source_review.SourceChanged('本页当前没有待核对的分栏文字，请刷新检查记录。')
    pdf = source_review._pdf(code)
    saved = store.read_json(_path(code), {})
    stamps = _stamps(code, book)
    segments, verified, footnotes, captions, figures, illustrations = [], [], [], [], [], []
    table_count = 0
    persisted, raw_by_id, _ = store._seg_rows(code)
    from understanding import supported_source
    for row in rows:
        if row.get('source_page') != page or not row.get('id'):
            continue
        if row.get('source_layout_issue') != 'mixed_columns':
            footnotes.extend(row.get('source_page_footnotes') or [])
            captions.extend(row.get('source_page_captions') or [])
            figures.extend(row.get('source_page_figure_encodings') or [])
            illustrations.extend(row.get('source_page_illustrations') or [])
            table_count = max(table_count, row.get('source_page_table_count', 0))
            if (supported_source(row) and row.get('source_ocr_status') in (None, '', 'body')
                    and (row.get('文本') or '').strip()):
                heading = row.get('source_heading')
                verified.append({'anchor': row['id'], 'text': row['文本'], 'chapter': heading or row.get('篇', ''),
                                 **({'section_heading': heading} if heading and row.get('source_method') == 'pdf_native_columns' else {})})
            continue
        anchor = row['id']
        version = _version(code, row, stamps)
        entry = _state(row, saved, version)
        raw_at = raw_by_id.get(anchor)
        original = persisted[raw_at] if raw_at is not None else row
        formula_box = row.get('source_formula_box')
        reason = _confirmation_block(original, pdf, record, formula_box)
        segments.append({'anchor': anchor, 'display_anchor': row.get('锚点'), 'text': entry.get('text', row['文本']), 'original_text': row['文本'],
                         'chapter': row.get('篇') or '', 'status': entry.get('status', 'pending'),
                         'revision': source_review._hash([version, entry.get('change')]), 'version': version,
                         'can_confirm': not reason, 'reason': reason or '请对照原页核对这段的起止和阅读顺序。留意相邻栏和图内标注。'})
        if formula_box:
            marks = row.get('source_formula_marks', [])
            recommendation = '请核对框内公式的上标和单位。'
            if marks:
                recommendation = f'原页上有小号数字“{"、".join(marks)}”。请按原页补全它们在公式中的位置。'
            segments[-1].update(issue_kind='formula', source_box=formula_box, detached_marks=marks, reason=reason or recommendation)
    pdf_path = store.original_pdf(code) if pdf and not store.used_flat_pdf_fallback(record) else None
    column_locations.attach(pdf_path, columns._layout_path(book), stamps, page,
                            [item for item in segments if not item.get('source_box')])
    for item in segments:
        if item.get('source_box'):
            text = item['original_text']
            item['locations'] = [{'start': 0, 'end': len(text), 'text': text,
                                  'box': item['source_box'], 'side': ''}] if pdf_path else []
    if group == 'resolved' and (not footnotes or not captions or not table_count or not figures or not illustrations):
        sheet = next((s for s in store.iter_jsonl(columns._layout_path(book)) if s.get('page') == page), {})
        footnotes = footnotes or [line['t'] for line in sheet.get('lines', ()) if line.get('k') == 'refe' and line.get('t')]
        captions = captions or [line['t'] for line in sheet.get('lines', ()) if line.get('k') == 'caption' and line.get('t')]
        table_count = table_count or len(sheet.get('tables') or ())
        figures = figures or columns.figure_locations(sheet, sheet.get('figure_encodings', ()))
        illustrations = illustrations or columns.figure_locations(sheet, sheet.get('figure_regions', ()), labels=True)
    item = {'code': code, 'page': page, 'group': group, 'segments': segments, 'verified_segments': verified,
            'footnotes': footnotes, 'captions': captions, 'table_count': table_count, 'figures_in_original': figures,
            'illustration_regions': illustrations, 'adjacent_reading_pages': store.column_adjacent_reading_pages(rows, summary, page),
            'review_history': [dict(anchor=anchor, status=saved[anchor]['status'], text=saved[anchor].get('text', ''),
                                    at=saved[anchor].get('at', '')) for anchor in
                               summary.get('recovered_decisions', {}).get(page, ()) if anchor in saved],
            **page_review._links(code, page, bool(pdf and page <= pdf['pages'])),
            'page_review': bool(group != 'resolved' and not segments and page_review._groups(record, page))}
    if item['preview_url'] and any(segment['locations'] for segment in segments):
        item['preview_url'] += '&version=' + source_review._hash(stamps[0])
    return item, book, saved


def get(code, page):
    return _context(code, page)[0]


def save(body):
    if not isinstance(body, dict):
        raise ValueError('缺少段落处理信息。')
    code, page, anchor, action = (body.get(key) for key in ('code', 'page', 'anchor', 'action'))
    if not isinstance(code, str) or not store.is_code(code) or action not in ('ignored', 'pending', 'confirmed'):
        raise ValueError('请选择本段的处理方式。')
    with store._lock('source-review-' + code), store._lock('asset-reviews'):
        item, book, saved = _context(code, page)
        seg = next((s for s in item['segments'] if s['anchor'] == anchor), None)
        if not seg or seg['revision'] != body.get('revision'):
            raise source_review.SourceChanged('这段或处理记录已更新，请重新打开。')
        if (action == 'pending' and seg['status'] not in ('ignored', 'confirmed') or
                action == 'ignored' and seg['status'] != 'pending'):
            raise ValueError('请按当前段落的处理状态选择操作。')
        entry = {'version': seg['version'], 'status': action, 'change': secrets.token_hex(12), 'at': store.now()}
        if seg.get('issue_kind') == 'formula':
            entry['formula_source'] = {'id': anchor, 'source_page': item['page'], '文本': seg['original_text'],
                                       'source_formula_box': seg['source_box'], 'source_formula_marks': seg['detached_marks']}
        if seg['text'] != seg['original_text']:
            entry['text'] = seg['text']
        if action == 'confirmed':
            if seg['status'] != 'pending' or not seg['can_confirm'] or body.get('confirmed') is not True:
                raise ValueError('请先打开待核对的段落，对照原版后再确认。')
            text = body.get('text')
            if not isinstance(text, str) or not text.strip() or len(text) > 100000 or page_review._INVALID_TEXT.search(text):
                raise ValueError('请填写已核对的完整文字，去掉乱码后保存。')
            text = text.strip()
            if ''.join(text.split()) == ''.join(seg['original_text'].split()):
                if seg.get('issue_kind') == 'formula':
                    raise ValueError('请按原页补全公式的上标，或忽略这处提醒。')
                raise ValueError('这段文字仍含旧识别中的跨栏拼接。请按原页修正，或忽略本段。')
            if seg.get('issue_kind') != 'formula' and not _SENTENCE_END.search(text):
                raise ValueError('这段文字还没有完整的句末。请补齐原句，或先忽略提醒。')
            if columns.mixed_columns(book, {'source_page': item['page']}, text):
                raise ValueError('这段文字仍含旧识别中的跨栏拼接。请按原页修正，或忽略本段。')
            entry['text'] = text
            entry['invalidations'] = source_review.derivative_markers(code, anchor, seg['display_anchor'])
        saved[anchor] = entry
        store.write_json(_path(code), saved)
        return get(code, page)
