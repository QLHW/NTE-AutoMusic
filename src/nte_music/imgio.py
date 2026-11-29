"""OpenCV 的 imread/imwrite 不支持中文路径（Windows 下会静默失败），
统一用 imdecode/imencode + 文件读写绕过去。
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def imread(path: str | Path, gray: bool = False) -> np.ndarray | None:
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        if data.size == 0:
            return None
        flag = cv2.IMREAD_GRAYSCALE if gray else cv2.IMREAD_COLOR
        return cv2.imdecode(data, flag)
    except Exception:
        return None


def imwrite(path: str | Path, image: np.ndarray) -> bool:
    try:
        suffix = Path(path).suffix or ".png"
        ok, buf = cv2.imencode(suffix, image)
        if not ok:
            return False
        Path(path).write_bytes(buf.tobytes())
        return True
    except Exception:
        return False
