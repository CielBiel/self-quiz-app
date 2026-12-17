# -*- coding: utf-8 -*-
"""
云端 Word 解析（Python Workers 版）。
- Workers 环境装不了带 C 扩展的 python-docx/lxml，这里改用标准库 zipfile + xml.etree
  直接从 .docx（本质是 zip 包）里读取正文段落文本，再交给纯字符串解析器。
"""
import io
import zipfile
import xml.etree.ElementTree as ET

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def paragraphs_from_docx(data: bytes) -> list[str]:
    """从 docx 二进制内容提取段落文本列表。"""
    paragraphs: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml_bytes = z.read("word/document.xml")

    root = ET.fromstring(xml_bytes)
    body = root.find(f"{W_NS}body")
    if body is None:
        return paragraphs

    for p in body.iter(f"{W_NS}p"):
        texts = [t.text or "" for t in p.iter(f"{W_NS}t")]
        line = "".join(texts).strip()
        paragraphs.append(line)
    return paragraphs
