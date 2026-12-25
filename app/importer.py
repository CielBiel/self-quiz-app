# -*- coding: utf-8 -*-
"""
题库入库：把解析出的题目写入数据库。
- 支持 Word(.docx) 与 Excel(.xlsx) 两种来源。
- 同名文档重复上传时，只补入库库里没有的新题；旧题目、错题标记、收藏记录全部保留。
- 同一题库内题干重复的题目自动跳过（去重）。

复检策略（避免导入请求长时间阻塞、卡住全站）：
- 导入接口只做规则解析 + 入库（题目先进入 pending 待确认状态），随后立即返回；
- AI 复检放到后台线程池并发执行（默认 3 并发、单题超时 10 秒），逐题规整后回写；
- AI 不可用 / 超时 / 解析失败一律降级为规则结果，不阻断导入，也不抛出异常。
"""
import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import database, parser, excel_parser, llm_service

logger = logging.getLogger("importer")

# 后台 AI 复检并发数与单题超时（秒）
REVIEW_WORKERS = 3
REVIEW_TIMEOUT = 10.0

# 题干以选项标号开头（选项没拆出来，串行进了题干）
_RE_STEM_OPT = re.compile(r"^[A-H]\s*[.、．]\s*\S")
# 题干只剩答案标记（题目正文与选项丢失）
_RE_ONLY_ANSWER = re.compile(r"^\s*(?:正确答案|答案|【答案】)\s*[：:]?\s*[A-H对错正确错误]?\s*$")


def _needs_review(raw: dict) -> bool:
    """规则解析是否存疑：仅存疑题才交 AI 兜底规整，规则正常的题 AI 不动。"""
    t = raw.get("type") or ""
    stem = (raw.get("content") or "").strip()
    if not stem:
        return True
    if t in ("", "unknown"):
        return True
    if t in ("single", "multi"):
        if not raw.get("options"):
            return True
        if not (raw.get("answer") or "").strip():
            return True
        if _RE_STEM_OPT.match(stem):
            return True
        if _RE_ONLY_ANSWER.match(stem):
            return True
    if t == "judge" and not (raw.get("answer") or "").strip():
        return True
    return False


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


def _review_one(raw: dict) -> dict:
    """
    对规则解析结果做一次 AI 复检。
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
    # 规则解析正常的题不调用 AI，直接沿用规则结果，避免大片改写
    if not _needs_review(raw):
        return base
    if not llm_service.review_enabled():
        return base
    try:
        reviewed = llm_service.review_question(raw, timeout=REVIEW_TIMEOUT)
    except Exception as exc:  # 复检异常不阻断导入
        logger.warning("复检失败：%s", exc)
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


def _persist_review(qid: int, result: dict) -> None:
    """把单题复检结果回写数据库（每题独立连接，线程内使用）。"""
    conn = database.get_conn()
    try:
        conn.execute(
            """
            UPDATE questions SET type=?, content=?, answer=?, analysis=?, ai_fixed=?, issue=?
            WHERE id=?
            """,
            (
                result["type"], result["content"], result["answer"], result["analysis"],
                result["ai_fixed"], result["issue"], qid,
            ),
        )
        # 用建议选项整体替换（判断题不写字母选项）
        conn.execute("DELETE FROM options WHERE question_id=?", (qid,))
        if result["type"] != "judge":
            for opt in result["options"]:
                conn.execute(
                    "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
                    (qid, opt["label"], opt["text"]),
                )
        conn.commit()
    except Exception as exc:
        logger.warning("回写复检结果失败 qid=%s：%s", qid, exc)
        conn.rollback()
    finally:
        conn.close()


def _review_task(items: list) -> None:
    """后台复检任务：线程池并发处理 [(qid, raw), ...]，单题异常互不影响。"""
    def work(item):
        qid, raw = item
        try:
            result = _review_one(raw)
            if result["content"]:
                _persist_review(qid, result)
        except Exception as exc:
            logger.warning("后台复检异常 qid=%s：%s", qid, exc)

    with ThreadPoolExecutor(max_workers=REVIEW_WORKERS) as ex:
        list(ex.map(work, items))


def review_background(items: list) -> None:
    """在后台守护线程中并发复检题目；立即返回，不阻塞导入请求。"""
    if not items:
        return
    thread = threading.Thread(target=_review_task, args=(items,), daemon=True)
    thread.start()


def import_file(file_path: str, owner_id: int, deck_name: str | None = None, source_name: str | None = None) -> dict:
    """
    解析文档并规则入库（新题先进入待确认状态），AI 复检异步在后台进行。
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
        # 若旧题库此前被删进回收站（deleted_at 非空），重新上传时先恢复，
        # 否则新题会挂在已删除题库下，前端“我的题库”列表过滤后看不到。
        if existing["deleted_at"]:
            conn.execute(
                """
                UPDATE decks SET deleted_at = NULL,
                      updated_at = datetime('now','localtime')
                WHERE id = ?
                """,
                (deck_id,),
            )
    else:
        name = deck_name or source.rsplit(".", 1)[0]
        cur = conn.execute(
            "INSERT INTO decks(owner_id, name, source) VALUES(?, ?, ?)",
            (owner_id, name, source),
        )
        deck_id = cur.lastrowid

    # 题库内已有题干集合（含待确认题），用于跨次去重。
    # 软删（回收站/被清掉）的旧题不参与去重，否则重传同源文件时新题会被误判为重复而跳过。
    existing_contents = {
        r["content"] for r in conn.execute(
            "SELECT content FROM questions WHERE deck_id = ? AND deleted_at IS NULL", (deck_id,)
        )
    }
    order_row = conn.execute(
        "SELECT COALESCE(MAX(order_no), 0) AS max_no FROM questions WHERE deck_id = ?",
        (deck_id,),
    ).fetchone()
    order_no = order_row["max_no"]

    imported = 0
    skipped = 0
    pending_items: list = []   # 待后台复检的 [(qid, raw), ...]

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
        # 题干重复（含本次已入库、待确认）跳过
        if raw["content"] in existing_contents:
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
                orig_type, orig_content, orig_options, orig_answer, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, datetime('now','localtime'))
            """,
            (
                deck_id, raw["type"], raw["content"], raw["answer"], raw["analysis"],
                order_no, 0, "",
                raw["type"], raw["content"], orig_options, raw["answer"],
            ),
        )
        question_id = cur_q.lastrowid

        # 判断题不写字母选项表（前端用对错按钮作答），双保险过滤残留
        if raw["type"] != "judge":
            for opt in raw["options"]:
                conn.execute(
                    "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
                    (question_id, opt["label"], opt["text"]),
                )
        existing_contents.add(raw["content"])
        pending_items.append((question_id, raw))
        imported += 1

    # 刷新题库更新时间
    conn.execute(
        "UPDATE decks SET updated_at = datetime('now','localtime') WHERE id = ?",
        (deck_id,),
    )
    conn.commit()
    conn.close()

    # 入库完成后再把新题交给后台复检，避免阻塞本次导入请求
    review_background(pending_items)

    return {
        "deck_id": deck_id,
        "name": name,
        "source": source,
        "parsed": len(items),
        "imported": imported,
        "queued": len(pending_items),
        "ai_reviewed": 0,
        "skipped_duplicate": skipped,
        "existing": len(existing_contents),
        "warnings": warnings,
    }


def import_docx(file_path: str, owner_id: int, deck_name: str | None = None) -> dict:
    """兼容旧调用：导入 Word 文档。"""
    return import_file(file_path, owner_id, deck_name=deck_name)
