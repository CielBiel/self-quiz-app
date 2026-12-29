# -*- coding: utf-8 -*-
"""
Excel 题库解析器（.xlsx）。
表格约定（选项分列）：
    题型 | 题号 | 题目（题干）| 选项A | 选项B | 选项C | 选项D | 答案 | 解析(可空)
解析结果与 parser.parse_paragraphs 保持同一套题目字典结构，便于统一入库。
"""
import re
from typing import List, Dict, Tuple

import openpyxl

from .quiz_types import OPTION_TYPES

# 选项列：列名形如 “选项A”“A”“选项1”，这里只识别 A~H 字母
_RE_OPT_COL = re.compile(r"^选项?([A-H])$")

# 判断题答案里的括号解释，如 “×（应至少满足三次重复检测…）”
_RE_PAREN = re.compile(r"[（(](.+?)[）)]")

# 判断题对错符号
_JUDGE_RIGHT = ("√", "✓", "对", "正确", "T", "t", "是")
_JUDGE_WRONG = ("×", "✗", "✘", "错", "错误", "F", "f", "否")


def normalize_type(text: str) -> str:
    """把 Excel 里的中文题型名归一为内部编码：single/multi/judge/blank/calc/essay。"""
    t = (text or "").strip()
    if any(k in t for k in ("单项", "单选")):
        return "single"
    if any(k in t for k in ("多项", "多选")):
        return "multi"
    if "判断" in t:
        return "judge"
    if "填空" in t:
        return "blank"
    if "计算" in t:
        return "calc"
    if any(k in t for k in ("简答", "论述", "问答")):
        return "essay"
    return "unknown"


def _normalize_judge(raw: str) -> Tuple[str, str]:
    """
    判断题答案归一：返回 (对/错, 括号内解析)。
    兼容 “√”“×（解释…）”“正确”“错误” 等写法。
    """
    s = (raw or "").strip()
    analysis = ""
    m = _RE_PAREN.search(s)
    if m:
        analysis = m.group(1).strip()
    mark = s[0] if s else ""
    if mark in _JUDGE_RIGHT or any(k in s for k in ("正确", "对")):
        return "对", analysis
    if mark in _JUDGE_WRONG or any(k in s for k in ("错误", "错")):
        return "错", analysis
    return s, analysis


def _normalize_objective(raw: str, qtype: str) -> str:
    """客观题答案归一：单选保留字母；多选字母去重排序、逗号分隔。"""
    letters = [ch for ch in (raw or "") if ch.isalpha() and ch.upper() in "ABCDEFGH"]
    if qtype == "multi":
        return ",".join(sorted({ch.upper() for ch in letters}))
    return letters[0].upper() if letters else (raw or "").strip()


def _build_column_index(header: List[str]) -> Dict[str, object]:
    """
    根据表头文字建立列索引。
    返回: {type_col, stem_col, answer_col, analysis_col, opt_cols: {label: idx}}
    """
    idx = {"type_col": None, "stem_col": None, "answer_col": None,
           "analysis_col": None, "opt_cols": {}}
    for i, name in enumerate(header):
        n = (name or "").strip()
        if "题型" in n:
            idx["type_col"] = i
        elif "题号" in n:
            continue  # 题号仅作展示，不入库
        elif "题干" in n or "题目" in n:
            idx["stem_col"] = i
        elif "答案" in n:
            idx["answer_col"] = i
        elif "解析" in n or "分析" in n:
            idx["analysis_col"] = i
        else:
            m = _RE_OPT_COL.match(n)
            if m:
                idx["opt_cols"][m.group(1)] = i
    return idx


def parse_workbook(file_path: str) -> Tuple[List[Dict], List[str]]:
    """解析 .xlsx 题库，返回 (题目列表, 警告列表)。"""
    wb = openpyxl.load_workbook(file_path, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows(values_only=True))

    warnings: List[str] = []
    if not rows:
        return [], ["Excel 表格为空"]

    header = [("" if v is None else str(v)).strip() for v in rows[0]]
    cols = _build_column_index(header)

    if cols["stem_col"] is None or cols["answer_col"] is None:
        return [], ["未识别到“题干”或“答案”列，请核对表头"]

    items: List[Dict] = []
    for line_no, row in enumerate(rows[1:], start=2):
        cells = [("" if v is None else str(v)).strip() for v in row]
        if not any(cells):
            continue  # 跳过整行空行

        qtype = normalize_type(cells[cols["type_col"]] if cols["type_col"] is not None else "")
        content = cells[cols["stem_col"]] if cols["stem_col"] < len(cells) else ""
        answer_raw = cells[cols["answer_col"]] if cols["answer_col"] < len(cells) else ""
        analysis = cells[cols["analysis_col"]] if cols["analysis_col"] is not None and cols["analysis_col"] < len(cells) else ""

        if not content:
            warnings.append(f"第{line_no}行题干为空，已跳过")
            continue

        # 收集选项（仅收非空项）；判断题只存「对/错」答案，不收集字母选项
        options: List[Dict] = []
        if qtype != "judge":
            for label in sorted(cols["opt_cols"].keys()):
                col_i = cols["opt_cols"][label]
                text = cells[col_i] if col_i < len(cells) else ""
                if text:
                    options.append({"label": label, "text": text})

        # 答案按题型归一
        answer = answer_raw
        if qtype == "judge":
            answer, judge_note = _normalize_judge(answer_raw)
            if judge_note and not analysis:
                analysis = judge_note
        elif qtype in OPTION_TYPES:
            answer = _normalize_objective(answer_raw, qtype)
        # blank / calc / essay：答案即参考答案原文，不做改写

        if qtype == "unknown":
            warnings.append(f"第{line_no}行题型无法识别（{cells[cols['type_col']]}），按问答处理")
            qtype = "essay"

        items.append({
            "type": qtype,
            "content": content,
            "options": options,
            "answer": answer,
            "analysis": analysis,
        })

    return items, warnings
