# -*- coding: utf-8 -*-
"""
本地 OCR 服务（RapidOCR / onnxruntime，纯本地推理，不调用外部视觉大模型）。

- 懒加载：首次识别时才初始化引擎，未安装依赖时上层可降级。
- 提供两种输出：
  1. ``recognize_image`` / ``recognize_pil``：按阅读顺序整理成文本行列表（通用规则解析器使用）；
  2. ``recognize_boxes`` / ``recognize_boxes_pil``：保留每个文字框的坐标与置信度，
     供截图专用解析器按位置（题干 / 选项 / 底部答案按钮）分类使用。
- 任何异常都向上抛出，由导入层捕获并记入警告，不阻断其他文件导入。
"""
import logging
import threading

logger = logging.getLogger("ocr_service")

_engine = None
_lock = threading.Lock()


def _get_engine():
    """懒加载 RapidOCR 引擎（进程内单例）。"""
    global _engine
    if _engine is None:
        with _lock:
            if _engine is None:
                from rapidocr_onnxruntime import RapidOCR
                _engine = RapidOCR()
    return _engine


def _box_center(box):
    """四点框取中心坐标与高度。"""
    xs = [p[0] for p in box]
    ys = [p[1] for p in box]
    return sum(xs) / len(xs), sum(ys) / len(ys), max(ys) - min(ys)


def _to_boxes(results):
    """把 RapidOCR 原始结果整理为带坐标的字典列表。"""
    boxes = []
    for item in results or []:
        box, text, score = item[0], item[1], item[2]
        text = (text or "").strip()
        if not text:
            continue
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        cx, cy, h = _box_center(box)
        boxes.append({
            "text": text,
            "x": min(xs), "y": min(ys),
            "w": max(xs) - min(xs), "h": h,
            "cx": cx, "cy": cy, "score": float(score),
        })
    return boxes


def _group_lines(boxes, y_tol_ratio=0.6):
    """把检测框按纵坐标聚成文本行，行内按横坐标排序，返回纯文本行列表。"""
    if not boxes:
        return []
    avg_h = sum(b["h"] for b in boxes) / len(boxes) or 1.0
    tol = avg_h * y_tol_ratio

    boxes_sorted = sorted(boxes, key=lambda b: b["cy"])
    lines: list[list[dict]] = []
    for b in boxes_sorted:
        placed = False
        for line in lines:
            if abs(line[0]["cy"] - b["cy"]) <= tol:
                line.append(b)
                placed = True
                break
        if not placed:
            lines.append([b])

    out: list[str] = []
    for line in lines:
        line.sort(key=lambda b: b["cx"])
        out.append(" ".join(b["text"] for b in line))
    return out


def _run(engine, img):
    result, _ = engine(img)
    return result


def recognize_boxes(path: str) -> list[dict]:
    """识别图片，返回带坐标的文字框列表（不聚行）。"""
    return _to_boxes(_run(_get_engine(), path))


def recognize_boxes_pil(image) -> list[dict]:
    """识别 PIL.Image 对象（用于 PDF 扫描页渲染结果），返回带坐标文字框列表。"""
    import numpy as np
    return _to_boxes(_run(_get_engine(), np.array(image)))


def recognize_image(path: str) -> list[str]:
    """识别一张图片，返回按阅读顺序排列的文本行列表。

    :param path: 本地图片文件路径（JPG/PNG/WebP 等）
    :raises: OCR 依赖缺失或推理异常时向上抛出
    """
    return _group_lines(recognize_boxes(path))


def recognize_pil(image) -> list[str]:
    """识别 PIL.Image 对象，返回按阅读顺序排列的文本行列表。"""
    return _group_lines(recognize_boxes_pil(image))
