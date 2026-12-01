#!/usr/bin/env python3
"""Plan or save chapter indexes for existing local books. Source rows stay intact."""
import argparse
import hashlib
import json
import secrets
import sys
from contextlib import nullcontext
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))

import engine_bridge as engine
import legacy_chapters
import store


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _book(code, apply):
    folder = Path(engine.OUT) / code
    source_name = Path(engine.book_json(code).get('源文件') or '').name
    if not source_name:
        raise ValueError('没有可回查的原文。')
    source = Path(engine.RAW) / source_name
    segments = folder / 'segments.jsonl'
    outline_path = folder / 'outline.jsonl'
    input_paths = (segments, source, outline_path)
    fingerprints = tuple(_hash(path) for path in input_paths)
    rows = store.read_jsonl(str(segments))
    raw_outline = store.read_jsonl(str(outline_path))
    plan = legacy_chapters.build_plan(source, rows, raw_outline)
    proposed = legacy_chapters.outline_for_rows(legacy_chapters.apply_to_rows(rows, plan))
    if len(proposed) != len(plan['chapters']) - 1:
        raise ValueError('至少一章没有可定位的历史原文段落。')
    if tuple(_hash(path) for path in input_paths) != fingerprints:
        raise ValueError('原文在修复过程中已变化。请重新生成计划。')
    result = {'code': code, 'state': 'planned', 'old_chapters': len(raw_outline),
              'chapters': proposed, **plan['summary']}
    if not apply:
        return result
    target = folder / legacy_chapters.FILENAME
    current = store.read_json(str(target), {})
    if current == plan:
        return dict(result, state='current')
    if target.is_file():
        history = Path(store.DATA) / 'source_backups' / code / ('chapter-index-' + secrets.token_hex(8))
        history.mkdir(mode=0o700, parents=True)
        store._atomic_write(str(history / target.name), target.read_text(encoding='utf-8'))
        result['backup'] = str(history / target.name)
    store.write_json(str(target), plan)
    return dict(result, state='applied', index=str(target))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--book', action='append', help='Book code. Repeat to select additional books.')
    parser.add_argument('--apply', action='store_true', help='Save the indexes for the selected books only.')
    args = parser.parse_args(argv)
    if args.apply and not args.book:
        parser.error('--apply requires --book selections')
    records = store.load_library().get('books', {})
    codes = sorted(set(args.book or records))
    if any(not store.is_code(code) or code not in records for code in codes):
        parser.error('Unknown book code')
    results = []
    with store._lock('enqueue-book-job') if args.apply else nullcontext():
        if args.apply and any(job['status'] in ('running', 'queued') for job in store.list_jobs(500)):
            parser.error('The library has active jobs. Run this while they are idle.')
        for code in codes:
            try:
                if records[code].get('status') in ('deleted', 'failed'):
                    raise ValueError('图书未入库。')
                with store._lock('source-review-' + code) if args.apply else nullcontext():
                    results.append(_book(code, args.apply))
            except (OSError, ValueError, KeyError) as exc:
                results.append({'code': code, 'state': 'skipped', 'reason': str(exc)})
    print(json.dumps({'read_only': not args.apply, 'books': results}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
