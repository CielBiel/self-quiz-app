# -*- coding: utf-8 -*-
"""
题库导入解析器，兼容两种 Word 排版：

格式一（编号 + 独立答案行）：
  - 单选 / 多选 / 判断：题干「1. xxxx」→ 选项「A. xxx」→「【答案】X」
  - 简答 / 论述：题干 → 参考答案/参考要点 → 多段参考答案

格式二（无编号 + 内嵌答案，常见于按题型导出的卷库）：
  - 首行为裸题型标题：「单选 / 多选 / 判断 / 简答 / 论述」
  - 题干为连续自然语言段落（多选可能跨两段），答案嵌在题干括号「（A）」内；
    判断题没有括号答案，正确选项尾部带「👌」（A.对 / B.错）。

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
# 内嵌括号答案：（A）/（ABD）/（对）/（错）
RE_BRACKET = re.compile(r"（\s*([A-H]{1,4}|对|错|正确|错误)\s*）")
# 裸题型标题：整行就是 单选 / 多选题 / 判断 ……
RE_PLAIN_TITLE = re.compile(r"^\s*(单选题?|多选题?|判断题?|简答题?|论述题?)\s*$")
# 题型标注行：33. (论述题, 30 分) / (单选题) 等，括号内标明题型
RE_TYPE_TAG = re.compile(r"[（(]\s*(单选题?|多选题?|判断题?|简答题?|论述题?)\s*[,，]?[^)）]*[)）]")
# 纯分节序号行：一 / 二 / 五，七（只有序号、不带标题文字）
RE_ORDINAL = re.compile(r"^[一二三四五六七八九十]+(?:[，,、][一二三四五六七八九十]+)*$")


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
            # 判断题：用选项表情对应的标号回填答案（A→对，B→错）
            if current["type"] == "judge" and current.get("_correct_label"):
                current["answer"] = "对" if current["_correct_label"] == "A" else "错"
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

        # 2) 裸题型标题 → 切换题型（格式二首行）
        if RE_PLAIN_TITLE.match(line):
            qtype = _section_type(line)
            continue

        # 2.5) 题型标注行：33. (论述题, 30 分) → 收束上一题并按括号内文字定题型
        m_tag = RE_TYPE_TAG.search(line)
        if m_tag:
            close_current()
            qtype = _section_type(m_tag.group(1))
            continue

        # 2.6) 纯分节序号行（一 / 二 / 五，七）→ 噪声，跳过
        if RE_ORDINAL.match(line):
            continue

        # 3) 主观题答案标记行：后续段落并入参考答案
        if RE_ESSAY_MARK.match(line) and current is not None and current["type"] == "essay":
            current["_in_answer"] = True
            continue

        # 4) 选项行（客观题收集）
        m_opt = RE_OPTION.match(line)
        if m_opt and current is not None and current["type"] in ("single", "multi", "judge"):
            label = m_opt.group(1)
            text = m_opt.group(2).strip()
            is_correct = "👌" in text
            text = text.replace("👌", "").strip()
            labels = [o["label"] for o in current["options"]]
            if label in labels:
                # 第二轮重复标号：源文档把两题挤进同一题块，拆成新题；
                # 拆出的第二题题干/答案在源文档中缺失，留空待手动补全。
                close_current()
                pending_split = True
                current = {
                    "type": qtype,
                    "content": "",
                    "options": [{"label": label, "text": text}],
                    "answer": "",
                    "analysis": "",
                    "_in_answer": False,
                }
                if is_correct:
                    current["_correct_label"] = label
            else:
                current["options"].append({"label": label, "text": text})
                if is_correct:
                    current["_correct_label"] = label
            current["_has_options"] = True
            continue

        # 5) 旧编号题干 → 关闭上一题，新建
        m_q = RE_QUESTION.match(line)
        if m_q:
            close_current()
            pending_split = False
            current = {
                "type": qtype,
                "content": _clean_content(m_q.group(1)),
                "options": [],
                "answer": "",
                "analysis": "",
                "_in_answer": False,
            }
            continue

        # 6) 旧格式独立答案行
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

        # 7) 主观题答案正文：题干之后的普通段落一律归入参考答案
        #    （兼容有「参考答案：」标记和无标记两种卷库；主观题没有选项，题干段后即答案段）
        if current is not None and current["type"] == "essay":
            seg = re.sub(r"^(答|参考答案|参考要点)\s*[：:]\s*", "", line).strip()
            # 去掉答案尾部孤立的作答次数噪声，如「……要求。4次」
            seg = re.sub(r"[。！？!?]\s*\d+\s*次\s*$", "。", seg).strip()
            if not _is_noise_line(seg):
                current["answer"] = (current["answer"] + "\n" + seg).strip()
            continue

        # 8) 无编号题干段（格式二）：提取内嵌括号答案，括号本身不入题干
        mbr = RE_BRACKET.search(line)
        stem = RE_BRACKET.sub("", line).strip()
        stem = re.sub(r"\s{2,}", " ", stem)

        if current is not None and not current.get("_has_options"):
            # 上一题还没收过选项 → 本段是题干续段（多选跨两段），拼接
            current["content"] = (current["content"] + " " + stem).strip()
        else:
            close_current()
            pending_split = False
            current = {
                "type": qtype,
                "content": stem,
                "options": [],
                "answer": "",
                "analysis": "",
                "_in_answer": False,
            }

        if mbr:
            raw_ans = mbr.group(1)
            if current["type"] == "judge":
                current["answer"] = _normalize_judge(raw_ans)
            elif current["type"] == "multi":
                current["answer"] = ",".join(sorted(set(raw_ans)))
            else:
                current["answer"] = raw_ans
        continue

    close_current()

    # 剔除文档标题残题：题型未定、无答案、无选项、短行且不含句末标点
    items = [
        it for it in items
        if not (
            it["type"] == "unknown"
            and not it["answer"]
            and not it["options"]
            and len(it["content"].strip()) < 10
            and not re.search(r"[？?。！!]", it["content"])
        )
    ]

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
        it.pop("_correct_label", None)
        it.pop("_has_options", None)

    return items, warnings
