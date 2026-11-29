"""从用户提供的参考截图生成内置模板（assets/templates/*.png）。

参考截图是 1276x727 左右的 16:9 画面，先统一缩放到 1280x720 再按预设
区域裁剪。裁剪框已经内缩，避开用户手绘的红色标注线。

运行：.venv\\Scripts\\python.exe tools\\make_presets.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from nte_music.checkpoints import PRESETS  # noqa: E402
from nte_music.imgio import imread, imwrite  # noqa: E402

REF = ROOT / "docs" / "reference" / "行车状态参考"
OUT = ROOT / "assets" / "templates"
PREVIEW = ROOT / "docs" / "reference" / "_crops"

# 用哪张参考图：082307 这张同时有音乐条 + 仪表盘 + 安全提示 + 操作提示
SOURCE_GLOB = "*082307*"


def main() -> int:
    src = None
    for p in sorted(REF.glob("*.jpg")):
        if SOURCE_GLOB.strip("*") in p.name:
            src = imread(p)
            print("源图:", p.name, src.shape)
            break
    if src is None:
        raise SystemExit("没找到参考图")

    frame = cv2.resize(src, (1280, 720), interpolation=cv2.INTER_AREA)
    OUT.mkdir(parents=True, exist_ok=True)
    PREVIEW.mkdir(parents=True, exist_ok=True)

    for key, (x, y, w, h) in PRESETS.items():
        x0, y0 = int(x * 1280), int(y * 720)
        x1, y1 = int((x + w) * 1280), int((y + h) * 720)
        crop = frame[y0:y1, x0:x1].copy()
        out = OUT / f"{key}.png"
        imwrite(out, crop)
        imwrite(PREVIEW / f"preset_{key}.png", crop)
        print(f"{key:<10} {out.name}  {crop.shape[1]}x{crop.shape[0]}  @({x0},{y0})")

    # 一张带框的总览，方便人工确认区域对不对
    vis = frame.copy()
    for key, (x, y, w, h) in PRESETS.items():
        cv2.rectangle(
            vis,
            (int(x * 1280), int(y * 720)),
            (int((x + w) * 1280), int((y + h) * 720)),
            (0, 255, 0),
            2,
        )
        cv2.putText(vis, key, (int(x * 1280) + 4, int(y * 720) + 18),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
    imwrite(PREVIEW / "preset_overview.png", vis)
    print("overview ->", PREVIEW / "preset_overview.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
