# -*- coding: utf-8 -*-
"""
题库入库：把解析出的题目写入数据库。
- 支持 Word(.docx) 与 Excel(.xlsx) 两种来源。
- 同名文档重复上传时，只补入库库里没有的新题；旧题目、错题标记、收藏记录全部保留。
- 同一题库内题干重复的题目自动跳过（去重）。
"""
from pathlib import Path

from . import database, parser, excel_parser


def _parse_source(file_path: str):
    """按文件后缀分发到对应解析器，返回 (题目列表, 警告列表)。"""
    suffix = Path(file_path).suffix.lower()
    if suffix == ".docx":
        import docx
        doc = docx.Document(file_path)
        # 段内软换行（\n）也要拆成独立行，避免整份卷库被当成一行
        paragraphs = []
        for p in doc.paragraphs:
            paragraphs.extend(p.text.split("\n"))
        return parser.parse_paragraphs(paragraphs)
    if suffix == ".xlsx":
        return excel_parser.parse_workbook(file_path)
    raise ValueError("仅支持 .docx / .xlsx 文件")


def import_file(file_path: str, owner_id: int, deck_name: str | None = None, source_name: str | None = None) -> dict:
    """
    解析文档并入库。
    :param file_path: 本地临时文件路径（.docx / .xlsx）
    :param owner_id: 归属账号 id
    :param deck_name: 题库名称，为空则用文件名
    :param source_name: 原始上传文件名；为空则取临时文件名
    :return: 导入结果统计与警告
    """
    items, warnings = _parse_source(file_path)

    # 来源文件名（去掉目录），用于判断是否为同一套题库的重复上传
    source = source_name or Path(file_path).name
    conn = database.get_conn()

    # 同一账号内同名文档已存在 → 在原题库内补缺；否则新建题库
    existing = conn.execute(
        "SELECT * FROM decks WHERE source = ? AND owner_id = ?", (source, owner_id)
    ).fetchone()
    if existing:
        deck_id = existing["id"]
        name = existing["name"]
    else:
        name = deck_name or source.rsplit(".", 1)[0]
        cur = conn.execute(
            "INSERT INTO decks(owner_id, name, source) VALUES(?, ?, ?)",
            (owner_id, name, source),
        )
        deck_id = cur.lastrowid

    # 题库内已有题干集合，用于跨次去重
    existing_contents = {
        r["content"] for r in conn.execute(
            "SELECT content FROM questions WHERE deck_id = ?", (deck_id,)
        )
    }
    order_row = conn.execute(
        "SELECT COALESCE(MAX(order_no), 0) AS max_no FROM questions WHERE deck_id = ?",
        (deck_id,),
    ).fetchone()
    order_no = order_row["max_no"]

    imported = 0
    skipped = 0

    for it in items:
        # 空题干题（源文档选项标号串行拆出的残题）直接跳过，不入库
        if not it["content"]:
            skipped += 1
            continue
        # 题干重复（含本次已入库的）跳过
        if it["content"] in existing_contents:
            skipped += 1
            continue

        order_no += 1
        cur_q = conn.execute(
            """
            INSERT INTO questions (deck_id, type, content, answer, analysis, order_no)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (deck_id, it["type"], it["content"], it["answer"], it.get("analysis", ""), order_no),
        )
        question_id = cur_q.lastrowid

        # 判断题不写字母选项表（前端用对错按钮作答），双保险过滤残留
        if it["type"] != "judge":
            for opt in it["options"]:
                conn.execute(
                    "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
                    (question_id, opt["label"], opt["text"]),
                )
        existing_contents.add(it["content"])
        imported += 1

    # 刷新题库更新时间
    conn.execute(
        "UPDATE decks SET updated_at = datetime('now','localtime') WHERE id = ?",
        (deck_id,),
    )
    conn.commit()
    conn.close()

    return {
        "deck_id": deck_id,
        "name": name,
        "source": source,
        "parsed": len(items),
        "imported": imported,
        "skipped_duplicate": skipped,
        "existing": len(existing_contents),
        "warnings": warnings,
    }


def import_docx(file_path: str, owner_id: int, deck_name: str | None = None) -> dict:
    """兼容旧调用：导入 Word 文档。"""
    return import_file(file_path, owner_id, deck_name=deck_name)
