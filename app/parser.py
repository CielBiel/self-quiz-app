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

from .quiz_types import SUBJECTIVE_TYPES, OPTION_TYPES, OBJECTIVE_TYPES

# 题干：以“数字 + 点号/顿号”开头（group1=题号，group2=题干）
RE_QUESTION = re.compile(r"^(\d+)\s*[.．、]\s*(.+)$")
# 选项：以 A~H + 点/顿号 开头
RE_OPTION = re.compile(r"^([A-H])\s*[.、．]\s*(.+)$")
# 集中答案串片段：1.D / 2、AB / 3.对（题号 + 答案）
RE_NUM_ANSWER = re.compile(r"(\d+)\s*[.、．]\s*([A-Ha-h对错正确错误]+)")
# 客观题答案：【答案】后接字母或 对/错
RE_ANSWER = re.compile(r"^【答案】\s*(.+?)\s*$")
# 主观题答案标记行
RE_ESSAY_MARK = re.compile(r"^(参考答案|参考要点)\s*[：:]\s*$")
# 分节标题：一、二、三……
RE_SECTION = re.compile(r"^[一二三四五六七八九十]+、\s*(.+)$")
# 部分/项目标题：第一部分 … / 项目一 …（行内需含题型词才切题型）
RE_PART_TITLE = re.compile(r"^(?:第[一二三四五六七八九十0-9]+部分|项目[一二三四五六七八九十0-9]+)\b")
# 区间分组汇总串：1—5：D D D B（起号—止号：空格分隔的一串答案）
RE_RANGE_ANSWER = re.compile(r"(\d+)\s*[—–\-～~]\s*(\d+)\s*[：:]\s*([A-Ha-h对错正确错误\s√×✔✘✅❌✓]+)")
# 内嵌括号答案：（A）/（ABD）/（对）/（错）
RE_BRACKET = re.compile(r"（\s*([A-H]{1,4}|对|错|正确|错误)\s*）")
# 行内答案括号：（答案：B）/（答案：BD）/（答案：A、B）/（答案：√）/（答案：× 错误）
# 外层兼容全/半角括号与冒号；前缀必须带“答案”字样，与题干留空括号“（ ）”区分
# 多选字母支持顿号/逗号/空格分隔；对错标记可带“正确/错误”解释
RE_INLINE_ANSWER = re.compile(
    r"[（(]\s*(?:正确答案|【答案】|答案)\s*[：:]\s*"
    r"([A-Ha-h](?:\s*[、,，\s]\s*[A-Ha-h])*|[√✔✓✅×✘✗❌❎]\s*(?:正确|错误|对|错)?|正确|错误|对|错)"
    r"\s*[）)]"
)
# 裸题型标题：整行就是 单选 / 多选题 / 判断 ……
RE_PLAIN_TITLE = re.compile(r"^\s*(单选题?|多选题?|判断题?|简答题?|论述题?)\s*$")
# 题型标注行：33. (论述题, 30 分) / (单选题) 等，括号内标明题型
RE_TYPE_TAG = re.compile(r"[（(]\s*(单选题?|多选题?|判断题?|简答题?|论述题?)\s*[,，]?[^)）]*[)）]")
# 纯分节序号行：一 / 二 / 五，七（只有序号、不带标题文字）
RE_ORDINAL = re.compile(r"^[一二三四五六七八九十]+(?:[，,、][一二三四五六七八九十]+)*$")
# 题号 + 括号题型标签：1.(单选题, 2分) 题干… / 2.(多选题) 题干…
RE_NUM_TAG_Q = re.compile(r"^\d+\s*[.．]\s*[（(]\s*(单选题?|多选题?|判断题?|简答题?|论述题?)\s*[,，]?[^)）]*[)）]\s*(.+)$")
# 无题号括号题型标签 + 题干同段：(判断题, 1 分) 题干… / (单选题, 2 分) 题干…
RE_TAG_INLINE = re.compile(
    r"^\s*[（(]\s*(单选题?|多选题?|判断题?|简答题?|论述题?|填空题?|计算题?)\s*[,，]?[^)）]*[)）]\s*(.+)$"
)
# 客观题答案行：正确答案：C / 答案：AB / 【答案】对 / 答案：对
RE_ANSWER_ANY = re.compile(r"^(?:正确答案|答案|【答案】)\s*[：:]?\s*(.+?)\s*$")
# 前言 / 说明段开头（不是题目）
RE_PREFACE = re.compile(r"^(?:说明|备注|注|导语|前言|编者按|提示|附|速记)\s*[：:]")
# 题干以选项标号开头（选项没拆出来，串行进了题干）
RE_STEM_OPT_PREFIX = re.compile(r"^[A-H]\s*[.、．]\s*\S")

# 中文序号题干（论述卷库：一. / 二. / 三、 …）；答案段“第一，”为逗号，不会误匹配
RE_CN_QUESTION = re.compile(r"^([一二三四五六七八九十]+)[.．、]\s*(.+)$")
# 案例小标题：案例 1：… / 案例2：…（同一大题下的独立小题）
RE_CASE_TITLE = re.compile(r"^案例\s*\d+\s*[：:]\s*(.+)$")
# 答案分点开头：答：/ ①②③ / 1）等
_RE_ANSWER_ITEM = re.compile(r"^(?:答|解|参考答案|参考要点)\s*[：:]|[①②③④⑤⑥⑦⑧⑨⑩]|^\d+\s*[）.、]")
# 判断题干句尾对错标记（✔️ 含变体选择符 U+FE0F，一并兼容）
RE_JUDGE_RIGHT = re.compile(r"[✔✅✓√☑]\ufe0f?\s*$")
RE_JUDGE_WRONG = re.compile(r"[❎❌✘✗×✕]\s*$")
# 选项内出现的对错符号（兼容旧版 👌 与常见对勾/叉号）
_RIGHT_MARKS = ["👌", "✔", "✅", "✓", "√", "☑"]
_WRONG_MARKS = ["❎", "❌", "✘", "✗", "×", "✕"]


def _section_type(title: str) -> str:
    """根据分节标题文字判断题型。"""
    if "多项" in title or "多选" in title:
        return "multi"
    if "单项" in title or "单选" in title or "选择" in title:
        return "single"
    # 仅明确的「判断题」节判判断；“事故等级判断 / 案例判断”等主观语境不归判断
    if "判断题" in title or title.strip() == "判断":
        return "judge"
    if "判断" in title:
        return "essay"
    if "填空" in title:
        return "blank"
    if "计算" in title:
        return "calc"
    if "简答" in title or "问答" in title or "论述" in title:
        return "essay"
    return "unknown"


_OBJECTIVE_ANSWER_CHARS = set("ABCDEFGH对错正确错误√×✔✘✅❌✓")


def _looks_objective_answer(raw: str) -> bool:
    """答案是否为客观题答案（字母 A-H 或对错/对错符号）；纯文字答案归主观题。"""
    t = re.sub(r"[、,，\s]", "", (raw or "").strip())
    return bool(t) and all(ch in _OBJECTIVE_ANSWER_CHARS for ch in t)


def _infer_objective_type(raw: str) -> str:
    """按答案推断题型：对错符号/对错文字判判断，字母≥2 判多选，否则单选。"""
    t = (raw or "").strip()
    if _has_judge_mark(t):
        return "judge"
    letters = [ch for ch in t.upper() if ch in "ABCDEFGH"]
    return "multi" if len(letters) >= 2 else "single"


def _has_judge_mark(raw: str) -> bool:
    """答案是否为判断题标记（对错符号或对错词，可带括号解释）。

    长段文字答案（主观阐述）不算判断题标记，避免简答/案例答案里出现
    “正确/错误/对/错”字样时被误判成判断。
    """
    t = (raw or "").strip()
    if not t:
        return False
    head = re.sub(r"[（(].*?[）)]", "", t).strip()
    if len(head) > 4:
        return False
    return any(ch in t for ch in "√✔✓✅×✘✗❌❎") or any(
        w in t for w in ("对", "错", "正确", "错误")
    )


def _answer_letters(raw: str) -> str:
    """从多选答案串中提取 A-H 字母，去重升序、逗号拼接（过滤顿号/汉字/空格）。"""
    return ",".join(sorted({c for c in (raw or "").upper() if c in "ABCDEFGH"}))


# 判断题“对”一方的符号 / 文字取值
_JUDGE_RIGHT = {"对", "正确", "√", "✔", "✅", "✓", "T", "t", "是", "A", "a", "Y", "y"}
# 判断题“错”一方的符号 / 文字取值
_JUDGE_WRONG = {"错", "错误", "×", "✘", "✗", "❌", "❎", "F", "f", "否", "B", "b", "N", "n"}


def _split_judge(text: str):
    """拆分判断题答案：返回 (对/错, 括号解释)。

    兼容 `×（解释…）`、`√`、`对`、`错误` 等写法；括号内解释剥离到 note，
    答案只保留“对/错”。无法识别时答案原样返回、note 为空。
    """
    t = (text or "").strip()
    note = ""
    m = re.search(r"[（(](.+?)[）)]", t)
    if m:
        note = m.group(1).strip()
    head = re.sub(r"[（(].*?[）)]", "", t).strip()
    if head in _JUDGE_RIGHT:
        return "对", note
    if head in _JUDGE_WRONG:
        return "错", note
    if head and head[0] in "√✔✓✅":
        return "对", note
    if head and head[0] in "×✘✗❌❎":
        return "错", note
    return t, note


def _normalize_judge(text: str) -> str:
    """判断题答案归一为 对 / 错（仅答案部分，括号解释丢弃在本包装内）。"""
    return _split_judge(text)[0]


def _extract_judge_mark(text: str):
    """提取判断题干句尾的对错标记。
    返回 (对/错/None, 去掉标记后的题干)；无标记时答案为 None。
    """
    t = text.rstrip()
    if RE_JUDGE_WRONG.search(t):
        return "错", RE_JUDGE_WRONG.sub("", t).strip()
    if RE_JUDGE_RIGHT.search(t):
        return "对", RE_JUDGE_RIGHT.sub("", t).strip()
    return None, text


# 主观题答案起始标记：题干与答案挤在同一段时，从这些标记处分界；
# 独立成段的「参考答案：」由正文收集分支处理，不在此处切分。
_RE_ESSAY_MARK_INLINE = re.compile(
    r"(【开放性题目|教材原文依据|参考思路|参考答案|参考要点)"
)


def _split_essay_stem(text: str):
    """拆分简答/论述题干与参考答案段。

    按答案标记分界：只有当题干同段内嵌了「【开放性题目…】/教材原文依据/
    参考思路/参考答案/参考要点」时，才从标记处把答案段切出；
    否则整段保留为题干，不再按问号/句号把题干后半句（多句长题干、
    “请结合…”祈使补语）误切进答案侧。
    返回 (题干, 答案段)；无答案段时答案为空串。
    """
    t = (text or "").strip()
    m = _RE_ESSAY_MARK_INLINE.search(t)
    if m:
        return t[:m.start()].strip(" ，、"), t[m.start():].strip()
    return t, ""


def _apply_bracket_answer(q: Dict, stem_raw: str) -> str:
    """客观题题干内嵌括号 / 行内答案回填到题目，返回清洗后的题干。

    与编号题干分支同一口径：优先「（答案：X）」，回退裸括号「（A）」；
    判断题括号答案归一为对/错，多选字母升序逗号拼接，单选取大写字母。
    """
    raw_inline, stem_inline = _extract_inline_answer(stem_raw)
    if raw_inline:
        raw, stem = raw_inline, stem_inline
    else:
        raw, stem = _extract_bracket(stem_raw)
    if raw:
        if q["type"] == "judge":
            if not q["answer"]:
                ans, note = _split_judge(raw)
                q["answer"] = ans
                if note:
                    q["analysis"] = note
        elif q["type"] == "multi":
            q["answer"] = _answer_letters(raw)
        else:
            q["answer"] = raw.strip().upper()
        q["_answered"] = True
    return stem


def _extract_bracket(text: str):
    """提取题干内嵌括号答案：（D）/（BD）/（对）。

    返回 (答案原文, 去掉括号后的题干)；无括号答案时为 (None, 原文)。
    """
    m = RE_BRACKET.search(text)
    if not m:
        return None, text
    # 剥出括号内的答案字母/对错，但保留空括号“（ ）”在原题干位置——
    # 括号常是连接上下文的载体，整段删掉会让题干残缺（如“…称为（ ）”“（ ）表示了…”）。
    stem = RE_BRACKET.sub("（ ）", text).strip()
    return m.group(1), stem


def _extract_inline_answer(text: str):
    """提取题干行内答案括号：（答案：B）/（答案：BD）/（答案：√）。

    返回 (答案原文, 整段标记移除后的题干)；无匹配或答案为空时 (None, 原文)。
    答案标记是独立于题干留空括号“（ ）”的信息，整段移除、不回填空括号。
    """
    m = RE_INLINE_ANSWER.search(text)
    if not m or not m.group(1).strip():
        return None, text
    raw = m.group(1).strip()
    stem = RE_INLINE_ANSWER.sub("", text).strip()
    return raw, stem


def _strip_marks(text: str) -> str:
    """去掉选项文字里夹带的对错符号。"""
    return "".join(ch for ch in text if ch not in "".join(_RIGHT_MARKS + _WRONG_MARKS)).strip()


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
    # 括号答案剥离后留下的悬空空格与重复标点
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\s+([、，。；：！？])", r"\1", t)
    t = re.sub(r"[？?]。", "？", t)
    t = re.sub(r"。。+", "。", t)
    t = re.sub(r"[、，；：]\s*$", "", t).strip()
    # 剥掉括号答案后残留的悬空左括号（如“…称为（”）；配对完整的“（ ）”保留
    if t.count("（") > t.count("）") and t.endswith("（"):
        t = t[:-1].strip()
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
    answer_key: Dict[int, str] = {}   # 文末集中答案串：题号 -> 答案原文（优先级最高）
    in_answer_block = False            # 已进入“参考答案”集中答案块

    def close_current():
        nonlocal current
        if current is not None:
            # 判断题：题干句尾标记已填答案时保留；否则用选项标号回填（A→对，B→错）
            if current["type"] == "judge" and not current["answer"] and current.get("_correct_label"):
                current["answer"] = "对" if current["_correct_label"] == "A" else "错"
            items.append(current)
        current = None

    def new_question(qtype, content):
        """新建题目字典，并对判断题提取题干句尾对错标记；主观题拆分题干与答案段。"""
        q = {"type": qtype, "content": content, "options": [], "answer": "",
             "analysis": "", "_in_answer": False, "_answered": False}
        if qtype == "judge":
            mark, stem = _extract_judge_mark(q["content"])
            q["content"] = stem
            if mark:
                q["answer"] = mark
        elif qtype in SUBJECTIVE_TYPES:
            stem, ans = _split_essay_stem(q["content"])
            q["content"] = stem
            if ans:
                q["answer"] = ans
        return q

    while i < n:
        line = ps[i].strip()
        i += 1
        if not line:
            continue

        # 1) 分节标题 → 关闭上一题并切换题型；标题本身不建题
        m_sec = RE_SECTION.match(line)
        if m_sec:
            close_current()
            sec_type = _section_type(m_sec.group(1))
            if sec_type != "unknown":
                qtype = sec_type
            in_answer_block = False
            continue
        # 1.1) 部分/项目标题：新章节开始，退出答案块；行内含题型词时按词切题型
        m_part = RE_PART_TITLE.match(line)
        if m_part:
            in_answer_block = False
            if _section_type(line) != "unknown":
                qtype = _section_type(line)
            continue

        # 2) 裸题型标题 → 切换题型（格式二首行）
        if RE_PLAIN_TITLE.match(line):
            qtype = _section_type(line)
            continue

        # 2.5) 题号 + 括号题型标签的题干行：1.(单选题, 2分) 题干…
        #      保留题干（旧逻辑会把整行连同题干一起丢弃），按括号内文字定题型
        m_numtag = RE_NUM_TAG_Q.match(line)
        if m_numtag:
            close_current()
            qtype = _section_type(m_numtag.group(1))
            current = new_question(qtype, _clean_content(m_numtag.group(2)))
            continue

        # 2.5.0) 无题号括号题型标签 + 题干同段：(判断题, 1 分) 题干…
        m_tag_inline = RE_TAG_INLINE.match(line)
        if m_tag_inline:
            close_current()
            qtype = _section_type(m_tag_inline.group(1))
            current = new_question(qtype, _clean_content(m_tag_inline.group(2)))
            if current["type"] in OPTION_TYPES:
                stem = _apply_bracket_answer(current, m_tag_inline.group(2))
                current["content"] = _clean_content(stem)
            continue

        # 2.5.1) 仅括号题型标签（无题号、无题干）：切题型后跳过
        m_tag = RE_TYPE_TAG.search(line)
        if m_tag and not RE_QUESTION.match(line) and not RE_TAG_INLINE.match(line):
            close_current()
            qtype = _section_type(m_tag.group(1))
            continue

        # 2.6) 纯分节序号行（一 / 二 / 五，七）→ 噪声，跳过
        if RE_ORDINAL.match(line):
            continue

        # 2.7) 前言 / 说明段（说明：… 备注：…）→ 不是题目，跳过
        if RE_PREFACE.match(line):
            continue

        # 3) 主观题答案标记行：后续段落并入参考答案
        if RE_ESSAY_MARK.match(line) and current is not None and current["type"] in SUBJECTIVE_TYPES:
            current["_in_answer"] = True
            continue

        # 3.5) “参考答案/答案速查”独立标题行：客观题卷库进入文末集中答案块，
        #      后续片段按题号回填答案（优先级高于题干括号与选项 √）。
        if line in ("参考答案", "参考要点", "答案速查", "答案速查表") or RE_ESSAY_MARK.match(line):
            close_current()
            in_answer_block = True
            continue

        # 3.6) 文末集中答案串：一行内含 ≥2 个“题号+答案”片段，或区间分组串（1—5：D D D…）。
        #      解析片段存入 answer_key，该行本身不作为题目。
        num_answers = RE_NUM_ANSWER.findall(line)
        range_answers = RE_RANGE_ANSWER.findall(line)
        if in_answer_block or range_answers or len(num_answers) >= 2:
            for start, _end, letters in range_answers:
                for idx, lt in enumerate(letters.split()):
                    answer_key[int(start) + idx] = lt
            for num, raw in num_answers:
                answer_key[int(num)] = raw
            in_answer_block = True
            continue

        # 4) 选项行（客观题收集；题型未定的题目也先收下，避免选项被漏）
        m_opt = RE_OPTION.match(line)
        if m_opt and current is not None and current["type"] not in SUBJECTIVE_TYPES:
            # 判断题也收下 A/B 选项（如 A．正确 / B．错误）保留源文件信息；
            # 作答仍以后端归一的「对/错」为准，前端判断题不渲染字母选项。
            label = m_opt.group(1)
            text = _strip_marks(m_opt.group(2))
            is_correct = any(m in m_opt.group(2) for m in _RIGHT_MARKS)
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

        # 4.5) 案例小标题（案例 1：…）→ 关闭上一题新建，标题作为题干开头；
        #      紧随的设问段先补进题干，遇到答案分点再转入参考答案
        m_case = RE_CASE_TITLE.match(line)
        if m_case:
            close_current()
            pending_split = False
            current = new_question(qtype, _clean_content(m_case.group(1)))
            current["_stem_pending"] = True
            continue

        # 5) 编号题干 → 关闭上一题新建；主观题下的编号段是答案分点，归入参考答案。
        #    简答题干以问号结尾，据此与答案分点（编号+冒号/陈述）区分。
        m_q = RE_QUESTION.match(line)
        if m_q:
            looks_like_stem = bool(re.search(r"[？?]", line))
            # 主观题下的编号段：尚未收到答案且不像设问题干时，视为答案分点并入；
            # 已收到答案后再遇编号行，说明是新题，走下面的关闭新建流程。
            if (current is not None and current["type"] in SUBJECTIVE_TYPES
                    and not current.get("_answered") and not looks_like_stem):
                seg = re.sub(r"^\d+\s*[.．、]\s*", "", line).strip()
                if not _is_noise_line(seg):
                    current["answer"] = (current["answer"] + "\n" + seg).strip()
                continue
            close_current()
            pending_split = False
            qnum = int(m_q.group(1))
            # 优先识别行内答案括号（答案：X）；识别不到再回退裸括号（A）
            raw_inline, stem_inline = _extract_inline_answer(m_q.group(2))
            if raw_inline:
                raw_bracket, stem = raw_inline, stem_inline
            else:
                raw_bracket, stem = _extract_bracket(m_q.group(2))
            current = new_question(qtype, _clean_content(stem))
            current["_num"] = qnum
            # 内嵌括号答案兜底（文末集中答案串在收尾时覆盖）
            if raw_bracket:
                if current["type"] == "judge":
                    if not current["answer"]:
                        ans, note = _split_judge(raw_bracket)
                        current["answer"] = ans
                        if note:
                            current["analysis"] = note
                elif current["type"] == "multi":
                    current["answer"] = _answer_letters(raw_bracket)
                else:
                    current["answer"] = raw_bracket.upper()
                current["_answered"] = True
            continue

        # 5.6) 中文序号题干（论述卷库：一. / 二. …）→ 主观题下收束上一题并新建
        m_cn = RE_CN_QUESTION.match(line)
        if m_cn and (current is None or current["type"] in SUBJECTIVE_TYPES):
            close_current()
            pending_split = False
            current = new_question(qtype, _clean_content(m_cn.group(2)))
            continue

        # 6) 旧格式独立答案行（正确答案：/ 答案：/ 【答案】）
        m_ans = RE_ANSWER_ANY.match(line)
        if m_ans and current is not None:
            raw = m_ans.group(1)
            # 串行块的答案实际属于拆分前的第一题，回填到前一题
            target = items[-1] if pending_split else current
            pending_split = False
            # 主观题答案不做客观/judge 推断，落到下面主观题答案分支收集
            if target["type"] not in SUBJECTIVE_TYPES:
                # 判断题答案：对错符号/对错词（可带括号解释），优先识别
                if _has_judge_mark(raw):
                    if target["type"] == "unknown":
                        target["type"] = "judge"
                    ans, note = _split_judge(raw)
                    target["answer"] = ans
                    if note:
                        target["analysis"] = (target.get("analysis", "") + "\n" + note).strip()
                    target["_answered"] = True
                    continue
                # 字母客观答案（字母/对错符号）；纯文字答案留给主观题答案分支
                if _looks_objective_answer(raw):
                    # 题型未定（unknown）时，按客观答案反推单选/多选
                    if target["type"] == "unknown":
                        target["type"] = _infer_objective_type(raw)
                    if target["type"] == "multi":
                        # 多选答案如 ACD → 拆成字母列表，入库时用逗号分隔；字母统一大写
                        target["answer"] = _answer_letters(raw)
                    else:
                        target["answer"] = raw.strip().upper()
                    target["_answered"] = True
                    continue

        # 7) 主观题答案正文：题干之后的普通段落一律归入参考答案
        #    （兼容有「参考答案：」标记和无标记两种卷库；主观题没有选项，题干段后即答案段）
        if current is not None and current["type"] in SUBJECTIVE_TYPES:
            seg = re.sub(r"^(?:【答案】|正确答案|答案)\s*[：:]?\s*", "", line).strip()
            seg = re.sub(r"^(答|解|参考答案|参考要点)\s*[：:]\s*", "", seg).strip()
            # 去掉答案尾部孤立的作答次数噪声，如「……要求。4次」
            seg = re.sub(r"[。！？!?]\s*\d+\s*次\s*$", "。", seg).strip()
            # 案例题标题后的设问段：尚未出现答案分点前，先补进题干
            if current.get("_stem_pending") and not _RE_ANSWER_ITEM.match(line):
                if not _is_noise_line(seg):
                    current["content"] = (current["content"] + " " + seg).strip()
                current["_stem_pending"] = False
                continue
            if not _is_noise_line(seg):
                current["answer"] = (current["answer"] + "\n" + seg).strip()
                current["_answered"] = True
            continue

        # 8) 无编号题干段（格式二）：优先行内答案括号（答案：X），再回退裸括号（A）
        inline_ans, stem_inline = _extract_inline_answer(line)
        if inline_ans:
            raw_ans = inline_ans
            stem = stem_inline
            mbr = True
        else:
            mbr = RE_BRACKET.search(line)
            stem = RE_BRACKET.sub("（ ）", line).strip()
        stem = re.sub(r"\s{2,}", " ", stem)

        if current is not None and not current.get("_has_options"):
            if current["type"] in SUBJECTIVE_TYPES:
                # 主观题续段属参考答案，不拼进题干
                current["answer"] = (current["answer"] + "\n" + stem).strip()
                current["_answered"] = True
            else:
                # 上一题还没收过选项 → 本段是题干续段（多选跨两段），拼接
                current["content"] = (current["content"] + " " + stem).strip()
        else:
            close_current()
            pending_split = False
            current = new_question(qtype, stem)

        if inline_ans:
            raw_ans = inline_ans
        elif mbr:
            raw_ans = mbr.group(1)
        else:
            raw_ans = None
        if raw_ans:
            if current["type"] == "judge":
                # 题干句尾标记已填答案时不被括号答案覆盖
                if not current["answer"]:
                    ans, note = _split_judge(raw_ans)
                    current["answer"] = ans
                    if note:
                        current["analysis"] = note
            elif current["type"] == "multi":
                current["answer"] = _answer_letters(raw_ans)
            else:
                current["answer"] = raw_ans.strip().upper()
        continue

    close_current()

    # ---- 文末集中答案串按题号回填（优先级最高，覆盖题干括号与选项 √）----
    def _apply_answer(it: Dict, raw: str):
        if it["type"] == "judge":
            it["answer"] = _normalize_judge(raw)
        elif it["type"] == "multi":
            it["answer"] = _answer_letters(raw)
        else:
            it["answer"] = raw.upper()

    for it in items:
        num = it.get("_num")
        # 汇总串只兜底正文缺失的答案，不覆盖正文已带的答案（避免跨项目题号串号）
        if num is not None and num in answer_key and not it["answer"]:
            _apply_answer(it, answer_key[num])

    # 题型推断：仍为 unknown 但已收下选项的客观题，按答案字母个数判定单选/多选
    for it in items:
        if it["type"] == "unknown" and it["options"]:
            letters = [a for a in (it["answer"] or "").upper() if a in "ABCDEFGH"]
            it["type"] = "multi" if len(letters) >= 2 else "single"
        # √ 选项兜底：客观题仍无答案时，用带对勾的选项标号回填
        if it["type"] in OPTION_TYPES and not it["answer"] and it.get("_correct_label"):
            it["answer"] = it["_correct_label"]

    # 剔除文档标题 / 前言残题：题型未定、无答案、无选项、且不含问号设问
    items = [
        it for it in items
        if not (
            it["type"] == "unknown"
            and not it["answer"]
            and not it["options"]
            and not re.search(r"[？?]", it["content"])
        )
    ]

    # ---- 解析后校验，收集警告 ----
    for idx, it in enumerate(items, start=1):
        if it["type"] in OPTION_TYPES and len(it["options"]) > 4:
            warnings.append(f"第{idx}题选项超过4个（{len(it['options'])}），源文件可能混入两题：{it['content'][:20]}…")
        if it["type"] in OBJECTIVE_TYPES and not it["answer"]:
            warnings.append(f"第{idx}题缺少答案：{it['content'][:20]}…")
        if not it["content"]:
            warnings.append(f"第{idx}题题干为空")

    # 清理内部临时字段
    for it in items:
        it.pop("_in_answer", None)
        it.pop("_correct_label", None)
        it.pop("_has_options", None)
        it.pop("_num", None)
        it.pop("_answered", None)
        it.pop("_stem_pending", None)

    return items, warnings
