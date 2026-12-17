# -*- coding: utf-8 -*-
"""
题库段落解析器（纯字符串处理，与本地版 app/parser.py 保持一致）。
支持：单选 / 多选 / 判断 / 简答·论述；题干 → 选项 → 【答案】。
"""
import re

RE_QUESTION = re.compile(r"^\d+\s*[.．]\s*(.+)$")
RE_OPTION = re.compile(r"^([A-H])\s*[.、．]\s*(.+)$")
RE_ANSWER = re.compile(r"^【答案】\s*(.+?)\s*$")
RE_ESSAY_MARK = re.compile(r"^(参考答案|参考要点)\s*[：:]\s*$")
RE_SECTION = re.compile(r"^[一二三四五六七八九十]+、\s*(.+)$")


def _section_type(title: str) -> str:
    if "单项" in title or "单选" in title:
        return "single"
    if "多项" in title or "多选" in title:
        return "multi"
    if "判断" in title:
        return "judge"
    if "简答" in title or "论述" in title:
        return "essay"
    return "unknown"


def _normalize_judge(text: str) -> str:
    t = text.strip()
    if t in ("对", "正确", "√", "T", "t", "是"):
        return "对"
    if t in ("错", "错误", "×", "F", "f", "否"):
        return "错"
    return t


def _is_noise_line(line: str) -> bool:
    s = line.strip()
    return bool(re.fullmatch(r"[一二三四五六七八九十]{1,2}[，,、]?", s))


def _clean_content(text: str) -> str:
    t = text.strip()
    t = re.sub(r"答题卡\s*$", "", t).strip()
    t = re.sub(r"[。！？!?]\s*[一二三四五六七八九十]{1,2}\s*$", "", t).strip()
    return t


def parse_paragraphs(ps: list[str]):
    """返回 (题目列表, 警告列表)。"""
    items: list[dict] = []
    warnings: list[str] = []
    qtype = "unknown"
    i = 0
    n = len(ps)
    current: dict | None = None
    pending_split = False

    def close_current():
        nonlocal current
        if current is not None:
            items.append(current)
        current = None

    while i < n:
        line = ps[i].strip()
        i += 1
        if not line:
            continue

        m_sec = RE_SECTION.match(line)
        if m_sec and ("题" in line or "选择" in line or "判断" in line or "简答" in line or "论述" in line):
            qtype = _section_type(m_sec.group(1))
            continue

        if RE_ESSAY_MARK.match(line) and current is not None and current["type"] == "essay":
            current["_in_answer"] = True
            continue

        m_q = RE_QUESTION.match(line)
        if m_q:
            close_current()
            current = {
                "type": qtype,
                "content": _clean_content(m_q.group(1)),
                "options": [],
                "answer": "",
                "analysis": "",
                "_in_answer": False,
            }
            continue

        m_opt = RE_OPTION.match(line)
        if m_opt and current is not None and current["type"] in ("single", "multi"):
            label = m_opt.group(1)
            labels = [o["label"] for o in current["options"]]
            if label in labels:
                close_current()
                pending_split = True
                current = {
                    "type": qtype,
                    "content": "",
                    "options": [{"label": label, "text": m_opt.group(2).strip()}],
                    "answer": "",
                    "analysis": "",
                    "_in_answer": False,
                }
            else:
                current["options"].append({"label": label, "text": m_opt.group(2).strip()})
            continue

        m_ans = RE_ANSWER.match(line)
        if m_ans and current is not None and current["type"] in ("single", "multi", "judge"):
            raw = m_ans.group(1)
            target = items[-1] if pending_split else current
            pending_split = False
            if target["type"] == "judge":
                target["answer"] = _normalize_judge(raw)
            elif target["type"] == "multi":
                target["answer"] = ",".join(sorted(set(raw)))
            else:
                target["answer"] = raw
            continue

        if current is not None and current["type"] == "essay" and current.get("_in_answer"):
            if _is_noise_line(line):
                continue
            current["answer"] = (current["answer"] + "\n" + line).strip()
            continue

    close_current()

    for idx, it in enumerate(items, start=1):
        if it["type"] in ("single", "multi") and len(it["options"]) > 4:
            warnings.append(f"第{idx}题选项超过4个（{len(it['options'])}）：{it['content'][:20]}…")
        if it["type"] in ("single", "multi", "judge") and not it["answer"]:
            warnings.append(f"第{idx}题缺少答案：{it['content'][:20]}…")
        if not it["content"]:
            warnings.append(f"第{idx}题题干为空")

    for it in items:
        it.pop("_in_answer", None)

    return items, warnings
