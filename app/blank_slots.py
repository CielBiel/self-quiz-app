# -*- coding: utf-8 -*-
"""
填空题空位规整：把各种常见空位记号统一成标准下划线 ____，并按空位顺序抽取括号内已填答案。

严格口径（宁严勿宽，避免把正常排版误判成空位）：
- 方括号包内容  [内容] / ［内容］：空位；抽出括号内容作为该空候选答案；内容非空、≤12 字、不含换行/方括号。
- 空括号  （  ） / ( )：括号内仅空白，空位，不抽答案。
- 连续顿号  、、：两个顿号之间无文字，顿号间隙作为空位。
- 连续空格：两侧都是中文汉字、中间单个或多个半角/全角空格，空位。
- 纯标签后直接分号/句号、无任何记号（如“原因；偏离；”）：不自动猜，保持原样。

答案口径：题干括号抽取的内容只在答案字段为空时补入；答案字段已有值一律保留，不覆盖。
"""

import re

# 标准下划线空位：≥2 个半角或全角下划线
STD_UNDERSCORE = re.compile(r"_{2,}|＿{2,}")

# 方括号包内容：[⑧] / ［答案］ 等；内容非空、短、不含括号与换行
_BRACKET_CONTENT = re.compile(r"[\[［]\s*([^\[\]［］\n]{1,12}?)\s*[\]］]")
# 空括号：内部仅空白
_EMPTY_PAREN = re.compile(r"[（(]\s*[）)]")
# 连续顿号：两个顿号之间没有文字（允许空白）
_DOUBLE_DUN = re.compile(r"、\s*、")
# 汉字之间的空格空位：两侧都是中文汉字，中间单个或多个半角/全角空格；
# 数字、英文与汉字之间的空格（如 “t1 降至”“V-101 液位”）不算空位
_CN_SPACE = re.compile(r"(?<=[一-鿿])[ \u3000]+(?=[一-鿿])")
# 题干尾部题型残留标注：(填空题) / （填空题）
_TAIL_TYPE_TAG = re.compile(r"\s*[（(]\s*填空题?\s*[）)]\s*$")


def normalize_blank_stem(content: str) -> tuple[str, list[str]]:
    """把题干中的各种空位记号规整成标准下划线 ____。

    返回 (规整后题干, 按空位出现顺序抽出的候选答案列表)；
    抽不出答案的空位，列表对应位置为空串。
    """
    text = (content or "").strip()
    extracted: list[str] = []

    # 1) 方括号包内容：抽内容，空位替换为下划线
    def _bracket_sub(m: re.Match) -> str:
        extracted.append(m.group(1).strip())
        return "____"

    text = _BRACKET_CONTENT.sub(_bracket_sub, text)

    # 2) 空括号：空位，无抽取答案
    def _empty_paren_sub(_m: re.Match) -> str:
        extracted.append("")
        return "____"

    text = _EMPTY_PAREN.sub(_empty_paren_sub, text)

    # 3) 连续顿号 、、：拆成两个空位，保留中间顿号作为列举分隔
    def _double_dun_sub(_m: re.Match) -> str:
        extracted.append("")
        extracted.append("")
        return "____、____"

    text = _DOUBLE_DUN.sub(_double_dun_sub, text)

    # 4) 汉字之间的空格：空位，无抽取答案
    def _space_sub(_m: re.Match) -> str:
        extracted.append("")
        return "____"

    text = _CN_SPACE.sub(_space_sub, text)

    # 5) 剥离题干尾部题型残留标注（在空位规整之后，避免影响空位判断）
    text = _TAIL_TYPE_TAG.sub("", text).strip()

    # 6) 统一标准下划线长度：多个连续下划线规整为固定 4 个
    text = STD_UNDERSCORE.sub("____", text)

    return text.strip(), extracted


def resolve_blank_answer(existing: str, extracted: list[str]) -> str:
    """决定最终答案：已有答案字段非空则保留；为空时用抽取内容按中文分号拼接。

    中间空串保留以对齐空位；尾部连续空串丢弃。
    """
    existing = (existing or "").strip()
    if existing:
        return existing
    parts = [(x or "").strip() for x in extracted]
    while parts and parts[-1] == "":
        parts.pop()
    return "；".join(parts)


def count_slots(content: str) -> int:
    """统计题干中的空位数量（规整后以标准下划线为准）。"""
    return len(STD_UNDERSCORE.findall(content or ""))
