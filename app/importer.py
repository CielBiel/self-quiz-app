# -*- coding: utf-8 -*-
"""
题库入库：把解析出的题目写入数据库。
- 支持 Word(.docx) 与 Excel(.xlsx) 两种来源。
- 同名文档重复上传时，只补入库库里没有的新题；旧题目、错题标记、收藏记录全部保留。
- 同一题库内题干重复的题目自动跳过（去重）。
- 导入后先进入「待确认」状态（pending）：经 DeepSeek 复检规整，生成原题 vs 建议对照，
  人工逐条确认后才转为可练习；AI 不可用时降级走规则结果，不阻断导入。
"""
import json
from pathlib import Path

from . import database, parser, excel_parser, llm_service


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


def _review(raw: dict) -> dict:
    """
    对规则解析结果做 AI 复检。
    返回 {type, content, options, answer, analysis, issue, ai_fixed}；
    答案一律以源文件为准，不采信模型输出。AI 不可用则降级返回规则结果。
    """
    base = {
        "type": raw["type"],
        "content": raw["content"],
        "options": raw["options"],
        "answer": raw["answer"],
        "analysis": raw.get("analysis", "") or "",
        "issue": "",
        "ai_fixed": 0,
    }
    if not llm_service.review_enabled():
        return base
    try:
        reviewed = llm_service.review_question(raw)
    except Exception as exc:  # 复检异常不阻断导入
        import logging
        logging.getLogger("importer").warning("复检失败：%s", exc)
        return base
    if not reviewed:
        return base
    base.update({
        "type": reviewed["type"],
        "content": reviewed["content"],
        "options": reviewed["options"],
        "analysis": reviewed["analysis"],
        "issue": reviewed["issue"],
        "ai_fixed": 1,
    })
    # 答案以源文件为准，覆盖模型输出
    base["answer"] = raw["answer"]
    return base


def import_file(file_path: str, owner_id: int, deck_name: str | None = None, source_name: str | None = None) -> dict:
    """
    解析文档并入库（新题先进入待确认状态）。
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

    # 题库内已有题干集合（含待确认题），用于跨次去重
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
    ai_reviewed = 0

    for it in items:
        raw = {
            "type": it["type"],
            "content": it["content"],
            "options": it["options"],
            "answer": it["answer"],
            "analysis": it.get("analysis", "") or "",
        }
        # 规则解析空题干直接跳过
        if not raw["content"]:
            skipped += 1
            continue

        result = _review(raw)
        # 复检后题干为空，跳过
        if not result["content"]:
            skipped += 1
            continue
        # 题干重复（含本次已入库、待确认）跳过
        if result["content"] in existing_contents:
            skipped += 1
            continue

        order_no += 1
        # 原题快照（规则解析结果），供待确认页对照
        orig_options = json.dumps(raw["options"], ensure_ascii=False)
        cur_q = conn.execute(
            """
            INSERT INTO questions (
                deck_id, type, content, answer, analysis, order_no,
                status, ai_fixed, issue,
                orig_type, orig_content, orig_options, orig_answer
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)
            """,
            (
                deck_id, result["type"], result["content"], result["answer"],
                result["analysis"], order_no, result["ai_fixed"], result["issue"],
                raw["type"], raw["content"], orig_options, raw["answer"],
            ),
        )
        question_id = cur_q.lastrowid

        # 判断题不写字母选项表（前端用对错按钮作答），双保险过滤残留
        if result["type"] != "judge":
            for opt in result["options"]:
                conn.execute(
                    "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
                    (question_id, opt["label"], opt["text"]),
                )
        existing_contents.add(result["content"])
        imported += 1
        if result["ai_fixed"]:
            ai_reviewed += 1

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
        "ai_reviewed": ai_reviewed,
        "skipped_duplicate": skipped,
        "existing": len(existing_contents),
        "warnings": warnings,
    }


def import_docx(file_path: str, owner_id: int, deck_name: str | None = None) -> dict:
    """兼容旧调用：导入 Word 文档。"""
    return import_file(file_path, owner_id, deck_name=deck_name)
