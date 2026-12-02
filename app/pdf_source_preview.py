"""Read-only, bounded previews of physical pages in a book's original PDF."""
from contextlib import closing, contextmanager
import io
import math
import os
import re

import store
import source_review
from column_evidence import _pdf_stamp
from pdf_column_verify import PDFIUM_LOCK as _RENDER_LOCK


MAX_EDGE = 2200
def rotation_value(rotation):
    if type(rotation) not in (int, str) or str(rotation) not in ('0', '90', '180', '270'):
        raise ValueError('请选择 0、90、180 或 270 度旋转。')
    return int(rotation)


@contextmanager
def _original_for_preview(code, version):
    path = store.original_pdf(code)
    if not version:
        if not path or not os.path.isfile(path):
            raise FileNotFoundError('这本书没有可查看的 PDF 原件，或原件已移走。')
        yield path, path
        return

    changed = '原版 PDF 已更换，请重新打开本段核对。'
    if not path:
        raise source_review.SourceChanged(changed)
    try:
        stream = open(path, 'rb')
    except FileNotFoundError as error:
        raise source_review.SourceChanged(changed) from error
    with stream:
        # Pin the file rendered by PDFium; the path could be replaced while
        # this request is waiting for another render to release the lock.
        if source_review._hash(_pdf_stamp(stream.fileno())) != version:
            raise source_review.SourceChanged(changed)
        try:
            yield path, stream
        finally:
            current = store.original_pdf(code)
            try:
                valid = current and source_review._hash(_pdf_stamp(current)) == version
            except FileNotFoundError:
                valid = False
            if not valid or source_review._hash(_pdf_stamp(stream.fileno())) != version:
                raise source_review.SourceChanged(changed)


def render(code, page, rotation=0, version=''):
    """Return a PNG for one 1-based physical PDF page, without writing files.

    ValueError: invalid book code/page number or page outside the original PDF.
    FileNotFoundError: no accessible original PDF.
    RuntimeError: preview dependency unavailable or PDF cannot be rendered.
    """
    if not store.is_code(code):
        raise ValueError('图书编号无效。')
    rotation = rotation_value(rotation)
    if isinstance(page, bool) or not isinstance(page, (str, int)):
        raise ValueError('PDF 页码必须是从 1 开始的整数。')
    page_text = str(page)
    if not re.fullmatch(r'[1-9][0-9]{0,8}', page_text):
        raise ValueError('PDF 页码必须是从 1 开始的整数。')
    number = int(page_text)
    try:
        import pypdfium2 as pdfium
    except ImportError as error:
        raise RuntimeError('原版页面预览暂不可用，请打开原版 PDF 核对。') from error

    with _original_for_preview(code, version) as (path, source), _RENDER_LOCK:
        try:
            document = pdfium.PdfDocument(source)
        except Exception as error:
            if not os.path.isfile(path):
                raise FileNotFoundError('这本书的 PDF 原件已移走。') from error
            raise RuntimeError('原版 PDF 无法读取，请打开原件检查文件是否完整或受密码保护。') from error
        with closing(document):
            if number > len(document):
                raise ValueError('PDF 共 %s 页，无法查看第 %s 页。' % (len(document), number))
            try:
                with closing(document[number - 1]) as source_page:
                    width, height = source_page.get_size()
                    if not all(math.isfinite(size) and size > 0 for size in (width, height)):
                        raise RuntimeError('原版 PDF 页面尺寸无效，请打开原件检查。')
                    scale = min(200 / 72, MAX_EDGE / max(width, height))
                    with closing(source_page.render(scale=scale, rotation=rotation)) as bitmap:
                        with bitmap.to_pil() as image:
                            # Rounding in the PDF renderer can add one pixel.
                            if max(image.size) > MAX_EDGE:
                                image.thumbnail((MAX_EDGE, MAX_EDGE))
                            with io.BytesIO() as output:
                                image.save(output, format='PNG')
                                return output.getvalue()
            except Exception as error:
                raise RuntimeError('原版第 %s 页预览失败，请打开原版 PDF 核对。' % number) from error
