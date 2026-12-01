"""Per-book editorial decisions bound to the value and source that were reviewed."""
import hashlib
import json
import os
import re
import uuid

import store
from column_evidence import mixed_columns


def _digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(data).hexdigest()


def _path(code):
    if not isinstance(code, str) or not store.is_code(code):
        raise ValueError('图书编号无效。')
    return os.path.join(store.DATA, 'source_reviews', code, 'content-decisions.json')


def read(code):
    return store.read_json(_path(code), {}) or {}


def bind(code, key, evidence, saved=None, can_confirm=True):
    evidence_version = _digest([code, key, evidence, can_confirm])
    entry = (read(code) if saved is None else saved).get(key) or {}
    if entry.get('evidence_version') != evidence_version:
        entry = {}
    return {'key': key, 'evidence_version': evidence_version,
            'revision': _digest([evidence_version, entry.get('change')]),
            'state': entry.get('state', 'open'), 'reason': entry.get('reason', ''),
            'can_confirm': can_confirm}


def card_problem(code, card, segment):
    segment = segment or {}
    quote = ''.join((card.get('原文') or '').split())
    if not quote or quote not in ''.join((segment.get('文本') or '').split()):
        return '摘录与所列原文无法完整对应。请先打开原页，核实这段文字。'
    if (segment.get('source_layout_suspect') or segment.get('source_structure_suspect')
            or segment.get('source_issue') or segment.get('source_ocr_status') not in (None, '', 'body')
            or re.search(r'\(cid:\d+\)|\ufffd', quote, re.I)):
        return '这段原文的文字或阅读顺序仍需核对。请先处理原文，再确认材料。'
    return mixed_columns(segment.get('书') or card.get('书'), segment, quote)


def card_decision(code, card, segment, saved=None):
    segment = segment or {}
    quote = card.get('原文') or ''
    text = segment.get('文本') or ''
    problem = card_problem(code, card, segment)
    evidence = [card.get('id'), card.get('类型'), card.get('字段'), quote, card.get('锚点'),
                text, segment.get('source_page')]
    return bind(code, 'card:' + str(card['id']), evidence, saved, not problem)


def auto_verified_card(code, card, segment):
    return (store.E.CD.auto_checked_card(card, segment) and not card_problem(code, card, segment))


def asset_reminder(asset, saved=None):
    return bind(asset['code'], 'asset:' + asset['id'], asset['revision'], saved, can_confirm=False)


def save(body):
    from assets_service import Conflict, get_asset

    if not isinstance(body, dict):
        raise ValueError('请选择要处理的记录。')
    code, key, action = (body.get(k) for k in ('code', 'key', 'action'))
    path = _path(code)
    if not isinstance(key, str) or not key or len(key) > 400 or action not in ('confirmed', 'ignored', 'open'):
        raise ValueError('请选择有效的处理方式。')
    reason = body.get('reason', '')
    if not isinstance(reason, str) or len(reason) > 2000:
        raise ValueError('意见请控制在 2000 字以内。')
    with store._lock('content-decisions-' + code):
        saved = read(code)
        if key.startswith('asset:'):
            asset = get_asset(key[6:]) if key.startswith('asset:' + code + ':') else None
            current = asset_reminder(asset, saved) if asset and asset['status'] == 'review' else None
        else:
            from content_inventory import find_decision
            current = find_decision(code, key)
        if not current or current['key'] != key or current['revision'] != body.get('revision'):
            raise Conflict('内容或处理记录已更新，重新打开后可查看。')
        if action == 'confirmed' and not current['can_confirm']:
            raise ValueError('这项内容仍需核对来源，可先忽略提醒。')
        change = uuid.uuid4().hex
        saved[key] = {'evidence_version': current['evidence_version'], 'change': change,
                      'state': action, 'reason': reason.strip(), 'at': store.now()}
        store.write_json(path, saved)
        return {**current, 'revision': _digest([current['evidence_version'], change]),
                'state': action, 'reason': reason.strip()}
