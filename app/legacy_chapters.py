"""Recover chapter navigation without rewriting the paragraphs people cite."""
import bisect
import collections
import hashlib
import json
import unicodedata
from pathlib import Path


FILENAME = 'chapter_index.json'
VERSION = 1


def _normalized(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())


def source_fingerprint(rows):
    # Page backfills and proofread confirmations do not change a chapter map.
    words = [(row.get('id'), row.get('文本')) for row in rows]
    return hashlib.sha256(json.dumps(words, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _locations(value, source):
    length = len(value)
    width = min(22, length)
    if width < 12:
        return []
    result = []
    for index in range(length - width + 1):
        span = value[index:index + width]
        start = source.find(span)
        if start >= 0 and source.find(span, start + 1) < 0:
            result.append((index, start))
    if not result or result[0][0] > 15 or result[-1][0] + width < length - 15:
        return []
    for (left_text, left_source), (right_text, right_source) in zip(result, result[1:]):
        if right_source <= left_source or abs((right_text - left_text) - (right_source - left_source)) > 20:
            return []
    return result[0][1], result[-1][1] + width - 1


def build_plan(source_path, rows, outline):
    # Imported here to keep ordinary application reads independent of the parser.
    import pipeline
    import structure
    import tocclean
    import wash

    keys = {row.get('id') for row in rows}
    if not rows or None in keys or len(keys) != len(rows):
        raise ValueError('原文段落为空或存在无法唯一解析的锚点。')
    source_path = Path(source_path)
    text, _ = wash.load_ex(str(source_path))
    cleaned, _ = tocclean.clean(text)
    layout = str(source_path.with_suffix('.layout.jsonl'))
    candidate = structure.probe(cleaned, layout_path=layout)
    if candidate.get('mode') != 'pdf_outline':
        people = pipeline.content_sources(str(source_path), cleaned)[2]
        if people:
            candidate = pipeline._people_plan(cleaned, people) or candidate
    proposed = structure.outline(cleaned, candidate)
    old_audit = tocclean.audit(rows, outline, text)
    if not proposed or len(proposed) < 3:
        raise ValueError('没有足够可核对的章节边界。')
    strong_numbering = (not outline and candidate.get('pattern') == 'numbered_chapters')
    if not strong_numbering and not old_audit['结构待复核']:
        raise ValueError('现有章节没有有证据的异常。请先确认原版。')

    starts = [0]
    pieces = []
    for _, line, _ in structure.source_lines(cleaned):
        normalized = _normalized(line)
        pieces.append(normalized)
        starts.append(starts[-1] + len(normalized))
    normalized_source = ''.join(pieces)
    boundaries = [starts[index] for _, index, _ in proposed]
    if sorted(set(boundaries)) != boundaries:
        raise ValueError('待修复章节边界重复或次序不清。')
    chapter_names = ['前置'] + [title for title, _, _ in proposed]
    if len(set(chapter_names)) != len(chapter_names):
        raise ValueError('章节同名，当前无法独立定位。')
    assignments = {}
    for row in rows:
        span = _locations(_normalized(row['文本']), normalized_source)
        if not span:
            continue
        start, end = (bisect.bisect_right(boundaries, position) for position in span)
        assignments[row['id']] = list(range(start, end + 1))
    if len(assignments) / len(rows) < .9:
        raise ValueError('可明确对应章节的历史段落不到九成，请先对照原件。')
    return {'version': VERSION, 'source_fingerprint': source_fingerprint(rows),
            'chapters': chapter_names, 'assignments': assignments,
            'summary': {'mapped': len(assignments), 'crossing': sum(len(v) > 1 for v in assignments.values()),
                        'unmapped': len(rows) - len(assignments)}}


def apply_to_rows(rows, overlay):
    if not isinstance(overlay, dict) or overlay.get('version') != VERSION or not rows:
        return rows
    titles = overlay.get('chapters')
    assignments = overlay.get('assignments')
    if (not isinstance(titles, list) or not titles
            or any(not isinstance(title, str) or not title for title in titles) or len(set(titles)) != len(titles)
            or not isinstance(assignments, dict) or overlay.get('source_fingerprint') != source_fingerprint(rows)):
        return rows
    if any(not isinstance(orders, list) or not orders or
           any(type(order) is not int or not 0 <= order < len(titles) for order in orders)
           or sorted(set(orders)) != orders for orders in assignments.values()):
        return rows
    numbers = collections.Counter()
    output = []
    for row in rows:
        orders = assignments.get(row['id'])
        if not orders:
            output.append(dict(row, chapter_status='unresolved'))
            continue
        primary = orders[0]
        numbers[primary] += 1
        output.append(dict(row, 篇=titles[primary], 篇序=primary, 段=numbers[primary],
                           source_chapters=[{'order': order, 'title': titles[order]} for order in orders],
                           chapter_status='crossing' if len(orders) > 1 else 'indexed'))
    return output


def outline_for_rows(rows):
    chapters = {}
    for row in rows:
        memberships = row.get('source_chapters') or []
        for chapter in memberships:
            order, name = chapter['order'], chapter['title']
            if not order:
                continue
            item = chapters.setdefault(order, {'篇序': order, '篇': name, '段数': 0, '字数': 0,
                                               '首锚点': row['id'], '末锚点': row['id'], '跨章段数': 0})
            item['段数'] += 1
            item['末锚点'] = row['id']
            if len(memberships) == 1:
                item['字数'] += row.get('字数') or 0
            else:
                item['跨章段数'] += 1
    return [chapters[order] for order in sorted(chapters)]


def belongs(row, chapter):
    if row.get('chapter_status') == 'unresolved':
        return False
    return any(item['title'] == chapter for item in row.get('source_chapters', [])) or row.get('篇') == chapter


def citation_chapter(row):
    if row.get('chapter_status') == 'unresolved':
        return '章节待确认'
    memberships = row.get('source_chapters') or []
    return ' / '.join(chapter['title'] for chapter in memberships) if memberships else row.get('篇') or ''
