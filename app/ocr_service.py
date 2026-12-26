# -*- coding: utf-8 -*-
"""
本地 OCR 服务（RapidOCR / onnxruntime，纯本地推理，不调用外部视觉大模型）。

- 懒加载：首次识别时才初始化引擎，未安装依赖时上层可降级。
- 输出按阅读顺序（从上到下、同行从左到右）整理成文本行，交给通用规则解析器。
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


def _group_lines(results, y_tol_ratio=0.6):
    """把检测框按纵坐标聚成文本行，行内按横坐标排序。"""
    boxes = []
    for item in results or []:
        box, text, score = item[0], item[1], item[2]
        text = (text or "").strip()
        if not text:
            continue
        cx, cy, h = _box_center(box)
        boxes.append((cy, cx, h, text))
    if not boxes:
        return []

    boxes.sort(key=lambda b: b[0])
    avg_h = sum(b[2] for b in boxes) / len(boxes) or 1.0
    tol = avg_h * y_tol_ratio

    lines: list[list[tuple]] = []
    for b in boxes:
        cy, cx, h, text = b
        placed = False
        for line in lines:
            if abs(line[0][0] - cy) <= tol:
                line.append(b)
                placed = True
                break
        if not placed:
            lines.append([b])

    out: list[str] = []
    for line in lines:
        line.sort(key=lambda b: b[1])
        out.append(" ".join(b[3] for b in line))
    return out


def _run(engine, img):
    result, _ = engine(img)
    return _group_lines(result)


def recognize_image(path: str) -> list[str]:
    """识别一张图片，返回按阅读顺序排列的文本行列表。

    :param path: 本地图片文件路径（JPG/PNG/WebP 等）
    :raises: OCR 依赖缺失或推理异常时向上抛出
    """
    return _run(_get_engine(), path)


def recognize_pil(image) -> list[str]:
    """识别 PIL.Image 对象（用于 PDF 扫描页渲染结果），返回文本行列表。"""
    import numpy as np
    return _run(_get_engine(), np.array(image))
