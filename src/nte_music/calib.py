"""标定计算：把鼠标框选区域换成「模板图 + 归一化 ROI」。

单独抽出来是为了能脱离界面做单元测试——标定错一次，后面全错，
这段逻辑值得被测试覆盖。
"""

from __future__ import annotations

import numpy as np

DEFAULT_MARGIN = 0.12


def normalize_box(box: tuple[float, float, float, float], width: int, height: int):
    """把任意两个对角点整理成左上/右下，并裁到画面范围内。"""
    x0, y0, x1, y1 = box
    bx0, bx1 = sorted((float(x0), float(x1)))
    by0, by1 = sorted((float(y0), float(y1)))
    ix0 = max(0, min(int(round(bx0)), width))
    iy0 = max(0, min(int(round(by0)), height))
    ix1 = max(0, min(int(round(bx1)), width))
    iy1 = max(0, min(int(round(by1)), height))
    return ix0, iy0, ix1, iy1


def crop_and_roi(
    frame: np.ndarray,
    box: tuple[float, float, float, float],
    margin: float = DEFAULT_MARGIN,
    min_size: int = 8,
):
    """裁出模板，并算出在整帧里归一化的搜索区域。

    返回 (crop, roi_norm)；框太小或超出画面时返回 (None, None)。
    roi_norm = [x, y, w, h]，均为 0~1 的比例。
    """
    if frame is None or frame.size == 0:
        return None, None
    h, w = frame.shape[:2]
    x0, y0, x1, y1 = normalize_box(box, w, h)
    cw, ch = x1 - x0, y1 - y0
    if cw < min_size or ch < min_size:
        return None, None

    crop = frame[y0:y1, x0:x1].copy()

    # 搜索区域比模板略大一点，容忍画面轻微抖动 / UI 位移
    pad_x = cw * margin
    pad_y = ch * margin
    rx = max(0.0, (x0 - pad_x) / w)
    ry = max(0.0, (y0 - pad_y) / h)
    rw = min(1.0 - rx, (cw + pad_x * 2) / w)
    rh = min(1.0 - ry, (ch + pad_y * 2) / h)
    return crop, [round(rx, 5), round(ry, 5), round(rw, 5), round(rh, 5)]
