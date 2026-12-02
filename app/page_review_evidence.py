"""Check warned PDF pages against their physical text before asking for a reader's input."""
from bisect import bisect_left, bisect_right
from difflib import SequenceMatcher
from functools import lru_cache
import re

from pdf_single_column import UNREADABLE, verify_prose_pages
from source_review import _hash
import store


@lru_cache(maxsize=96)
def _prose_proofs(pdf_revision, pages):
    return verify_prose_pages(pdf_revision[0], pages)


def _compact(text):
    return ''.join(text.split())


def _mask(text):
    return UNREADABLE.sub('〔待核字〕', text)


def _bounds(proof, line):
    return [round(line[k] / proof[dimension], 5)
            for k, dimension in zip(('x0', 'top', 'x1', 'bottom'), ('w', 'h', 'w', 'h'))]


def _recovered_rows(code, book, page, proof, before, after):
    from wash import segment, split_sents

    trust_runs = []
    joined = ''
    for line in proof['lines']:
        text = re.sub(r'(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])', '', line['t'].strip())
        if joined and re.search(r'[A-Za-z0-9]$', joined) and re.match(r'[A-Za-z0-9]', text):
            joined += ' '
        joined += text
    for sentence in split_sents(joined):
        suspect = UNREADABLE.search(sentence) is not None
        if not trust_runs or suspect != trust_runs[-1][0]:
            trust_runs.append((suspect, []))
        trust_runs[-1][1].append(sentence)
    shared_chapter = before.get('篇') and before.get('篇') == after.get('篇') and before.get('篇序') == after.get('篇序')
    chapter = ({key: before[key] for key in ('篇', '篇序', 'source_heading') if key in before}
               if shared_chapter else {'篇': '正文'})
    result = []
    for suspect, sentences in trust_runs:
        for text in segment(sentences):
            position = len(result) + 1
            row = {'id': f'pdf-page-{page}-{_hash(text)[:16]}-{position}', '书': book.get('book') or code,
                   '文本': _mask(text), '字数': len(re.findall(r'[\u3400-\u9fff]', text)), '段': position,
                   'source_page': page, 'source_method': 'pdf_native_page', 'source_kind': 'body',
                   'source_native_flow': True, **chapter}
            if suspect:
                row.update(source_layout_suspect=True, source_layout_issue='formula_or_encoding')
            result.append(row)
    if result and (notes := [note for note in proof['footnotes'] if not UNREADABLE.search(note)]):
        result[0]['source_page_footnotes'] = notes
    return result


def _doubt_spans(proof):
    return [{'kind': 'unreadable', 'original_text': _mask(line['t']), 'current_text': '',
             'bounds': _bounds(proof, line)} for line in proof['lines'] if UNREADABLE.search(line['t'])]


def _repair_proven_gap(group, original, current, changes):
    if len(changes) != 1:
        return []
    kind, start, end, first, last = changes[0]
    # Keep boundaries and stable citations intact. Only a uniquely anchored
    # omission within one supported row can be recovered into existing prose.
    if (kind != 'insert' or start < 8 or len(current) - end < 8 or last - first > 160
            or current.count(current[start - 8:end + 8]) != 1):
        return []
    offset = 0
    for i, row in enumerate(group):
        text = row['文本']
        positions = [position for position, char in enumerate(text) if not char.isspace()]
        local = start - offset
        if 0 < local < len(positions):
            position = positions[local - 1] + 1
            if position != positions[local] or re.search(r'[A-Za-z]', original[first:last]):
                return []
            repaired = text[:position] + original[first:last] + text[position:]
            return [*group[:i], dict(row, 文本=repaired, 字数=len(re.findall(r'[\u3400-\u9fff]', repaired))), *group[i + 1:]]
        offset += len(positions)
    return []


def _prose_assessment(code, book, page, proof, group, position, rows):
    from understanding import supported_source

    before = rows[position - 1] if position else {}
    after = rows[position] if position < len(rows) else {}
    doubts = _doubt_spans(proof)
    original = _compact(''.join(line['t'] for line in proof['lines']))
    current = _compact(''.join(row['文本'] for row in group))
    changes = [opcode for opcode in SequenceMatcher(None, current, original, autojunk=False).get_opcodes()
               if opcode[0] != 'equal'] if group and original != current and len(current) <= 12000 else []
    output = []
    # Keep verified chapter and paragraph identities when they already exist.
    if not group:
        if not before or not after or not (supported_source(before) and supported_source(after)):
            return {'review_reason': '已从 PDF 原页读出文字，现有记录中缺少可确认的正文位置。',
                    'review_kind': 'layout', 'suspected_spans': doubts}, []
        output = _recovered_rows(code, book, page, proof, before, after)
    elif original == current and not doubts:
        if all(supported_source(r) for r in group):
            return {'status': 'resolved', 'review_reason': '系统已对照 PDF 原页，正文完整。', 'review_kind': 'text'}, []
        if all(r.get('source_layout_issue') in ('ocr_review', 'ocr_no_text', 'ocr_failed', 'ocr_unavailable', 'picture_dominant')
               and not any(r.get(k) for k in ('source_review', 'source_issue', 'source_structure_suspect'))
               for r in group):
            for row in group:
                verified = {k: v for k, v in row.items() if k not in ('source_layout_suspect', 'source_layout_issue', 'source_ocr_status')}
                output.append(dict(verified, source_method='pdf_native_page'))
            if not all(supported_source(r) for r in output):
                output = []
    elif not doubts and all(supported_source(row) and not row.get('source_review')
                            and not row.get('source_review_invalidations') for row in group):
        output = _repair_proven_gap(group, original, current, changes)
    if output and not doubts:
        return {'status': 'resolved', 'review_reason': '系统已对照原版，恢复的正文可阅读、搜索和引用。',
                'review_kind': 'text'}, output
    if output:
        suspect = [row for row in output if row.get('source_layout_suspect')]
        result = {'review_reason': '可读正文已恢复。还有文字的编码无法确认，请对照原页标记的位置核对。',
                  'review_kind': 'text', 'suspected_spans': doubts}
        if len(suspect) == 1:
            row = suspect[0]
            target = '〔待核字〕' if row['文本'].count('〔待核字〕') == 1 else row['文本']
            result.update(source_patch={'anchor': row['id'], 'before': target}, text=target,
                          can_confirm_body=True, suggested_role='body')
        return result, output
    differences = [{'kind': 'missing' if start == end else 'changed',
                    'current_text': _mask(current[max(0, start - 16):end + 16])[:160],
                    'original_text': _mask(original[max(0, first - 16):last + 16])[:160]}
                   for _, start, end, first, last in changes[:6]]
    return {'review_reason': 'PDF 原页与已入库的文字有差异，系统尚不能确认怎样补入现有段落。请先对照标出的文字。',
            'review_kind': 'text', 'suspected_spans': doubts or differences}, []


def project(code, record, book, rows, pdf_revision, pages):
    """Apply evidence-backed repairs to the common source used by reading and extraction."""
    if not pages or len(pdf_revision) == 1 or store.used_flat_pdf_fallback(record):
        return rows, {}
    numbered = [row.get('source_page') for row in rows]
    if (any(type(page) is not int or page < 1 for page in numbered)
            or any(a > b for a, b in zip(numbered, numbered[1:]))):
        return rows, {}
    proofs = _prose_proofs(tuple(pdf_revision), tuple(pages))
    repairs, outcomes = {}, {}
    for page, proof in proofs.items():
        first, end = bisect_left(numbered, page), bisect_right(numbered, page)
        group = rows[first:end]
        if any(not isinstance(row.get('文本'), str) for row in group):
            continue
        outcome, repaired = _prose_assessment(code, book, page, proof, group, first, rows)
        outcomes[page] = outcome
        if repaired:
            repairs[page] = first, end, repaired
    if not repairs:
        return rows, outcomes
    current, start = [], 0
    for first, end, repaired in (repairs[page] for page in sorted(repairs)):
        current.extend(rows[start:first])
        current.extend(repaired)
        start = end
    current.extend(rows[start:])
    return current, outcomes
