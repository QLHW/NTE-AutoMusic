"""多检查点投票逻辑测试。

模拟“4 个界面元素各自存在/缺失”的各种组合，验证：
  * 全部命中 → 判定开车
  * 缺一个 → 仍判定开车（容忍遮挡/游戏电台关闭）
  * 只剩一个 → 不判定（防误触）
运行：.venv\\Scripts\\python.exe tests\\test_checkpoints.py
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

from nte_music.checkpoints import MultiDetector, roi_from_preset  # noqa: E402
from nte_music.config import Config  # noqa: E402
from nte_music.imgio import imwrite  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

# 四个检查点在 1280x720 画面上的像素框（互不重叠）
BOXES = {
    "dashboard": (470, 600, 760, 700),
    "safety": (540, 690, 740, 716),
    "music": (384, 44, 838, 104),
    "hints": (1126, 368, 1280, 674),
}


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))


def draw_pattern(img: np.ndarray, key: str, box) -> None:
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    if key == "dashboard":
        cv2.circle(img, (cx, cy), min(x1 - x0, y1 - y0) // 2 - 4, (240, 240, 240), 3)
        cv2.putText(img, "88", (cx - 40, cy + 12), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3)
    elif key == "safety":
        cv2.putText(img, "SAFETY DRIVE", (x0 + 6, y1 - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (230, 230, 230), 2)
    elif key == "music":
        cv2.rectangle(img, (x0 + 4, y0 + 4), (x1 - 4, y1 - 4), (200, 200, 200), 2)
        for i in range(4):
            cv2.circle(img, (x0 + 40 + i * 90, cy), 8, (255, 255, 255), -1)
    elif key == "hints":
        for i in range(8):
            y = y0 + 12 + i * 32
            cv2.putText(img, f"KEY {i}", (x0 + 8, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (220, 220, 220), 1)


def make_frame(keys: list[str]) -> np.ndarray:
    rng = np.random.default_rng(3)
    img = rng.integers(8, 40, size=(720, 1280, 3), dtype=np.uint8)
    for key in keys:
        draw_pattern(img, key, BOXES[key])
    return img


def build(tmp: Path):
    cfg = []
    for key, box in BOXES.items():
        crop = make_frame([key])[box[1]:box[3], box[0]:box[2]].copy()
        path = tmp / f"{key}.png"
        imwrite(path, crop)
        x, y, w, h = box
        roi = [x / 1280, y / 720, w / 1280, h / 720]
        cfg.append(
            {
                "key": key,
                "name": key,
                "template": str(path),
                "roi": roi,
                "threshold": 0.6,
                "weight": 1.0,
                "enabled": True,
            }
        )
    return cfg


def main() -> int:
    tmp = Path(tempfile.mkdtemp())
    cps = build(tmp)
    det = MultiDetector(cps, required_weight=2.0, work_width=1280, template_width=1280)
    check("四个检查点模板都已载入", det.ready and not det.missing, str(det.missing))

    full = make_frame(list(BOXES.keys()))
    res = det.detect(full)
    check("全部命中 → 判定开车", res.hit and res.total_weight >= 4.0, f"weight={res.total_weight}")

    # 缺“音乐条”（用户把游戏电台关了）——仍应判定开车
    partial = make_frame(["dashboard", "safety", "hints"])
    res2 = det.detect(partial)
    check("缺音乐条仍判定开车", res2.hit, f"weight={res2.total_weight} hits={res2.hits}")
    check("音乐状态被识别为“未开”", res2.music_on is False)

    res3 = det.detect(full)
    check("音乐条存在时 music_on=True", res3.music_on is True)

    # 关掉“一票通过”时，只剩操作提示（1 分）不足以判定
    lonely = make_frame(["hints"])
    no_override = MultiDetector(cps, required_weight=2.0, work_width=1280, template_width=1280,
                                hints_override=False)
    res4 = no_override.detect(lonely)
    check("关掉一票通过时只有操作提示不判定", not res4.hit, f"weight={res4.total_weight}")

    # 完全没有行车元素
    res5 = det.detect(make_frame([]))
    check("空场景不判定", not res5.hit and res5.total_weight == 0.0)

    # 阈值提高后，带噪画面也不该命中（注意全同帧得分正好 1.000，所以加噪声）
    noisy = np.clip(
        full.astype(np.int16) + np.random.default_rng(11).normal(0, 14, full.shape).astype(np.int16), 0, 255
    ).astype(np.uint8)
    for cp in det.checkpoints:
        cp.threshold = 0.999
        if cp.detector is not None:
            cp.detector.threshold = 0.999
    res6 = det.detect(noisy)
    check("阈值调高后全部不命中", not res6.hit, f"weight={res6.total_weight} scores={res6.scores}")

    # 第一视角：只剩“操作提示”一项，但它权重 3 分，单它也该判定开车
    first_person_cps = [dict(c) for c in cps]
    for cp in first_person_cps:
        if cp["key"] == "hints":
            cp["weight"] = 3.0
    fp_det = MultiDetector(first_person_cps, required_weight=2.0, work_width=1280, template_width=1280)
    fp = fp_det.detect(make_frame(["hints"]))
    check("第一视角（仅操作提示，权重3）判定开车", fp.hit, f"weight={fp.total_weight}")

    # 第三视角：只看仪表盘（权重 2）也应判定开车
    dash_cps = [dict(c) for c in cps]
    for cp in dash_cps:
        if cp.get("key") == "dashboard":
            cp["weight"] = 2.0
    dash_det = MultiDetector(dash_cps, required_weight=2.0, work_width=1280, template_width=1280)
    dash = dash_det.detect(make_frame(["dashboard"]))
    check("仅有仪表盘（权重2）判定开车", dash.hit, f"weight={dash.total_weight}")
    only_safety = dash_det.detect(make_frame(["safety"]))
    check("仅有安全提示（权重1）不判定", not only_safety.hit, f"weight={only_safety.total_weight}")

    # 一票通过：右侧操作提示命中即判定在车上（哪怕所需分高到不可能）
    strict = MultiDetector(cps, required_weight=10.0, work_width=1280, template_width=1280,
                           hints_override=True)
    r = strict.detect(make_frame(["hints"]))
    check("操作提示一票通过（所需分10也判定）", r.hit and r.override, f"weight={r.total_weight} override={r.override}")
    r2 = strict.detect(make_frame(["dashboard"]))
    check("一票通过只对操作提示生效", not r2.hit, f"weight={r2.total_weight}")

    loose = MultiDetector(cps, required_weight=10.0, work_width=1280, template_width=1280,
                          hints_override=False)
    r3 = loose.detect(make_frame(["hints"]))
    check("关掉一票通过后同样画面不判定", not r3.hit, f"weight={r3.total_weight}")

    # 多套模板（多车型 / 多分辨率）：任一命中即算这个检查点命中
    x0, y0, x1, y1 = BOXES["hints"]
    roi = [x0 / 1280, y0 / 720, (x1 - x0) / 1280, (y1 - y0) / 720]

    frame_a = np.zeros((720, 1280, 3), np.uint8)
    draw_pattern(frame_a, "hints", BOXES["hints"])
    frame_b = np.zeros((720, 1280, 3), np.uint8)
    for i in range(8):
        cv2.putText(frame_b, f"ALT{i}", (x0 + 10, y0 + 22 + i * 32),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)

    tpl_a = tmp / "hints_a.png"
    tpl_b = tmp / "hints_b.png"
    imwrite(tpl_a, frame_a[y0:y1, x0:x1].copy())
    imwrite(tpl_b, frame_b[y0:y1, x0:x1].copy())

    multi = MultiDetector(
        [{
            "key": "hints", "name": "操作提示", "template": str(tpl_a), "roi": roi,
            "threshold": 0.70, "weight": 3.0, "enabled": True,
            "variants": [{"template": str(tpl_b), "width": 1280, "threshold": 0.70}],
        }],
        required_weight=2.0, work_width=1280, template_width=1280, hints_override=True,
    )
    check("两套模板都载入", multi.get("hints").variant_count == 2, str(multi.get("hints").variant_count))
    check("主模板命中", multi.detect(frame_a).hit)
    check("变体模板单独命中", multi.detect(frame_b).hit,
          f"score={multi.get('hints').last.score:.2f}")
    check("两者都没有仍然不命中", not multi.detect(np.zeros((720, 1280, 3), np.uint8)).hit)

    # 纯色画面（切窗口、过场黑屏）会让归一化相关系数退化成 1.0，必须挡住
    blank = np.full((720, 1280, 3), 128, np.uint8)
    rb = multi.detect(blank)
    check("纯色画面不误判", (not rb.hit) and max(rb.scores.values()) == 0.0, str(rb.scores))

    # 跨分辨率：模板在 960 宽下裁，画面是 1280 宽的同一套 UI
    base = np.zeros((720, 1280, 3), np.uint8)
    draw_pattern(base, "hints", BOXES["hints"])
    small = cv2.resize(base, (960, 540), interpolation=cv2.INTER_AREA)
    sx, sy = 960 / 1280, 540 / 720
    tpl_small = small[int(y0 * sy):int(y1 * sy), int(x0 * sx):int(x1 * sx)].copy()
    tpl_small_path = tmp / "hints_960.png"
    imwrite(tpl_small_path, tpl_small)
    # 搜索框要留余量：模板按 1280/960 放大后比原框大，ROI 不留边会被跳过
    roi_wide = [
        max(0.0, x0 / 1280 - 0.04),
        max(0.0, y0 / 720 - 0.04),
        min(1.0, (x1 - x0) / 1280 + 0.08),
        min(1.0, (y1 - y0) / 720 + 0.08),
    ]
    cross = MultiDetector(
        [{"key": "hints", "name": "操作提示", "template": str(tpl_small_path), "roi": roi_wide,
          "threshold": 0.60, "weight": 3.0, "enabled": True}],
        required_weight=2.0, work_width=1280, template_width=960, hints_override=True,
    )
    hit_cross = cross.detect(base)
    check("960 宽的模板能识别 1280 宽的画面", hit_cross.hit,
          f"score={cross.get('hints').last.score:.2f}")

    # 配置默认值：4 个检查点、带 ROI、默认需要 2 分
    cfg = Config(path=tmp / "c.json")
    saved = cfg.get("checkpoints")
    check("默认配置含 4 个检查点", isinstance(saved, list) and len(saved) == 4, str(len(saved or [])))
    check("默认需要 2 分", abs(float(cfg.get("required_weight", 0)) - 2.0) < 1e-6)
    keys = {c.get("key") for c in saved or []}
    check("检查点键名齐全", keys == {"dashboard", "safety", "music", "hints"}, str(sorted(keys)))
    check("每个检查点都有 ROI", all(c.get("roi") and len(c["roi"]) == 4 for c in saved or []))
    check("预设 ROI 合法", all(0 <= v <= 1 for c in saved or [] for v in c["roi"]))
    weights = {c.get("key"): float(c.get("weight", 0)) for c in saved or []}
    check("仪表盘默认权重 1", weights.get("dashboard") == 1.0, str(weights.get("dashboard")))
    check("安全提示默认权重 2", weights.get("safety") == 2.0, str(weights.get("safety")))
    check("操作提示默认权重 3", weights.get("hints") == 3.0, str(weights.get("hints")))
    check("音乐条默认权重 1", weights.get("music") == 1.0, str(weights.get("music")))
    check("roi_from_preset 对未知键返回 None", roi_from_preset("nope") is None)

    # 旧配置迁移：schema 3（权重 1/1/1/2）应自动升到 2/1/1/3
    import json

    old = {
        "schema": 3,
        "required_weight": 2.0,
        "checkpoints": [
            {"key": "dashboard", "name": "行车仪表盘", "template": "dashboard.png", "threshold": 0.62, "weight": 1.0, "enabled": True, "roi": [0.39, 0.85, 0.2, 0.11]},
            {"key": "safety", "name": "安全提示文字", "template": "safety.png", "threshold": 0.58, "weight": 1.0, "enabled": True, "roi": [0.42, 0.95, 0.15, 0.04]},
            {"key": "music", "name": "车载音乐条", "template": "music.png", "threshold": 0.55, "weight": 1.0, "enabled": True, "roi": [0.31, 0.07, 0.33, 0.06]},
            {"key": "hints", "name": "右侧操作提示", "template": "hints.png", "threshold": 0.55, "weight": 2.0, "enabled": True, "roi": [0.88, 0.51, 0.12, 0.42]},
        ],
    }
    old_path = tmp / "old.json"
    old_path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    migrated = Config(path=old_path).load()
    new_w = {c["key"]: float(c["weight"]) for c in migrated["checkpoints"]}
    hints_cp = next((c for c in migrated["checkpoints"] if c["key"] == "hints"), {})
    check("旧配置迁移到最新 schema", int(migrated["schema"]) >= 6, str(migrated["schema"]))
    check("迁移后仪表盘权重=1", new_w.get("dashboard") == 1.0, str(new_w))
    check("迁移后操作提示权重=3", new_w.get("hints") == 3.0, str(new_w))
    check("迁移后操作提示阈值=0.30", float(hints_cp.get("threshold", 0)) == 0.30, str(hints_cp.get("threshold")))
    check("迁移后操作提示带 1920 变体",
          any(str(v.get("template")) == "hints_1920.png" for v in (hints_cp.get("variants") or [])),
          str(len(hints_cp.get("variants") or [])))
    check("迁移后操作提示用高通匹配", hints_cp.get("mode") == "highpass", str(hints_cp.get("mode")))

    fails = [r for r in RESULTS if not r[1]]
    print("\n" + "=" * 52)
    print(f"合计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(fails)}，失败 {len(fails)}")
    for name, _ok, detail in fails:
        print(f"  X {name} {detail}")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
