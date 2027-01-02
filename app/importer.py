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

from . import database, parser, excel_parser, llm_service, blank_slots
from .quiz_types import QUESTION_TYPES, SUBJECTIVE_TYPES, OPTION_TYPES

logger = logging.getLogger("importer")

# 后台 AI 复检并发数与单题超时（秒）
REVIEW_WORKERS = 3
REVIEW_TIMEOUT = 10.0

# 题干以选项标号开头（选项没拆出来，串行进了题干）
_RE_STEM_OPT = re.compile(r"^[A-H]\s*[.、．]\s*\S")
# 题干只剩答案标记（题目正文与选项丢失）
_RE_ONLY_ANSWER = re.compile(r"^\s*(?:正确答案|答案|【答案】)\s*[：:]?\s*[A-H对错正确错误]?\s*$")

# 判断题答案标记与对错词
_JUDGE_MARKS = "√✔✓✅×✘✗❌❎"
_JUDGE_WORDS = ("对", "错", "正确", "错误")
# 填空空位：连续下划线、全角下划线、空括号占位
_BLANK_SLOT = re.compile(r"_{2,}|＿{2,}|（\s{1,}）|\(\s{1,}\)")
# 计算题信号词
_CALC_KEYWORDS = ("计算", "求", "列式", "Δ", "温差", "质量分数", "摩尔", "流量", "回收率", "偏差", "换算")
# 数值+单位（出现在答案里视为计算结果）
_CALC_UNIT = re.compile(r"\d+(?:\.\d+)?\s*(?:℃|°C|kg|g/L|mg/L|mol/L|%|mL|L|Pa|kPa|MPa|nm|mm|g|mol)")


def _has_judge_answer(answer: str) -> bool:
    """答案是否为判断题标记（对错符号或对错词）。"""
    a = answer or ""
    return any(c in a for c in _JUDGE_MARKS) or any(w in a for w in _JUDGE_WORDS)


def _looks_calc(content: str, answer: str) -> bool:
    """是否为计算题：题干带计算信号词，或题干与答案都含数值+单位。"""
    if any(k in content for k in _CALC_KEYWORDS):
        return True
    return bool(_CALC_UNIT.search(answer or "")) and bool(_CALC_UNIT.search(content or ""))


def _coerce_type(raw: dict) -> str:
    """入库出口题型兜底：合法题型原样保留；unknown/空/非法题型按信号归类。

    归类顺序：
    - 有选项 → 客观题：答案对错标记→判断；答案字母≥2→多选；否则单选；
    - 无选项 → 主观题：带填空空位→填空 blank；带计算信号→计算 calc；其余简答/论述 essay。
    兜底成客观题但仍缺答案时，保持题型，由待确认队列人工补答案。

    出口保护：判断题若没有选项、答案却是整句长段中文，说明是主观题被误判成
    判断，纠正为 essay，避免简答/案例/配对题落成对错按钮。
    """
    t = (raw.get("type") or "").strip()
    content = (raw.get("content") or "").strip()
    options = raw.get("options") or []
    answer = (raw.get("answer") or "").strip()

    if t in QUESTION_TYPES:
        if t == "judge" and not options and len(answer) > 6 and re.search(r"[一-鿿]", answer):
            return "essay"
        return t

    if options:
        if _has_judge_answer(answer):
            return "judge"
        letters = [ch for ch in answer.upper() if ch in "ABCDEFGH"]
        return "multi" if len(letters) >= 2 else "single"

    if _BLANK_SLOT.search(content):
        return "blank"
    if _looks_calc(content, answer):
        return "calc"
    return "essay"



def _needs_review(raw: dict) -> bool:
    """规则解析是否存疑：仅存疑题才交 AI 兜底规整，规则正常的题 AI 不动。"""
    t = raw.get("type") or ""
    stem = (raw.get("content") or "").strip()
    if not stem:
        return True
    # 截图题（除纯解答页外）一律交 AI 复核题型与拆分，纠正计算题被误判成选择题
    if raw.get("source") == "screenshot":
        return raw.get("issue") != "answer_only"
    if t in ("", "unknown"):
        return True
    if t in OPTION_TYPES:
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
    if suffix == ".txt":
        text = Path(file_path).read_text(encoding="utf-8", errors="ignore")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return parser.parse_paragraphs(lines)
    if suffix == ".pdf":
        from . import pdf_parser
        return pdf_parser.parse_pdf(file_path)
    if suffix in (".jpg", ".jpeg", ".png", ".webp"):
        from . import screenshot_parser
        items, warns = screenshot_parser.parse_screenshot(file_path)
        if items:
            for it in items:
                it.setdefault("source", "screenshot")
            return items, warns
        # 截图层拆不出有效题（纸质 / 纯文档截图等）：回退通用规则解析
        from . import ocr_service
        lines = ocr_service.recognize_image(file_path)
        items2, warns2 = parser.parse_paragraphs(lines)
        return items2, warns + warns2
    raise ValueError(f"暂不支持的文件类型：{suffix}")


def _review_one(raw: dict) -> dict:
    """
    对规则解析结果做一次 AI 复检。
    返回 {type, content, options, answer, analysis, issue, ai_fixed}；
    客观题答案以源文件为准，主观题（计算/问答/填空）答案取模型从 OCR 提取的解答过程。
    AI 不可用则降级返回规则结果。
    """
    base = {
        "type": raw["type"],
        "content": raw["content"],
        "options": raw["options"],
        "answer": raw["answer"],
        "analysis": raw.get("analysis", "") or "",
        "issue": raw.get("issue", "") or "",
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
    # 题型白名单：模型返回非法题型时回退规则原题型；原题型也非法（如 unknown）再兜底 essay
    ai_type = reviewed["type"]
    if ai_type in QUESTION_TYPES:
        final_type = ai_type
    else:
        fallback = raw["type"] if raw["type"] in QUESTION_TYPES else "essay"
        logger.warning(
            "AI 复检返回非法题型 %r，回退为 %r；题干：%s",
            ai_type, fallback, (raw.get("content") or "")[:30],
        )
        final_type = fallback
    base.update({
        "type": final_type,
        "content": reviewed["content"],
        "options": reviewed["options"],
        "analysis": reviewed["analysis"],
        "issue": reviewed["issue"] or base["issue"],
        "ai_fixed": 1,
    })
    # 客观题答案以源文件为准；主观题答案用模型提取的解答过程
    if final_type in SUBJECTIVE_TYPES:
        base["answer"] = reviewed["answer"]
    else:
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
        # 用建议选项整体替换；判断题也保留 A/B 选项记录（前端判断题不渲染字母选项）
        conn.execute("DELETE FROM options WHERE question_id=?", (qid,))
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


def _resolve_deck(conn, owner_id: int, deck_name: str | None, fallback_source: str):
    """确定本次导入归属的题库，返回 (deck_id, name, source)。

    - 填了题库名：主人名下同名未删题库复用补缺，否则新建；
    - 未填名：按来源文件名补缺（沿用原逻辑），回收站题库先恢复。
    """
    if deck_name:
        row = conn.execute(
            "SELECT * FROM decks WHERE owner_id=? AND name=? AND deleted_at IS NULL",
            (owner_id, deck_name),
        ).fetchone()
        if row:
            return row["id"], row["name"], row["source"]
        cur = conn.execute(
            "INSERT INTO decks(owner_id, name, source) VALUES(?, ?, ?)",
            (owner_id, deck_name, fallback_source),
        )
        return cur.lastrowid, deck_name, fallback_source

    row = conn.execute(
        "SELECT * FROM decks WHERE source=? AND owner_id=?", (fallback_source, owner_id)
    ).fetchone()
    if row:
        if row["deleted_at"]:
            conn.execute(
                "UPDATE decks SET deleted_at=NULL, updated_at=datetime('now','localtime') WHERE id=?",
                (row["id"],),
            )
        return row["id"], row["name"], row["source"]
    name = fallback_source.rsplit(".", 1)[0]
    cur = conn.execute(
        "INSERT INTO decks(owner_id, name, source) VALUES(?, ?, ?)",
        (owner_id, name, fallback_source),
    )
    return cur.lastrowid, name, fallback_source


def import_files(files: list[dict], owner_id: int, deck_name: str | None = None,
                deck_id: int | None = None) -> dict:
    """
    多文件合并导入：一批文件解析后归入同一个题库，新题先进入待确认状态。
    :param files: [{path, source, image_rel}]，image_rel 为该文件对应原图可访问路径（可空）
    :param owner_id: 归属账号 id
    :param deck_name: 题库名称，为空则按来源文件名；与 deck_id 同时存在时以 deck_id 为准
    :param deck_id: 指定已有题库 id，传入后新题追加进该题库（需已校验归属）
    :return: 导入结果统计与警告
    """
    grouped: list[tuple[dict, str | None, str]] = []
    unrecognized_files: list[str] = []
    warnings: list[str] = []
    total_parsed = 0

    for f in files:
        try:
            items, warns = _parse_source(f["path"])
        except Exception as exc:  # 单个文件失败不阻断其他文件
            logger.warning("解析失败 %s：%s", f["source"], exc)
            warnings.append(f"{f['source']} 解析失败：{exc}")
            continue
        warnings.extend(warns)
        total_parsed += len(items)
        image_rel = f.get("image_rel")
        if items:
            for it in items:
                grouped.append((it, image_rel, it.get("issue", "") or ""))
        elif image_rel:
            # 图片未能自动拆出题：兜底留一条待人工补录记录并挂原图，便于在待确认页对照原图手动补录或驳回
            grouped.append(({
                "type": "unknown",
                "content": f"【待人工补录】{f['source']}",
                "options": [],
                "answer": "",
                "analysis": "",
            }, image_rel, "unrecognized"))
            unrecognized_files.append(f["source"])

    fallback_source = files[0]["source"] if files else "题库"
    if not grouped:
        return {
            "deck_id": None, "name": "", "source": fallback_source,
            "parsed": total_parsed, "imported": 0, "queued": 0,
            "ai_reviewed": 0, "skipped_duplicate": 0, "existing": 0, "warnings": warnings,
        }

    conn = database.get_conn()
    if deck_id is not None:
        row = conn.execute(
            "SELECT * FROM decks WHERE id=? AND owner_id=? AND deleted_at IS NULL",
            (deck_id, owner_id),
        ).fetchone()
        if not row:
            conn.close()
            raise ValueError("指定的题库不存在或无权操作")
        deck_id, name, source = row["id"], row["name"], row["source"]
    else:
        deck_id, name, source = _resolve_deck(conn, owner_id, deck_name, fallback_source)

    # 题库内已有题干集合（含待确认题），用于跨次去重；软删旧题不参与
    existing_contents = {
        r["content"] for r in conn.execute(
            "SELECT content FROM questions WHERE deck_id=? AND deleted_at IS NULL", (deck_id,)
        )
    }
    order_row = conn.execute(
        "SELECT COALESCE(MAX(order_no), 0) AS max_no FROM questions WHERE deck_id=?", (deck_id,)
    ).fetchone()
    order_no = order_row["max_no"]

    imported = 0
    skipped = 0
    pending_items: list = []

    for it, image_rel, issue in grouped:
        orig_content = it["content"]
        # 先规整题干空位（方括号/空括号/顿号/汉字间空格 → ____），抽出候选答案
        stem, extracted = blank_slots.normalize_blank_stem(orig_content)
        raw = {
            "type": it["type"],
            "content": stem,
            "options": it["options"],
            "answer": it["answer"],
            "analysis": it.get("analysis", "") or "",
            "source": it.get("source", ""),
            "raw_text": it.get("raw_text", "") or "",
            "issue": issue,
        }
        # 入库出口题型兜底：unknown/非法题型按信号归类，orig_type 留存原始题型便于追溯
        raw["orig_type"] = it["type"]
        raw["type"] = _coerce_type(raw)
        # 仅填空题采用规整后的题干与抽取答案；非填空还原原文，避免误伤
        if raw["type"] == "blank":
            raw["answer"] = blank_slots.resolve_blank_answer(raw["answer"], extracted)
        else:
            raw["content"] = orig_content
        if not raw["content"]:
            skipped += 1
            continue
        if raw["content"] in existing_contents:
            skipped += 1
            continue

        order_no += 1
        orig_options = json.dumps(raw["options"], ensure_ascii=False)
        cur_q = conn.execute(
            """
            INSERT INTO questions (
                deck_id, type, content, answer, analysis, order_no,
                status, ai_fixed, issue, image_path,
                orig_type, orig_content, orig_options, orig_answer, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, datetime('now','localtime'))
            """,
            (
                deck_id, raw["type"], raw["content"], raw["answer"], raw["analysis"],
                order_no, 0, issue, image_rel,
                raw["orig_type"], raw["content"], orig_options, raw["answer"],
            ),
        )
        question_id = cur_q.lastrowid

        # 判断题也保留 A/B 选项记录（前端判断题不渲染字母选项，仅作信息留存）
        for opt in raw["options"]:
            conn.execute(
                "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
                (question_id, opt["label"], opt["text"]),
            )
        existing_contents.add(raw["content"])
        # 未识别兜底、纯解答页条目不交 AI 复检，保留原图与标记等待人工补录/配对
        if issue not in ("unrecognized", "answer_only"):
            pending_items.append((question_id, raw))
        imported += 1

    conn.execute(
        "UPDATE decks SET updated_at=datetime('now','localtime') WHERE id=?", (deck_id,)
    )
    conn.commit()
    conn.close()

    review_background(pending_items)

    return {
        "deck_id": deck_id,
        "name": name,
        "source": source,
        "parsed": total_parsed,
        "imported": imported,
        "queued": len(pending_items),
        "ai_reviewed": 0,
        "skipped_duplicate": skipped,
        "existing": len(existing_contents),
        "unrecognized": len(unrecognized_files),
        "unrecognized_files": unrecognized_files,
        "warnings": warnings,
    }


def import_file(file_path: str, owner_id: int, deck_name: str | None = None,
                source_name: str | None = None) -> dict:
    """兼容旧调用：导入单个文档。"""
    source = source_name or Path(file_path).name
    return import_files(
        [{"path": file_path, "source": source, "image_rel": None}],
        owner_id, deck_name=deck_name,
    )


def import_docx(file_path: str, owner_id: int, deck_name: str | None = None) -> dict:
    """兼容旧调用：导入 Word 文档。"""
    return import_file(file_path, owner_id, deck_name=deck_name)
