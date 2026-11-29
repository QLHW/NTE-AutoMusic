"""多检查点检测。

游戏里的“正在开车”其实有好几个同时出现的界面元素：
  1. 底部车速仪表盘（档位 + 数字 + km/h）
  2. 底部安全提示文字「安全驾驶，遵守交规」
  3. 顶部车载音乐播放条（只在游戏电台开着时出现）
  4. 右侧操作提示列表（下车/刹车/上一首…）

单个模板容易被遮挡或误判，所以这里做成“检查点投票”：
每个检查点独立模板匹配，累计命中的权重 ≥ required_weight 才判定为开车。
默认 4 个检查点各 1 分、需要 2 分 —— 允许其中一两个失效（比如游戏电台关了、
仪表盘被弹窗挡住），但不会因为一个元素误命中就误播放。
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .detector import DashboardDetector, MatchResult

log = logging.getLogger(__name__)

# 预设区域：归一化 (x, y, w, h)，基于 16:9 画面（1280x720 下即像素比例）
PRESETS: dict[str, tuple[float, float, float, float]] = {
    "dashboard": (0.395, 0.852, 0.205, 0.115),
    "safety": (0.428, 0.956, 0.152, 0.042),
    # 音乐条内缩一点，避开参考图上手绘的红框
    "music": (0.312, 0.072, 0.332, 0.060),
    # 只取操作提示的前 5 行（不随车型变）
    "hints": (0.898, 0.489, 0.100, 0.192),
}

DEFAULT_CHECKPOINTS: list[dict] = [
    {
        "key": "dashboard",
        "name": "行车仪表盘",
        "template": "dashboard.png",
        # 仪表盘是最硬的证据：第三视角只要它出现基本就是在开车，单独 2 分。
        # 1920 下菜单页底部的圆角按钮会打到 0.70（121 张负样本里 18 张误判），
        # 所以仪表盘降到 1 分：单独出现不再判定，必须再有一个元素佐证。
        "threshold": 0.62,
        "weight": 1.0,
        "enabled": True,
    },
    {
        "key": "safety",
        "name": "安全提示文字",
        "template": "safety.png",
        # 「安全驾驶，遵守交规」只在驾驶界面出现，实机样本里负样本最高才 0.36，
        # 给 2 分：第三视角下仪表盘没打准、但提示文字在时也能单独判定。
        "threshold": 0.55,
        "weight": 2.0,
        "enabled": True,
    },
    {
        "key": "music",
        "name": "车载音乐条",
        "template": "music.png",
        "threshold": 0.55,
        "weight": 1.0,
        "enabled": True,
    },
    {
        "key": "hints",
        "name": "右侧操作提示",
        "template": "hints.png",
        # 只取前 5 行（下车 / 切换视角 / 后视镜 / 刹车 / 手刹）——这几行不随车型变
        # （敞篷车才有「打开顶棚」，播放/暂停也会变）。
        # 模板是半透明面板，后面的街景一直在变，所以用 highpass 模式去掉低频背景。
        "mode": "highpass",
        "threshold": 0.30,
        "weight": 3.0,
        "enabled": True,
        "roi": [0.84, 0.40, 0.16, 0.42],
        # 1920 分辨率下 UI 的渲染和 1280 不一样（同一份模板中位数只有 0.59），
        # 这套是用 1920 实机样本里识别得最准的 102 帧做中值合成的，1920 下能到 0.82。
        "variants": [
            {
                "template": "hints_1920.png",
                "width": 1920,
                "threshold": 0.30,
                "mode": "highpass",
                "roi": [0.84, 0.40, 0.16, 0.42],
                "note": "1920px 合成",
            },
        ],
    },
]


def roi_from_preset(key: str, margin: float = 0.35) -> list[float] | None:
    """按预设区域算一个略大的搜索框，容忍几像素的位移。"""
    box = PRESETS.get(key)
    if not box:
        return None
    x, y, w, h = box
    px, py = w * margin, h * margin
    rx = max(0.0, x - px)
    ry = max(0.0, y - py)
    rw = min(1.0 - rx, w + px * 2)
    rh = min(1.0 - ry, h + py * 2)
    return [round(rx, 5), round(ry, 5), round(rw, 5), round(rh, 5)]


def default_checkpoints_config() -> list[dict]:
    out = []
    for raw in DEFAULT_CHECKPOINTS:
        cp = copy.deepcopy(raw)
        cp.setdefault("roi", roi_from_preset(cp["key"]))
        out.append(cp)
    return out


def preset_box(key: str) -> tuple[float, float, float, float] | None:
    return PRESETS.get(key)


@dataclass
class Checkpoint:
    key: str
    name: str
    template: str
    threshold: float
    weight: float
    enabled: bool
    roi: list[float] | None = None
    mode: str = "gray"
    variants: list[dict] = field(default_factory=list)   # 多分辨率 / 多车型的额外模板
    detectors: list[DashboardDetector] = field(default_factory=list)
    last: MatchResult | None = None
    error: str = ""
    last_hit_variant: str = ""

    def load(self, work_width: int, template_width: int = 0) -> None:
        self.error = ""
        self.detectors = []

        primary = DashboardDetector(
            self.template,
            None,
            self.roi,
            threshold=self.threshold,
            scale_min=0.88,
            scale_max=1.12,
            scale_steps=5,
            work_width=work_width,
            template_width=template_width,
            mode=self.mode,
        )
        if primary.load():
            self.detectors.append(primary)
        else:
            self.error = primary.load_error

        for i, var in enumerate(self.variants or []):
            try:
                det = DashboardDetector(
                    str(var.get("template", "")),
                    None,
                    var.get("roi") or self.roi,
                    threshold=float(var.get("threshold", self.threshold)),
                    scale_min=0.88,
                    scale_max=1.12,
                    scale_steps=5,
                    work_width=work_width,
                    template_width=int(var.get("width", 0) or 0),
                    mode=str(var.get("mode", self.mode)),
                )
            except Exception:
                continue
            if det.load():
                self.detectors.append(det)
            else:
                log.warning("检查点 %s 的变体 %d 载入失败：%s", self.name, i + 1, det.load_error)

    @property
    def detector(self) -> DashboardDetector | None:
        return self.detectors[0] if self.detectors else None

    @property
    def ready(self) -> bool:
        return bool(self.detectors)

    @property
    def variant_count(self) -> int:
        return len(self.detectors)


@dataclass
class MultiResult:
    scores: dict[str, float] = field(default_factory=dict)
    hits: list[str] = field(default_factory=list)
    total_weight: float = 0.0
    hit: bool = False
    details: list[MatchResult] = field(default_factory=list)
    music_on: bool = False
    override: bool = False          # 是否由“硬性信号”直接判定（如操作提示）

    @property
    def best_score(self) -> float:
        return max(self.scores.values()) if self.scores else 0.0


class MultiDetector:
    def __init__(
        self,
        checkpoints_cfg: list[dict],
        required_weight: float = 2.0,
        work_width: int = 1280,
        template_width: int = 0,
        hints_override: bool = True,
    ):
        self.required_weight = float(required_weight)
        self.work_width = int(work_width)
        self.template_width = int(template_width or 0)
        self.hints_override = bool(hints_override)
        self.checkpoints: list[Checkpoint] = []
        self.frames = 0
        self.reload(checkpoints_cfg)

    # ------------------------------------------------------------------ 配置
    def reload(self, checkpoints_cfg: list[dict]) -> None:
        self.checkpoints = []
        for raw in checkpoints_cfg or []:
            cp = Checkpoint(
                key=str(raw.get("key", "")),
                name=str(raw.get("name", raw.get("key", ""))),
                template=str(raw.get("template", "")),
                threshold=float(raw.get("threshold", 0.6)),
                weight=float(raw.get("weight", 1.0)),
                enabled=bool(raw.get("enabled", True)),
                roi=raw.get("roi"),
                mode=str(raw.get("mode", "gray")),
                variants=list(raw.get("variants") or []),
            )
            if not cp.key or not cp.template:
                continue
            cp_width = int(raw.get("template_width", 0) or 0) or self.template_width
            cp.load(self.work_width, cp_width)
            if not cp.ready:
                log.warning("检查点 %s 模板未就绪：%s", cp.name, cp.error)
            self.checkpoints.append(cp)
        log.info(
            "检查点：%s（需要 %.1f 分）",
            "、".join(f"{c.name}{'✓' if c.ready else '✗'}" for c in self.checkpoints) or "无",
            self.required_weight,
        )

    @property
    def ready(self) -> bool:
        return any(c.ready for c in self.checkpoints if c.enabled)

    @property
    def missing(self) -> list[str]:
        return [c.name for c in self.checkpoints if c.enabled and not c.ready]

    def get(self, key: str) -> Checkpoint | None:
        for c in self.checkpoints:
            if c.key == key:
                return c
        return None

    # ------------------------------------------------------------------ 检测
    def detect(self, frame_bgr: np.ndarray) -> MultiResult:
        res = MultiResult()
        if frame_bgr is None or frame_bgr.size == 0:
            return res

        for cp in self.checkpoints:
            if not cp.enabled:
                continue
            if not cp.detectors:
                res.scores[cp.key] = 0.0
                continue

            best: MatchResult | None = None
            hit_variant = False
            for det in cp.detectors:
                try:
                    r = det.detect(frame_bgr)
                except Exception as exc:  # 单个变体异常不影响其他
                    log.warning("检查点 %s 检测异常：%s", cp.name, exc)
                    r = MatchResult(score=0.0, ok=False)
                if r.ok:
                    hit_variant = True
                if best is None or r.score > best.score:
                    best = r
            if best is None:
                best = MatchResult(score=0.0, ok=False)

            cp.last = best
            res.scores[cp.key] = round(best.score, 4)
            res.details.append(best)
            if hit_variant:
                res.hits.append(cp.key)
                res.total_weight += cp.weight
            if cp.key == "music":
                res.music_on = bool(hit_variant)

        res.hit = res.total_weight >= self.required_weight - 1e-6
        if not res.hit and self.hints_override and "hints" in res.hits:
            # 右侧操作提示只在车上的驾驶界面里出现：一出现就直接判定在车上，
            # 不再看累计分数（这是用户明确要求的“一票通过”）。
            res.hit = True
            res.override = True
        self.frames += 1
        return res

    # ------------------------------------------------------------------ 兼容旧接口
    @property
    def threshold(self) -> float:
        """给界面显示用：主检查点（仪表盘）的阈值。"""
        cp = self.get("dashboard")
        return cp.threshold if cp else 0.6

    @property
    def template_path(self) -> Path:
        cp = self.get("dashboard")
        return Path(cp.template) if cp else Path()

    def annotate(self, frame_bgr: np.ndarray, result: MultiResult) -> np.ndarray:
        import cv2

        vis = frame_bgr.copy()
        h, w = vis.shape[:2]
        factor = self.work_width / float(w) if w else 1.0
        if abs(factor - 1.0) > 0.01:
            interp = cv2.INTER_AREA if factor < 1.0 else cv2.INTER_LINEAR
            vis = cv2.resize(vis, (self.work_width, max(1, int(round(h * factor)))), interpolation=interp)

        for cp, detail in zip([c for c in self.checkpoints if c.enabled], result.details):
            if cp.detector is None:
                continue
            color = (0, 220, 0) if detail.ok else (0, 90, 220)
            x, y, rw, rh = cp.detector._roi_pixels(vis.shape[1], vis.shape[0])
            cv2.rectangle(vis, (x, y), (x + rw, y + rh), color, 1)
            cv2.putText(
                vis,
                f"{cp.name} {detail.score:.2f}",
                (x + 2, max(12, y - 4)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.45,
                color,
                1,
                cv2.LINE_AA,
            )
        return vis
