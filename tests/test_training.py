"""训练模块测试：采集目录、评分统计、阈值推荐、中值合成模板。

用合成图（随机背景 + 固定“提示面板”）来验证逻辑，不依赖真实游戏画面。
运行：.venv\\Scripts\\python.exe tests\\test_training.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from nte_music.checkpoints import MultiDetector  # noqa: E402
from nte_music.imgio import imwrite  # noqa: E402
from nte_music.training import TrainingStore, evaluate, synthesize_template  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

W, H = 960, 540
BOX = (0.80, 0.40, 0.17, 0.30)  # 提示面板所在区域（归一化）


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))


def make_panel(rng, w=140, h=150) -> np.ndarray:
    panel = np.zeros((h, w, 3), np.uint8)
    for i in range(5):
        y = 14 + i * 26
        cv2.putText(panel, f"KEY{i}", (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (240, 240, 240), 1)
        cv2.circle(panel, (w - 24, y - 4), 9, (60, 60, 60), -1)
        cv2.putText(panel, str(i), (w - 27, y), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)
    return panel


def make_frame(with_panel: bool, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 80, size=(H, W, 3), dtype=np.uint8)
    if not with_panel:
        return img
    x, y, w, h = BOX
    x0, y0 = int(x * W), int(y * H)
    panel = make_panel(rng)
    ph, pw = panel.shape[:2]
    img[y0:y0 + ph, x0:x0 + pw] = panel
    return img


def main() -> int:
    tmp = Path(tempfile.mkdtemp())
    store = TrainingStore(root=tmp / "training")

    # 采集：正样本 8 张、负样本 8 张
    for i in range(8):
        store.save_frame(make_frame(True, 100 + i), "in_car")
        store.save_frame(make_frame(False, 200 + i), "out_car")
    counts = store.counts()
    check("采集样本落盘", counts["in_car"] == 8 and counts["out_car"] == 8, str(counts))

    # 用第一张正样本的面板当模板，ROI 就是 BOX（稍微放宽）
    x, y, w, h = BOX
    x0, y0 = int(x * W), int(y * H)
    tpl = imread_first(store.list("in_car"))
    panel_tpl = tpl[y0:y0 + 150, x0:x0 + 140].copy()
    tpl_path = tmp / "hints.png"
    imwrite(tpl_path, panel_tpl)

    detector = MultiDetector(
        [{
            "key": "hints", "name": "操作提示", "template": str(tpl_path),
            "threshold": 0.55, "weight": 3.0, "enabled": True,
            "roi": [x - 0.03, y - 0.05, w + 0.06, h + 0.10],
            "mode": "gray",
        }],
        required_weight=2.0, work_width=960, template_width=W, hints_override=True,
    )
    check("检测器就绪", detector.ready, str(detector.missing))

    ev = evaluate(store, detector)
    check("评估覆盖全部样本", len(ev.samples) == 16, str(len(ev.samples)))
    check("正样本全部命中", ev.hit_pos == 8, f"{ev.hit_pos}/8")
    check("负样本没有误判", ev.hit_neg == 0, f"{ev.hit_neg}/8")
    check("准确率 100%", abs(ev.accuracy - 1.0) < 1e-9, f"{ev.accuracy:.2%}")

    st = ev.stats[0] if ev.stats else None
    check("给出阈值建议", st is not None, str(st))
    if st:
        check("推荐阈值在合理区间", 0.30 <= st.recommended <= 0.95, f"{st.recommended:.2f}")
        check("推荐阈值下命中率 100%", st.tpr >= 0.99, f"{st.tpr:.0%}")
        check("推荐阈值下误报 0", st.fpr <= 0.01, f"{st.fpr:.0%}")

    text = ev.text()
    check("报告含样本统计", "在车上 8 张" in text and "不在车上 8 张" in text)

    # 中值合成：正样本里背景各不相同，合出来的模板应当更接近面板、而不是某张背景
    merged = synthesize_template(store.list("in_car"), list(BOX))
    check("合成模板成功", merged is not None, "" if merged is None else str(merged.shape))
    if merged is not None:
        gray_m = cv2.cvtColor(merged, cv2.COLOR_BGR2GRAY)
        check("合成结果保留文字（有亮像素）", float((gray_m > 200).mean()) > 0.01,
              f"{float((gray_m > 200).mean()):.3f}")
        check("合成结果背景被压平", float(gray_m.std()) > 1.0, f"std={float(gray_m.std()):.1f}")

    # 空样本
    empty = TrainingStore(root=tmp / "empty")
    ev2 = evaluate(empty, detector)
    check("空样本不崩", ev2.total_pos == 0 and "还没有样本" in ev2.text())

    fails = [r for r in RESULTS if not r[1]]
    print("\n" + "=" * 52)
    print(f"合计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(fails)}，失败 {len(fails)}")
    for name, _ok, detail in fails:
        print(f"  X {name} {detail}")
    return 0 if not fails else 1


def imread_first(paths: list[Path]):
    from nte_music.imgio import imread

    for p in paths:
        img = imread(p)
        if img is not None:
            return img
    raise SystemExit("没有可读样本")


if __name__ == "__main__":
    raise SystemExit(main())
