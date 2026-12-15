# -*- coding: utf-8 -*-
"""
题库导入解析器。
支持解析当前样例这种 Word 文档：
  - 单选 / 多选 / 判断：题干 → 选项(A. B. C. D.) → 【答案】X
  - 简答 / 论述：题干 → 参考答案/参考要点 → 多段参考答案
解析结果为结构化字典列表，再由入库函数写入数据库。
"""
import re
from typing import List, Dict, Tuple

# 题干：以“数字 + 点号”开头（顿号“、”用于答案内部枚举，不误判为新题干）
RE_QUESTION = re.compile(r"^\d+\s*[.．]\s*(.+)$")
# 选项：以 A~H + 点/顿号 开头
RE_OPTION = re.compile(r"^([A-H])\s*[.、．]\s*(.+)$")
# 客观题答案：【答案】后接字母或 对/错
RE_ANSWER = re.compile(r"^【答案】\s*(.+?)\s*$")
# 主观题答案标记行
RE_ESSAY_MARK = re.compile(r"^(参考答案|参考要点)\s*[：:]\s*$")
# 分节标题：一、二、三……
RE_SECTION = re.compile(r"^[一二三四五六七八九十]+、\s*(.+)$")


def _section_type(title: str) -> str:
    """根据分节标题文字判断题型。"""
    if "单项" in title or "单选" in title:
        return "single"
    if "多项" in title or "多选" in title:
        return "multi"
    if "判断" in title:
        return "judge"
    if "简答" in title:
        return "essay"
    if "论述" in title:
        return "essay"
    return "unknown"


def _normalize_judge(text: str) -> str:
    """判断题答案归一为 对 / 错。"""
    t = text.strip()
    if t in ("对", "正确", "√", "T", "t", "是"):
        return "对"
    if t in ("错", "错误", "×", "F", "f", "否"):
        return "错"
    return t


def _is_noise_line(line: str) -> bool:
    """主观题答案里夹杂的孤立批注行，如“三”“二，八”，识别后跳过。"""
    s = line.strip()
    if re.fullmatch(r"[一二三四五六七八九十]{1,2}[，,、]?", s):
        return True
    return False


def _clean_content(text: str) -> str:
    """清洗题干尾部噪声：句末标点后的孤立章节序号（如“……。三”）、“答题卡”字样。"""
    t = text.strip()
    t = re.sub(r"答题卡\s*$", "", t).strip()
    # 序号前必须是句末标点，避免误删“统一”等正常结尾里的单字
    t = re.sub(r"[。！？!?]\s*[一二三四五六七八九十]{1,2}\s*$", "", t).strip()
    return t


def parse_paragraphs(ps: List[str]) -> Tuple[List[Dict], List[str]]:
    """
    解析段落文本，返回 (题目列表, 警告列表)。
    题目字典：type / content / options[{label,text}] / answer / note
    """
    items: List[Dict] = []
    warnings: List[str] = []
    qtype = "unknown"

    i = 0
    n = len(ps)
    current: Dict | None = None
    pending_split = False  # 刚因重复标号拆出新题，下一答案应回填前一题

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

        # 1) 分节标题 → 切换题型
        m_sec = RE_SECTION.match(line)
        if m_sec and ("题" in line or "选择" in line or "判断" in line or "简答" in line or "论述" in line):
            qtype = _section_type(m_sec.group(1))
            continue

        # 2) 主观题答案标记行：后续段落并入参考答案
        if RE_ESSAY_MARK.match(line) and current is not None and current["type"] == "essay":
            current["_in_answer"] = True
            continue

        # 3) 新题干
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

        # 4) 选项行（仅客观题收集）
        m_opt = RE_OPTION.match(line)
        if m_opt and current is not None and current["type"] in ("single", "multi"):
            label = m_opt.group(1)
            labels = [o["label"] for o in current["options"]]
            if label in labels:
                # 第二轮重复标号：源文档把两题挤进同一题块，拆成新题；
                # 拆出的第二题题干/答案在源文档中缺失，留空待手动补全。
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

        # 5) 客观题答案行
        m_ans = RE_ANSWER.match(line)
        if m_ans and current is not None and current["type"] in ("single", "multi", "judge"):
            raw = m_ans.group(1)
            # 串行块的答案实际属于拆分前的第一题，回填到前一题
            target = items[-1] if pending_split else current
            pending_split = False
            if target["type"] == "judge":
                target["answer"] = _normalize_judge(raw)
            elif target["type"] == "multi":
                # 多选答案如 ACD → 拆成字母列表，入库时用逗号分隔
                target["answer"] = ",".join(sorted(set(raw)))
            else:
                target["answer"] = raw
            continue

        # 6) 主观题答案正文：累加进 answer
        if current is not None and current["type"] == "essay" and current.get("_in_answer"):
            if _is_noise_line(line):
                continue
            current["answer"] = (current["answer"] + "\n" + line).strip()
            continue

    close_current()

    # ---- 解析后校验，收集警告 ----
    for idx, it in enumerate(items, start=1):
        if it["type"] in ("single", "multi") and len(it["options"]) > 4:
            warnings.append(f"第{idx}题选项超过4个（{len(it['options'])}），源文件可能混入两题：{it['content'][:20]}…")
        if it["type"] in ("single", "multi", "judge") and not it["answer"]:
            warnings.append(f"第{idx}题缺少答案：{it['content'][:20]}…")
        if not it["content"]:
            warnings.append(f"第{idx}题题干为空")

    # 清理内部临时字段
    for it in items:
        it.pop("_in_answer", None)

    return items, warnings
