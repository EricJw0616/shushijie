"""Read a lined table from a single original PDF page in reading orientation."""
from collections import Counter
from contextlib import closing
from io import BytesIO
from math import atan2, degrees
import re
from statistics import median
import unicodedata

from pdf_source_preview import _RENDER_LOCK, rotation_value


_UNREADABLE = re.compile(r'\(cid:\d+\)|\ufffd|[\x00-\x08\x0b\x0c\x0e-\x1f]')
_HAN = re.compile(r'[\u3400-\u9fff\uf900-\ufaff]')
_UNIT = re.compile(r'(?:min|s|ms|h|km|cm|mm|m|kg|g|Hz|[秒分米])', re.IGNORECASE)


def validate(table):
    """Keep text and merge geometry together, including actually empty cells."""
    if not isinstance(table, dict):
        raise ValueError('请填写至少两行两列的表格。')
    title, rows, merges = table.get('title', ''), table.get('rows'), table.get('merges', [])
    if not isinstance(title, str) or len(title) > 150 or _UNREADABLE.search(title):
        raise ValueError('表题须在 150 字以内，文字应能正常阅读。')
    notes = table.get('notes', '')
    if not isinstance(notes, str) or len(notes) > 2000 or _UNREADABLE.search(notes):
        raise ValueError('表下注释须在 2000 字以内，文字应能正常阅读。')
    if not isinstance(rows, list) or not 2 <= len(rows) <= 60 or not isinstance(rows[0], list):
        raise ValueError('表格支持 2 到 60 行。')
    width = len(rows[0])
    if not 2 <= width <= 20 or any(not isinstance(row, list) or len(row) != width for row in rows):
        raise ValueError('表格支持 2 到 20 列，每行列数须一致。')
    if any(not isinstance(cell, str) or len(cell) > 2000 or _UNREADABLE.search(cell)
           for row in rows for cell in row):
        raise ValueError('请核对单元格文字，每格最多 2000 字。')
    clean = [[cell.strip() for cell in row] for row in rows]
    size = sum(len(cell) for row in clean for cell in row)
    if not 1 <= size <= 60000:
        raise ValueError('请填写表格内容，整张表最多 60000 字。')
    if not isinstance(merges, list) or len(merges) > len(rows) * width:
        raise ValueError('请检查合并单元格。')
    occupied, normalized = set(), []
    for merge in merges:
        keys = ('row', 'col', 'row_span', 'col_span')
        if not isinstance(merge, dict) or any(type(merge.get(key)) is not int for key in keys):
            raise ValueError('合并单元格的位置无效。')
        y, x, height, span = (merge[key] for key in keys)
        if not (y >= 0 and x >= 0 and height >= 1 and span >= 1 and height * span > 1
                and y + height <= len(rows) and x + span <= width):
            raise ValueError('合并单元格超出了表格范围。')
        cells = {(r, c) for r in range(y, y + height) for c in range(x, x + span)}
        if occupied & cells or any(clean[r][c] for r, c in cells - {(y, x)}):
            raise ValueError('合并单元格重叠，或覆盖了已有文字的单元格。')
        occupied.update(cells)
        normalized.append(dict(zip(keys, (y, x, height, span))))
    result = {'title': title.strip(), 'rows': clean, 'merges': normalized}
    widths = table.get('column_widths')
    if widths is not None:
        if not isinstance(widths, list) or len(widths) != width or any(
                type(value) not in (int, float) or not 0 < value <= 100 for value in widths):
            raise ValueError('表格列宽和列数不匹配。')
        result['column_widths'] = widths
    if notes.strip():
        result['notes'] = notes.strip()
    return result


def _characters(page, bounds):
    left, top, right, bottom = bounds
    return [char for char in page.chars if left <= (char['x0'] + char['x1']) / 2 < right
            and top <= (char['top'] + char['bottom']) / 2 < bottom]


def _angle(chars):
    directions = Counter(90 * (round(degrees(atan2(char['matrix'][1], char['matrix'][0])) / 90) % 4)
                         for char in chars if (char.get('text') or '').strip() and char.get('matrix'))
    if directions:
        angle, count = directions.most_common(1)[0]
        if count >= 20 and count >= sum(directions.values()) * .86:
            return angle
    return 0


def suggested_rotation(path, number, bounds):
    import pdfplumber
    try:
        with pdfplumber.open(path, pages=[number]) as document:
            return _angle(_characters(document.pages[0], bounds))
    except (OSError, IndexError, ValueError):
        return 0


def _rotated_page(path, number, rotation):
    import pypdfium2 as pdfium
    data = BytesIO()
    try:
        with _RENDER_LOCK, pdfium.PdfDocument(path) as original, pdfium.PdfDocument.new() as single:
            if not 1 <= number <= len(original):
                raise ValueError('原 PDF 中找不到此页。')
            single.import_pages(original, pages=[number - 1])
            with closing(single[0]) as page:
                page.set_rotation((page.get_rotation() + rotation) % 360)
            single.save(data)
    except (OSError, RuntimeError) as error:
        raise RuntimeError('原 PDF 暂时无法读取，请打开原件检查。') from error
    data.seek(0)
    return data


def _merges(table, xs):
    ys = sorted({cell[1] for cell in table.cells}) + [table.bbox[3]]
    positions = []
    for y, row in enumerate(table.rows):
        for x, bounds in enumerate(row.cells):
            if bounds is None:
                continue
            height = min(range(len(ys)), key=lambda i: abs(ys[i] - bounds[3])) - y
            span = min(range(len(xs)), key=lambda i: abs(xs[i] - bounds[2])) - x
            if height > 1 or span > 1:
                positions.append({'row': y, 'col': x, 'row_span': height, 'col_span': span})
    return positions


def _glyphs(text):
    return Counter(char for char in unicodedata.normalize('NFKC', text) if not char.isspace())


def _paragraph_marks(path, number):
    """Map marked content to paragraphs in the original PDF's structure tree."""
    import pdfplumber
    from pdfminer.pdfparser import PDFSyntaxError

    marks = {}

    def visit(nodes, paragraph=None):
        for node in nodes:
            current = id(node) if node['type'] == 'P' else paragraph
            if current is not None:
                marks.update((mark, current) for mark in node.get('mcids', []))
            visit(node.get('children', []), current)

    try:
        with pdfplumber.open(path, pages=[number]) as document:
            visit(getattr(document.pages[0], 'structure_tree', []))
    except (OSError, PDFSyntaxError, IndexError, ValueError, KeyError, TypeError, RecursionError):
        return {}
    return marks


def _reading_text(chars, marks, fallback, right):
    if not marks or not _HAN.search(fallback):
        return fallback
    paragraphs = {}
    for char in chars:
        paragraph = marks.get(char.get('mcid'))
        if paragraph is None:
            if char['text'].strip():
                return fallback
            continue
        paragraphs.setdefault(paragraph, []).append(char)
    blocks = []
    previous_line = []
    for paragraph in paragraphs.values():
        glyphs = [char for char in paragraph if char['text'].strip()]
        if not glyphs:
            continue
        text = ''.join(char['text'] for char in paragraph).strip()
        previous = blocks[-1] if blocks else ''
        unit = previous and previous[-1].isdigit() and _UNIT.fullmatch(text)
        bracket = previous.count('（') > previous.count('）')
        start = glyphs[0]
        wrapped = (previous_line and _HAN.match(text) and not text.startswith('或') and _HAN.search(previous[-1])
                   and abs(start['x0'] - previous_line[0]['x0']) <= 2
                   and right - previous_line[-1]['x1'] <= start['x1'] - start['x0'])
        if unit or bracket or wrapped or previous.endswith(('的', '或')) or (
                previous.endswith(('～', '–', '−')) and text[0].isdigit()):
            blocks[-1] += text
        else:
            blocks.append(text)
        previous_line = glyphs
    reading = '\n'.join(blocks)
    # The tags are advisory. Keep the spatial reading if the text order differs.
    return reading if re.sub(r'\s+', '', reading) == re.sub(r'\s+', '', fallback) else fallback


def read(path, number, rotation):
    import pdfplumber

    with _rotated_page(path, number, rotation_value(rotation)) as data, pdfplumber.open(data) as document:
        page = document.pages[0]
        tables = [table for table in page.find_tables() if len(table.cells) >= 4]
        if len(tables) != 1:
            raise ValueError('未能定位到一张清晰的表格，可对照原页手工录入。')
        table = tables[0]
        chars = _characters(page, table.bbox)
        if _angle(chars):
            raise ValueError('表中文字的方向还未转正，旋转后再试。')
        sizes = [char['size'] for char in chars if (char.get('text') or '').strip() and char.get('size')]
        font = median(sizes) if sizes else 0
        options = {'y_tolerance': min(5, font * .58)} if font and any(size < font * .72 for size in sizes) else {}
        rows = [[cell or '' for cell in row] for row in table.extract(**options)]
        if not sizes:
            raise ValueError('已定位到表格，但未读出单元格文字。请对照原页补录。')
        if _glyphs(''.join(char['text'] for char in chars)) != _glyphs(''.join(cell for row in rows for cell in row)):
            raise ValueError('有文字未能对应到单元格，可对照原页手工录入。')
        # PDFium preserves marked content on the rotated page, but omits the
        # document's structure tree when it copies out the single page.
        marks = _paragraph_marks(path, number) if any(char.get('mcid') is not None for char in chars) else {}
        if marks:
            for y, row in enumerate(table.rows):
                for x, bounds in enumerate(row.cells):
                    if bounds and '\n' in rows[y][x]:
                        rows[y][x] = _reading_text(_characters(page, bounds), marks, rows[y][x], bounds[2])
        left, top, right, bottom = table.bbox
        above = page.crop((left, max(page.bbox[1], top - 36), right, top)).extract_text() if top > page.bbox[1] else ''
        title = next((line.strip()[:150] for line in reversed((above or '').splitlines())
                      if re.match(r'\s*表\s*[\d一二三四五六七八九十]', line)), '')
        notes = ''
        if bottom < page.bbox[3]:
            bounds = (left, bottom, right, min(bottom + 100, page.bbox[3]))
            below = page.crop(bounds).extract_text(**options) or ''
            if re.match(r'\s*(?:注|说明)[：:]', below) and len(below) <= 2000 and not _UNREADABLE.search(below):
                notes = _reading_text(_characters(page, bounds), marks, below, right)
        xs = sorted({cell[0] for cell in table.cells}) + [right]
        widths = [100 * (end - start) / (right - left) for start, end in zip(xs, xs[1:])]
        return validate({'title': title, 'notes': notes, 'rows': rows, 'merges': _merges(table, xs),
                         'column_widths': widths})
