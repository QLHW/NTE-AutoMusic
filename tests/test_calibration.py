"""标定链路测试：框选 → 模板 + ROI → 落盘（中文路径）→ 重新加载 → 命中。

这条链路之前只有手工点界面才能验证，一旦写文件失败会静默不生效，
所以单独测一遍。
运行：.venv\\Scripts\\python.exe tests\\test_calibration.py
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from nte_music.calib import crop_and_roi, normalize_box  # noqa: E402
from nte_music.config import Config, DEFAULTS  # noqa: E402
from nte_music.detector import DashboardDetector  # noqa: E402
from nte_music.imgio import imwrite  # noqa: E402
from nte_music.paths import resolve_template, templates_dir  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))


def make_scene(w: int = 1280, h: int = 720, with_gauge: bool = True) -> np.ndarray:
    rng = np.random.default_rng(7)
    img = rng.integers(10, 60, size=(h, w, 3), dtype=np.uint8)
    if not with_gauge:
        return img

    x0, y0, x1, y1 = 720, 380, 1120, 700
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    r = min(x1 - x0, y1 - y0) // 2 - 6
    cv2.circle(img, (cx, cy), r, (40, 20, 10), -1)
    cv2.circle(img, (cx, cy), r, (255, 200, 90), 4)
    for i in range(11):
        ang = math.radians(210 + i * 24)
        cv2.line(
            img,
            (int(cx + math.cos(ang) * r * 0.7), int(cy + math.sin(ang) * r * 0.7)),
            (int(cx + math.cos(ang) * r * 0.86), int(cy + math.sin(ang) * r * 0.86)),
            (255, 216, 127),
            3,
        )
    ang = math.radians(210 + 6.5 * 24)
    cv2.line(img, (cx, cy), (int(cx + math.cos(ang) * r * 0.6), int(cy + math.sin(ang) * r * 0.6)), (107, 107, 255), 5)
    cv2.putText(img, "88", (cx - 40, cy + 60), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (255, 255, 255), 4)
    cv2.putText(img, "km/h", (cx - 34, cy + 95), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 216, 127), 2)
    return img


def test_geometry() -> None:
    print("\n--- 1. 框选几何 ---")
    check("反向框选自动纠正", normalize_box((100, 80, 20, 10), 500, 400) == (20, 10, 100, 80))
    check("越界坐标被裁剪", normalize_box((-50, -50, 9999, 9999), 500, 400) == (0, 0, 500, 400))

    frame = np.zeros((720, 1280, 3), np.uint8)
    crop, roi = crop_and_roi(frame, (720, 380, 1120, 700))
    check("模板尺寸正确", crop is not None and crop.shape == (320, 400, 3), str(None if crop is None else crop.shape))
    check("ROI 在 0~1 之间", all(0.0 <= v <= 1.0 for v in roi), str(roi))
    expect_x = (720 - 400 * 0.12) / 1280
    check("ROI 向外扩了 12%", abs(roi[0] - expect_x) < 1e-3, f"{roi[0]:.4f} vs {expect_x:.4f}")

    tiny, _ = crop_and_roi(frame, (10, 10, 14, 14))
    check("过小的框被拒绝", tiny is None)


def test_calibration_roundtrip() -> None:
    print("\n--- 2. 标定 → 落盘 → 重载 → 命中 ---")
    frame = make_scene(with_gauge=True)
    blank = make_scene(with_gauge=False)

    crop, roi = crop_and_roi(frame, (720, 380, 1120, 700))
    check("裁出仪表盘模板", crop is not None and crop.size > 0, str(None if crop is None else crop.shape))

    out = templates_dir() / "dashboard.png"
    ok = imwrite(out, crop)
    check("模板写入中文路径成功", ok and out.exists(), str(out))

    try:
        resolved = resolve_template("dashboard.png")
        check("resolve_template 指向用户模板", resolved == out, f"{resolved}")

        det = DashboardDetector(
            "dashboard.png", None, roi, threshold=0.72,
            scale_min=0.95, scale_max=1.05, scale_steps=3, work_width=1280,
            template_width=frame.shape[1],
        )
        check("检测器载入模板", det.load(), det.load_error)

        hit = det.detect(frame)
        check("开车帧命中", hit.ok and hit.score >= 0.90, f"score={hit.score:.3f}")

        miss = det.detect(blank)
        check("空场景不命中", (not miss.ok) and miss.score < 0.60, f"score={miss.score:.3f}")

        # 分辨率变化：按宽度归一化后应仍然命中
        small = cv2.resize(frame, (960, 540), interpolation=cv2.INTER_AREA)
        hit2 = det.detect(small)
        check("降分辨率仍能命中", hit2.ok, f"score={hit2.score:.3f}")

        # 阈值可调：抬高到得分之上应判为未命中，调回后重新命中
        base_score = hit.score
        det.threshold = base_score + 0.01
        check("阈值高于得分时不再命中", not det.detect(frame).ok)
        det.threshold = max(0.0, base_score - 0.05)
        check("阈值调回后重新命中", det.detect(frame).ok)
    finally:
        out.unlink(missing_ok=True)


def test_config_roundtrip() -> None:
    print("\n--- 3. 配置持久化 ---")
    import tempfile

    tmp = Path(tempfile.mkdtemp()) / "config.json"
    cfg = Config(path=tmp)
    cfg["threshold"] = 0.66
    for cp in cfg["checkpoints"]:  # threshold 是仪表盘检查点的别名，两边要一起改
        if cp.get("key") == "dashboard":
            cp["threshold"] = 0.66
    cfg["roi"] = [0.1, 0.2, 0.3, 0.4]
    cfg["hidden"] = ["a.mp3"]
    cfg["require_foreground"] = False
    cfg.save()
    check("配置文件已写出", tmp.exists())

    cfg2 = Config(path=tmp).load()
    check("阈值回读", abs(cfg2["threshold"] - 0.66) < 1e-6, str(cfg2["threshold"]))
    check("ROI 回读", cfg2["roi"] == [0.1, 0.2, 0.3, 0.4], str(cfg2["roi"]))
    check("隐藏列表回读", cfg2["hidden"] == ["a.mp3"], str(cfg2["hidden"]))
    check("前台开关回读", cfg2["require_foreground"] is False)
    missing = set(DEFAULTS) - set(cfg2.as_dict())
    check("默认键齐全", not missing, str(sorted(missing)))


def main() -> int:
    test_geometry()
    test_calibration_roundtrip()
    test_config_roundtrip()
    fails = [r for r in RESULTS if not r[1]]
    print("\n" + "=" * 52)
    print(f"合计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(fails)}，失败 {len(fails)}")
    for name, _ok, detail in fails:
        print(f"  X {name} {detail}")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
