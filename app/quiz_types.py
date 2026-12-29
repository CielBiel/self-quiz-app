# -*- coding: utf-8 -*-
"""
题型编码统一常量与校验。

后端各模块（main / importer / parser / answer_service / llm_service / excel_parser）
共用这一份定义，避免题型集合在多处硬编码导致不一致。

题型编码：
- single 单选：题干后有 A/B/C/D 等选项，仅一个正确选项
- multi  多选：有选项，正确选项不少于两个
- judge  判断：题干为陈述句，答案为“对/错”
- blank  填空：题干带下划线空位，答案为短语或词组
- calc   计算：要求代入公式计算，答案为计算过程与结果
- essay  简答/问答/论述：要求文字阐述要点，答案为成段参考要点

说明：规则解析阶段可能出现 "unknown"（存疑待 AI 重判），它不属于合法落库题型；
落库/判分/分组前必须经 normalize_question_type 兜底。
"""

# 合法题型（落库口径）
QUESTION_TYPES = ("single", "multi", "judge", "blank", "calc", "essay")

# 主观题：不自动判分，答案为参考要点 / 计算过程
SUBJECTIVE_TYPES = ("essay", "blank", "calc")

# 带 A/B 字母选项的客观题（判断题用对错按钮，不写字母选项表）
OPTION_TYPES = ("single", "multi")

# 客观题：单选 / 多选 / 判断（自动判分，答案为字母或对错）
OBJECTIVE_TYPES = ("single", "multi", "judge")


def is_valid_question_type(t) -> bool:
    """判断题型编码是否为合法落库题型。"""
    return t in QUESTION_TYPES


def normalize_question_type(t, fallback: str = "essay") -> str:
    """归一题型编码：合法则原样返回；非法/空值回退到 fallback（默认 essay）。

    调用方若希望优先回退“规则解析原题型”，可把 fallback 传成原题型；
    原题型也非法时，应由上层再兜底一次，保证最终落库值落在 QUESTION_TYPES 内。
    """
    t = (t or "").strip()
    return t if t in QUESTION_TYPES else fallback
