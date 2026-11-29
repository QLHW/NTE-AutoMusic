"""仪表盘检测：灰度模板匹配 + 多尺度 + 归一化 ROI。

设计要点
--------
* ROI 用归一化坐标（0~1）保存，换分辨率、换截屏后端都不会错位；
* 匹配前把整帧缩到 ``work_width``，4 fps 下 CPU 占用可以忽略；
* 模板可选配一张 mask，把时速数字这类每帧都变的区域抠掉，
  避免数字跳动把相似度拉低；
* 有 mask 时用 TM_CCORR_NORMED（OpenCV 只对这个方法支持 mask），
  没有 mask 时用 TM_CCOEFF_NORMED（对亮度变化更稳）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from .imgio import imread
from .paths import resolve_template


@dataclass
class MatchResult:
    score: float = 0.0
    ok: bool = False
    scale: float = 1.0
    loc: tuple[int, int] | None = None      # 匹配位置（工作分辨率坐标系）
    size: tuple[int, int] | None = None     # 模板实际尺寸
    backend: str = ""


@dataclass
class DetectorStats:
    frames: int = 0
    hits: int = 0
    last_ms: float = 0.0
    history: list[float] = field(default_factory=list)


class DashboardDetector:
    def __init__(
        self,
        template: str | Path,
        mask: str | Path | None = None,
        roi_norm: list[float] | None = None,
        threshold: float = 0.72,
        scale_min: float = 0.85,
        scale_max: float = 1.15,
        scale_steps: int = 7,
        work_width: int = 1280,
        template_width: int = 0,
        mode: str = "gray",
    ) -> None:
        self.template_path = resolve_template(str(template))
        self.mask_path = resolve_template(str(mask)) if mask else Path()
        self.roi_norm = list(roi_norm) if roi_norm else None
        self.threshold = float(threshold)
        self.scale_min = float(scale_min)
        self.scale_max = float(scale_max)
        self.scale_steps = max(1, int(scale_steps))
        self.work_width = max(320, int(work_width))
        # "gray" = 灰度模板匹配；"edge" = 先转边缘再匹配；
        # "highpass" = 先去低频背景再匹配（半透明 UI 用这个最稳）。
        self.mode = mode if mode in ("gray", "edge", "highpass") else "gray"
        # 模板是从多宽的画面上裁下来的。检测时先把模板换算到“工作分辨率”
        # 的像素尺度（work_width / template_width），再在 scale_min~scale_max
        # 范围内微调，这样换分辨率不用重标。
        self.template_width = int(template_width or 0)

        self._tpl: np.ndarray | None = None
        self._mask: np.ndarray | None = None
        self._loaded_mtime = 0.0
        self.stats = DetectorStats()
        self.load_error: str = ""

    # ------------------------------------------------------------------ 模板
    @property
    def ready(self) -> bool:
        return self._tpl is not None and self._tpl.size > 0

    def _prep(self, gray: np.ndarray) -> np.ndarray:
        """按模式预处理（灰度 / 边缘 / 高通）。"""
        if self.mode == "edge":
            return cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 50, 120)
        if self.mode == "highpass":
            # 去掉低频背景，只留 UI 文字/图标的高频细节：
            # 半透明面板后面的街景一直在变，高通后背景几乎不参与匹配。
            blur = cv2.GaussianBlur(gray, (0, 0), 9.0)
            out = gray.astype(np.float32) - blur.astype(np.float32) + 128.0
            return np.clip(out, 0, 255).astype(np.uint8)
        return gray

    def reload_if_changed(self) -> None:
        try:
            mtime = self.template_path.stat().st_mtime
        except OSError:
            mtime = 0.0
        if mtime and mtime != self._loaded_mtime:
            self.load()

    def load(self) -> bool:
        self.load_error = ""
        self._tpl = None
        self._mask = None
        try:
            if not self.template_path.exists():
                self.load_error = f"模板不存在：{self.template_path}"
                return False
            tpl = imread(self.template_path, gray=True)
            if tpl is None or tpl.size == 0:
                self.load_error = f"模板读取失败：{self.template_path}"
                return False
            self._tpl = self._prep(tpl)
            self._loaded_mtime = self.template_path.stat().st_mtime

            if self.mask_path and self.mask_path.exists():
                mask = imread(self.mask_path, gray=True)
                if mask is not None and mask.shape[:2] == tpl.shape[:2]:
                    self._mask = mask
            return True
        except Exception as exc:
            self.load_error = str(exc)
            return False

    # ------------------------------------------------------------------ 检测
    def _roi_pixels(self, w: int, h: int) -> tuple[int, int, int, int]:
        if not self.roi_norm or len(self.roi_norm) != 4:
            return (0, 0, w, h)
        rx, ry, rw, rh = self.roi_norm
        x0 = int(round(rx * w))
        y0 = int(round(ry * h))
        x1 = int(round((rx + rw) * w))
        y1 = int(round((ry + rh) * h))
        x0 = max(0, min(x0, w - 8))
        y0 = max(0, min(y0, h - 8))
        x1 = max(x0 + 8, min(x1, w))
        y1 = max(y0 + 8, min(y1, h))
        return (x0, y0, x1 - x0, y1 - y0)

    def detect(self, frame_bgr: np.ndarray) -> MatchResult:
        if frame_bgr is None or frame_bgr.size == 0:
            return MatchResult(score=0.0, ok=False)
        if not self.ready and not self.load():
            return MatchResult(score=0.0, ok=False)

        h0, w0 = frame_bgr.shape[:2]
        # 统一换算到工作分辨率（大于就缩、小于就放），
        # 这样模板尺度只跟 work_width 有关，换分辨率不用重标。
        factor = self.work_width / float(w0)
        img = frame_bgr
        if abs(factor - 1.0) > 0.01:
            interp = cv2.INTER_AREA if factor < 1.0 else cv2.INTER_LINEAR
            img = cv2.resize(frame_bgr, (self.work_width, max(1, int(round(h0 * factor)))), interpolation=interp)
        else:
            factor = 1.0
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
        gray = self._prep(gray)

        hh, ww = gray.shape[:2]
        x, y, rw, rh = self._roi_pixels(ww, hh)
        search = gray[y : y + rh, x : x + rw]

        base_scale = (self.work_width / float(self.template_width)) if self.template_width > 0 else factor
        scales = np.linspace(self.scale_min, self.scale_max, self.scale_steps) * base_scale

        best = MatchResult(score=-1.0, ok=False)
        method = cv2.TM_CCORR_NORMED if self._mask is not None else cv2.TM_CCOEFF_NORMED

        # 纯色/全黑画面（切窗口、过场、最小化）会让归一化相关系数退化成 1.0，
        # 看起来“完美匹配”。ROI 几乎没有起伏时直接判定没看到。
        if search.size == 0 or float(search.std()) < 1.0:
            self.stats.history.append(0.0)
            return MatchResult(score=0.0, ok=False)

        for s in scales:
            if s <= 0.05:
                continue
            tw = max(8, int(round(self._tpl.shape[1] * s)))
            th = max(8, int(round(self._tpl.shape[0] * s)))
            if tw > search.shape[1] or th > search.shape[0]:
                continue
            tpl = cv2.resize(self._tpl, (tw, th), interpolation=cv2.INTER_AREA)
            mask = None
            if self._mask is not None:
                mask = cv2.resize(self._mask, (tw, th), interpolation=cv2.INTER_NEAREST)
            try:
                if mask is not None:
                    res = cv2.matchTemplate(search, tpl, method, mask=mask)
                else:
                    res = cv2.matchTemplate(search, tpl, method)
            except cv2.error:
                continue
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if not np.isfinite(max_val):
                continue
            if max_val > best.score:
                best = MatchResult(
                    score=float(max_val),
                    ok=False,
                    scale=float(s),
                    loc=(x + int(max_loc[0]), y + int(max_loc[1])),
                    size=(tw, th),
                )

        if best.score < 0:
            best.score = 0.0
        best.ok = best.score >= self.threshold

        self.stats.frames += 1
        if best.ok:
            self.stats.hits += 1
        self.stats.history.append(best.score)
        if len(self.stats.history) > 240:
            del self.stats.history[:120]
        return best

    # ------------------------------------------------------------------ 可视化
    def annotate(self, frame_bgr: np.ndarray, result: MatchResult, work_scale: float | None = None) -> np.ndarray:
        """在帧上画出 ROI 与匹配框，用于界面预览/诊断。"""
        vis = frame_bgr.copy()
        h, w = vis.shape[:2]
        factor = self.work_width / float(w)
        if abs(factor - 1.0) > 0.01:
            interp = cv2.INTER_AREA if factor < 1.0 else cv2.INTER_LINEAR
            vis = cv2.resize(vis, (self.work_width, max(1, int(round(h * factor)))), interpolation=interp)
            h, w = vis.shape[:2]
        x, y, rw, rh = self._roi_pixels(w, h)
        cv2.rectangle(vis, (x, y), (x + rw, y + rh), (0, 200, 255), 1)
        if result.loc and result.size:
            bx, by = result.loc
            bw, bh = result.size
            color = (0, 255, 0) if result.ok else (0, 0, 255)
            cv2.rectangle(vis, (bx, by), (bx + bw, by + bh), color, 2)
            cv2.putText(
                vis,
                f"{result.score:.3f}",
                (bx, max(16, by - 6)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                color,
                2,
                cv2.LINE_AA,
            )
        return vis
