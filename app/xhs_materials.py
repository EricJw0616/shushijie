"""Bounded book excerpts and uploaded text for the Xiaohongshu editor."""

import io
from itertools import groupby
import os
import tempfile
import zipfile

import assets_service
import ingest
from marketing_context import BIBLIOGRAPHY_LABELS, bibliography
import store
from understanding import supported_source


MAX_UPLOAD = 40 * 1024 * 1024
MAX_MATERIALS = 16000
BOOK_EXCERPT_LIMIT = 6400


def _preview(parts, limit=MAX_MATERIALS):
    """Use the same length unit as the browser's textarea maxlength."""
    result = []
    used = 0
    for part in parts:
        cleaned = ingest._normalize(part).strip()
        if not cleaned:
            continue
        if result:
            used += 2
        data = cleaned.encode('utf-16-le')
        remaining = limit - used
        if len(data) > 2 * remaining:
            if remaining > 0:
                result.append(data[:2 * remaining].decode('utf-16-le', errors='ignore').rstrip())
            return '\n\n'.join(result), True
        result.append(cleaned)
        used += len(data) // 2
    return '\n\n'.join(result), False


def from_book(code):
    if not store.is_code(code):
        raise ValueError('请选择有效的书库图书。')
    record = store.get_record(code)
    if not record or record.get('status') == 'failed':
        return None
    book = store.E.book_json(code)
    title = record.get('book') or book.get('书名') or book.get('book') or code

    sources = store.source_rows(code)
    by_id = {row.get('id'): row for row in sources}
    excerpts = {}

    def parts():
        yield '\n'.join('%s：%s' % (BIBLIOGRAPHY_LABELS[key], value)
                        for key, value in bibliography(record).items())
        approved = 0
        for asset in assets_service.all_assets(code):
            if (asset.get('status') != 'approved' or asset.get('stale') or not asset.get('evidence_valid')
                    or asset.get('needs_structure_review') or asset.get('kind') not in ('marketing', 'quote', 'fact')):
                continue
            evidence = [{'anchor': ev['anchor'], 'quote': ev['quote'], 'chapter': src.get('篇', '')}
                        for ev in asset.get('evidence', []) if ev.get('anchor') and ev.get('quote')
                        and (src := by_id.get(ev['anchor'])) and supported_source(src)]
            if not evidence:
                continue
            summary = str(asset.get('text') or '')[:450].strip()
            if not summary:
                continue
            approved += 1
            part = '已确认素材：' + summary + '\n' + '\n'.join(ev['quote'][:220] for ev in evidence[:2])
            normalized = ingest._normalize(part).strip()
            excerpts[normalized] = {'title': asset.get('title') or '已确认素材', 'evidence': evidence[:2]}
            yield normalized
            if approved >= 5:
                break
        for row in sources:
            if supported_source(row) and isinstance(row.get('文本'), str):
                yield row['文本']

    materials, truncated = _preview(parts(), BOOK_EXCERPT_LIMIT)
    included = [item for text, item in excerpts.items() if text in materials]
    return {'title': title, 'materials': materials, 'approved_materials': included,
            'truncated': truncated, 'cover_url': ''}


def _pdf_preview(data):
    atlas = ingest._atlas()
    from wash import UNRELIABLE_PDF_TEXT

    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, 'source.pdf')
        with open(path, 'wb') as source:
            source.write(data)
        try:
            pages = ingest.read_pdf_layout(path, atlas)
        except ingest.RetryableIngestError as error:
            raise ValueError('PDF 版面未能可靠读取。请重传原件，或上传 Word、TXT。') from error
    unavailable = set()

    def parts():
        for page in pages:
            if page.get('non_body'):
                continue
            if page.get('layout_review') or page.get('picture_dominant'):
                unavailable.add(page['page'])
                continue
            if page.get('column_order') in ('partial', 'unresolved'):
                unavailable.add(page['page'])
            body = (line for line in page['lines'] if line['k'] == 'body')
            for _, lines in groupby(body, key=lambda line: line.get('col', 0)):
                block = '\n'.join(line['t'] for line in lines)
                if UNRELIABLE_PDF_TEXT.search(block):
                    unavailable.add(page['page'])
                    continue
                yield ingest._clean_pdf_lines(block, keep_numeric=bool(page.get('column_order')))

    text, truncated = _preview(parts())
    return text, truncated, len(unavailable)


def from_upload(filename, data):
    filename = os.path.basename(filename.replace('\\', '/'))
    if not data:
        raise ValueError('上传的文件是空的。')
    fmt = ingest.fmt_of(filename)
    unavailable_pages = 0
    if fmt == 'docx':
        source = io.BytesIO(data)
        try:
            with zipfile.ZipFile(source) as archive:
                if sum(item.file_size for item in archive.infolist()) > 128 * 1024 * 1024:
                    raise ValueError('Word 文件解压后过大，请选取相关章节或另存为 TXT。')
        except zipfile.BadZipFile as error:
            raise ValueError('这份 Word 文件打不开，请另存为 .docx 再上传。') from error
        source.seek(0)
        text, truncated = _preview([ingest._docx_text(source)])
    elif fmt == 'pdf':
        text, truncated, unavailable_pages = _pdf_preview(data)
        if not text:
            raise ValueError('PDF 暂无可用内文。扫描或复杂版式可先通过图书入库处理，也可上传 Word、TXT。')
    else:
        try:
            encoding = 'utf-16' if data.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
            decoded = data.decode(encoding)
        except UnicodeDecodeError:
            decoded = ingest._decode_bytes(data)
        if '\0' in decoded:
            raise ValueError('文件包含二进制数据，请另存为普通文本。')
        text, truncated = _preview([ingest._md_to_text(decoded) if fmt == 'md' else decoded])
    if not text:
        raise ValueError('没有读到可用的内文，请检查文件内容。')
    return {'text': text, 'filename': filename, 'truncated': truncated,
            'unavailable_pages': unavailable_pages}
