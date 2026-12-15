# -*- coding: utf-8 -*-
"""
题库入库：把解析出的题目写入数据库。
- 新建一个题库（deck），逐题写入 questions 与 options。
- 同一题库内题干重复的题目自动跳过（去重）。
"""
import docx

from . import database
from .parser import parse_paragraphs


def import_docx(file_path: str, deck_name: str | None = None) -> dict:
    """
    解析 Word 文档并入库。
    :param file_path: docx 文件路径
    :param deck_name: 题库名称，为空则用文件名
    :return: 导入结果统计与警告
    """
    # 1. 解析文档
    doc = docx.Document(file_path)
    paragraphs = [p.text for p in doc.paragraphs]
    items, warnings = parse_paragraphs(paragraphs)

    # 2. 连接数据库并建题库
    conn = database.get_conn()
    source = file_path.split("/")[-1].split("\\")[-1]
    name = deck_name or source.rsplit(".", 1)[0]

    cur = conn.execute("INSERT INTO decks(name, source) VALUES(?, ?)", (name, source))
    deck_id = cur.lastrowid

    imported = 0
    skipped = 0
    order_no = 0

    for it in items:
        # 去重：同题库下题干完全一致则跳过；空题干（拆出的待补全题）不参与去重
        if it["content"]:
            dup = conn.execute(
                "SELECT 1 FROM questions WHERE deck_id = ? AND content = ?",
                (deck_id, it["content"]),
            ).fetchone()
            if dup:
                skipped += 1
                continue

        order_no += 1
        cur_q = conn.execute(
            """
            INSERT INTO questions (deck_id, type, content, answer, analysis, order_no)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (deck_id, it["type"], it["content"], it["answer"], it["analysis"], order_no),
        )
        question_id = cur_q.lastrowid

        # 写入选项（判断、简答无选项）
        for opt in it["options"]:
            conn.execute(
                "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
                (question_id, opt["label"], opt["text"]),
            )
        imported += 1

    conn.commit()
    conn.close()

    return {
        "deck_id": deck_id,
        "name": name,
        "parsed": len(items),
        "imported": imported,
        "skipped_duplicate": skipped,
        "warnings": warnings,
    }
