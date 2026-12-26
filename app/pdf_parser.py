# -*- coding: utf-8 -*-
"""
PDF 题库解析器，兼容两种来源：
- 文字版 PDF：直接抽取每页文本，交给通用规则解析；
- 扫描件 / 图片版 PDF：页面抽不到足够文字时，渲染成图片走本地 OCR。

统一输出与 parser.parse_paragraphs 相同的 (题目列表, 警告列表)。
"""
import logging

from . import parser, ocr_service

logger = logging.getLogger("pdf_parser")

# 单页抽取到的有效文字少于该字符数，视为扫描页，转 OCR
_TEXT_MIN_CHARS = 20


def parse_pdf(path: str):
    """解析 PDF 文件，返回 (题目列表, 警告列表)。"""
    import fitz  # pymupdf，提供文本抽取与页面渲染

    lines: list[str] = []
    warnings: list[str] = []
    doc = fitz.open(path)
    try:
        for page_index, page in enumerate(doc):
            text = (page.get_text("text") or "").strip()
            if len(text) >= _TEXT_MIN_CHARS:
                lines.extend(ln.strip() for ln in text.splitlines() if ln.strip())
                continue
            # 扫描页：放大 2 倍渲染成图再 OCR
            try:
                pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))
                from PIL import Image
                image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                lines.extend(ocr_service.recognize_pil(image))
            except Exception as exc:  # 单页 OCR 失败不阻断整份导入
                logger.warning("PDF 第 %s 页 OCR 失败：%s", page_index + 1, exc)
                warnings.append(f"第 {page_index + 1} 页识别失败，已跳过")
    finally:
        doc.close()

    return parser.parse_paragraphs(lines)
