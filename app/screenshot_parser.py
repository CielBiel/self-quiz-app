# -*- coding: utf-8 -*-
"""
答题截图专用解析器（雨课堂 / 同类答题 App 截图）。

与通用 ``parser``（面向 Word/Excel 纯文本卷库）不同，本模块面向手机答题截图：

- 输入为一张截图，先由 ``ocr_service`` 识别出带坐标的文字框；
- 图像层检测底部一排答案按钮（圆形 / 方形），用底色是否高亮（绿 / 蓝 / 橙 / 黄等彩色）
  判断被选中的选项；灰色按钮视为未选；
- 文本层按位置把行分为：题型标签、题干、选项；选项字母 OCR 常读不出来，
  因此按选项文字的垂直顺序分配 A / B / C / D；
- 干扰行（状态栏时间、App 标题、“已完成”横幅、页码 Pxx、分值）直接忽略；
- 解析不出有效题目时返回空列表，由导入层回退到通用规则解析器，不阻断其他文件。

题目字典结构与通用解析器一致：type / content / options[{label,text}] / answer / analysis。
"""
import re
import logging

from . import ocr_service

logger = logging.getLogger("screenshot_parser")

# 纯噪声行：时间、页码、分值、信号/网速等状态栏残留
RE_TIME = re.compile(r"^\d{1,2}\s*:\s*\d{2}$")
RE_PAGE = re.compile(r"^P?\s*\d{1,3}\s*$")
RE_SCORE = re.compile(r"^\d+\s*分$")
RE_TYPE_TAG = re.compile(r"(单选题?|多选题?|判断题?)")
RE_QNO_PREFIX = re.compile(r"^\d+\s*[.．、]\s*")
RE_SIGNAL = re.compile(r"(KB/s|KB|5G|4G|信号|电量|^\d{1,3}%?$)")
_JUDGE_TEXTS = {"正确", "错误", "对", "错", "√", "×", "是", "否"}
_RIGHT_MARKS = "✔✅✓√"
_WRONG_MARKS = "❎❌✘✗×"

_LETTERS = "ABCDEFGH"


def _is_noise(text: str) -> bool:
    t = text.strip()
    if not t:
        return True
    if t in ("雨课堂", "已完成", "未完成", "答题中", "提交"):
        return True
    if RE_TIME.match(t) or RE_SCORE.match(t):
        return True
    if RE_PAGE.match(t):
        return True
    if RE_SIGNAL.search(t):
        return True
    # 纯数字 / 纯符号 / 无中文的短行（状态栏残留）
    if not re.search(r"[一-鿿]", t):
        return True
    return False


def _clean_stem(text: str) -> str:
    """清洗题干：去开头题号、尾部孤立噪声字符与多余空白。"""
    t = RE_QNO_PREFIX.sub("", text).strip()
    # 去掉 OCR 在判断题干尾部误识出的孤立 “0” / 对勾叉号
    t = re.sub(r"[0✔✅✓√❎❌✘✗×]\s*$", "", t).strip()
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"[、，；：\s]+$", "", t).strip()
    return t


def _clean_option(text: str) -> str:
    t = "".join(ch for ch in text if ch not in (_RIGHT_MARKS + _WRONG_MARKS)).strip()
    t = RE_QNO_PREFIX.sub("", t).strip()
    return re.sub(r"\s+", " ", t).strip()


def _detect_buttons(image):
    """检测底部答案按钮行，返回 [{cx, highlighted}] 按 x 排序。

    按钮块位于图像下半部；块内底色饱和度高（彩色高亮）判为选中，灰色为未选。
    检测不到按钮时返回空列表。

    过滤规则（避免把题干卡片边框、手写笔画、正文文字误判成按钮）：
    - 贴左右边缘的细长竖条是卡片边框，不是按钮；
    - 块宽过窄（手写笔画/文字聚类）不是按钮；
    - 块内非白像素行跨度需接近块宽（近方形圆形按钮），细长竖条/散点笔画剔除。
    """
    import numpy as np
    arr = np.asarray(image.convert("RGB"))
    h, w, _ = arr.shape
    y0, y1 = int(h * 0.48), int(h * 0.90)
    band = arr[y0:y1]
    r = band[:, :, 0].astype(int)
    g = band[:, :, 1].astype(int)
    b = band[:, :, 2].astype(int)
    # 非白背景像素（按钮灰描边 / 灰填充 / 彩色填充都算）
    nonwhite = ((r < 235) | (g < 235) | (b < 235))
    cols = np.where(nonwhite.sum(axis=0) > 5)[0]
    if len(cols) == 0:
        return []

    # 列聚类成按钮块（间距 >30 视为两个按钮）
    groups, cur = [], [int(cols[0])]
    for c in cols[1:]:
        c = int(c)
        if c - cur[-1] <= 30:
            cur.append(c)
        else:
            groups.append(cur)
            cur = [c]
    groups.append(cur)

    buttons = []
    for grp in groups:
        x0, x1 = grp[0], grp[-1]
        wb = x1 - x0
        # 贴边缘细长竖条：卡片边框，不是按钮
        if (x0 < 0.05 * w or x1 > 0.95 * w) and wb < 0.08 * w:
            continue
        # 过窄块：手写笔画 / 正文文字聚类，不是按钮
        if wb < 0.05 * w:
            continue
        seg = nonwhite[:, x0:x1 + 1]
        # 块内非白像素的行跨度，需接近块宽（近方形圆形按钮）
        row_span = int((seg.sum(axis=1) > 0).sum())
        if row_span < 0.55 * wb:
            continue
        # 块内非白像素密度：真按钮（圆描边/填充）较满，手写文字/公式笔画稀疏
        dens = float(seg.sum() / (band.shape[0] * wb))
        if dens < 0.09:
            continue
        seg_r = band[:, x0:x1 + 1, 0].astype(int)
        seg_g = band[:, x0:x1 + 1, 1].astype(int)
        seg_b = band[:, x0:x1 + 1, 2].astype(int)
        seg_max = np.maximum(np.maximum(seg_r, seg_g), seg_b)
        seg_min = np.minimum(np.minimum(seg_r, seg_g), seg_b)
        seg_sat = seg_max - seg_min
        color_mask = seg_sat > 25
        color_ratio = float(color_mask.mean())
        # 灰色按钮几乎无彩色像素；彩色高亮按钮（绿/蓝/橙/黄）填充占比明显更高
        highlighted = color_ratio > 0.12
        if highlighted:
            cr, cg, cb = seg_r[color_mask], seg_g[color_mask], seg_b[color_mask]
            rgb = (round(cr.mean()), round(cg.mean()), round(cb.mean()))
        else:
            rgb = (round(seg_r.mean()), round(seg_g.mean()), round(seg_b.mean()))
        buttons.append({"cx": (x0 + x1) / 2, "highlighted": highlighted, "rgb": rgb})
    buttons.sort(key=lambda x: x["cx"])
    return buttons


def _type_from_tag(text: str) -> str:
    m = RE_TYPE_TAG.search(text)
    if not m:
        return "unknown"
    t = m.group(1)
    if "多选" in t:
        return "multi"
    if "判断" in t:
        return "judge"
    if "单选" in t:
        return "single"
    return "unknown"


def _judge_options(option_texts: list[str]) -> bool:
    """选项是否为“正确 / 错误”类判断题选项。"""
    norm = [t.replace(" ", "") for t in option_texts if t]
    if len(norm) < 2:
        return False
    return all(t in _JUDGE_TEXTS for t in norm) and any(t in ("正确", "对", "√", "是") for t in norm)


# 纯解答页特征：整页都是“答案/计算过程”，没有待作答的设问
RE_ANSWER_MARK = re.compile(r"^\s*(?:\d+[.．、]\s*)?答\s*[：:]")
RE_ANSWER_HINT = re.compile(r"(分级指标|Σ\s*\(qi|q_i/Q_i|临界量|重大危险源级别为|R\s*=|≥\s*1|≥1)")


def _is_answer_only(text: str) -> bool:
    """整段是解答页：无设问问号，且以答案标记或解答过程为主。"""
    if re.search(r"[？?]", text):
        return False
    if RE_ANSWER_MARK.search(text) or RE_ANSWER_HINT.search(text):
        return True
    return False


def _parse_block(block: list[dict], buttons: list[dict]) -> dict | None:
    """解析一个题块（标签行 + 题干/选项行）。"""
    tag_type = "unknown"
    stem_lines: list[dict] = []
    option_lines: list[dict] = []

    for box in block:
        text = box["text"]
        if _is_noise(text):
            continue
        if RE_TYPE_TAG.search(text):
            tag_type = _type_from_tag(text)
            continue
        stem_lines.append(box)

    # 选项行数优先取底部按钮个数；按钮缺失时整段留作题干，不硬切选项
    n_options = len(buttons) if buttons else 0

    # 末 N 个文字行作为选项，其余为题干
    if n_options and len(stem_lines) > n_options:
        option_lines = stem_lines[-n_options:]
        stem_boxes = stem_lines[:-n_options]
    else:
        # 无按钮布局：短行（选项）与长行（题干）难以可靠区分，整段留作题干，选项为空
        stem_boxes = stem_lines

    options: list[dict] = []
    for i, box in enumerate(option_lines):
        label = _LETTERS[i] if i < len(_LETTERS) else ""
        options.append({"label": label, "text": _clean_option(box["text"])})
    options = [o for o in options if o["text"]]

    stem_text = " ".join(b["text"] for b in stem_boxes)
    content = _clean_stem(stem_text)
    # 整图 OCR 文本（含被切到选项里的行），原样交给 AI 复核重判题型/拆分
    raw_text = " ".join(b["text"] for b in stem_lines)

    option_texts = [o["text"] for o in options]
    if _judge_options(option_texts):
        qtype = "judge"
    elif tag_type != "unknown":
        qtype = tag_type
    elif options:
        # 有按钮且切出了选项：兜底按单选，最终交 AI 复核纠正
        qtype = "single"
    else:
        # 无标签、无选项：计算题/问答/解答页，题型交 AI 复核，不默认成单选
        qtype = "unknown"

    # 答案：底部高亮按钮序号 → 选项字母
    answer = ""
    highlighted_idx = [i for i, bt in enumerate(buttons) if bt["highlighted"]]
    if qtype == "judge":
        # 第 1 个按钮=对，第 2 个=错
        for i in highlighted_idx:
            answer = "对" if i == 0 else "错"
            break
    elif highlighted_idx:
        letters = [_LETTERS[i] for i in highlighted_idx if i < len(_LETTERS)]
        letters = sorted(set(letters))
        answer = ",".join(letters)

    if not content:
        return None

    issue = "answer_only" if _is_answer_only(content) else ""

    return {
        "type": qtype,
        "content": content,
        "options": options,
        "answer": answer,
        "analysis": "",
        "raw_text": raw_text,
        "issue": issue,
    }


def parse_screenshot(image_path: str) -> tuple[list[dict], list[str]]:
    """解析答题截图，返回 (题目列表, 警告列表)。解析不出有效题目时题目列表为空。"""
    warnings: list[str] = []
    try:
        from PIL import Image
        image = Image.open(image_path)
        boxes = ocr_service.recognize_boxes(image_path)
    except Exception as exc:  # OCR / 图像异常：交回上层回退通用解析
        logger.warning("截图识别失败 %s：%s", image_path, exc)
        return [], [f"截图识别失败：{exc}"]

    if not boxes:
        return [], ["未识别到文字内容"]

    try:
        buttons = _detect_buttons(image)
    except Exception as exc:
        logger.warning("按钮检测失败 %s：%s", image_path, exc)
        buttons = []

    boxes.sort(key=lambda b: (b["cy"], b["cx"]))

    # 按题型标签切分题块；无标签时整块作为一题
    tag_idx = [i for i, b in enumerate(boxes) if RE_TYPE_TAG.search(b["text"]) and not _is_noise(b["text"])]
    blocks: list[list[dict]] = []
    if tag_idx:
        bounds = tag_idx + [len(boxes)]
        for k in range(len(tag_idx)):
            blocks.append(boxes[bounds[k]:bounds[k + 1]])
    else:
        blocks.append(boxes)

    items: list[dict] = []
    for block in blocks:
        try:
            item = _parse_block(block, buttons)
        except Exception as exc:
            logger.warning("题块解析失败：%s", exc)
            continue
        if item:
            items.append(item)

    return items, warnings
