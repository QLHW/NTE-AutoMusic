"""训练：采集带标签的实机截图、评估检测精度、推荐阈值、合成模板。

思路很朴素：
  * 采一批「在车上 / 不在车上」的截图（就是真实游戏画面）；
  * 拿当前配置逐张跑一遍，看每个检查点的分数分布；
  * 扫描阈值，取「命中率 − 误报率」最大的那个，作为推荐阈值；
  * 把同一区域的多张正样本做逐像素中值，背景被抹掉、静态 UI 留下，当模板用。

数据放在 data/training/{in_car,out_car}/，不写进配置，随便删。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from .imgio import imread, imwrite
from .paths import data_dir

log = logging.getLogger(__name__)

LABELS = {"in_car": "在车上", "out_car": "不在车上"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp"}


class TrainingStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root else (data_dir() / "training")

    def folder(self, label: str) -> Path:
        path = self.root / label
        path.mkdir(parents=True, exist_ok=True)
        return path

    def list(self, label: str | None = None) -> list[Path]:
        labels = [label] if label else list(LABELS)
        out: list[Path] = []
        for name in labels:
            folder = self.root / name
            if not folder.exists():
                continue
            out.extend(sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES))
        return out

    def counts(self) -> dict[str, int]:
        return {name: len(self.list(name)) for name in LABELS}

    def save_frame(self, frame: np.ndarray, label: str) -> Path | None:
        if frame is None or frame.size == 0:
            return None
        folder = self.folder(label)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        path = folder / f"{stamp}_{int((time.time() % 1) * 1000):03d}.jpg"
        ok = imwrite(path, frame)
        return path if ok else None

    def clear(self) -> None:
        for name in LABELS:
            folder = self.root / name
            if not folder.exists():
                continue
            for p in folder.iterdir():
                if p.suffix.lower() in IMAGE_SUFFIXES:
                    try:
                        p.unlink()
                    except OSError:
                        pass


@dataclass
class SampleResult:
    path: Path
    label: str
    scores: dict[str, float] = field(default_factory=dict)
    hit: bool = False


@dataclass
class CheckpointStat:
    key: str
    name: str
    current: float
    recommended: float
    tpr: float          # 推荐阈值下，在车上样本的命中率
    fpr: float          # 推荐阈值下，不在车上样本的误报率
    pos_min: float
    pos_median: float
    neg_median: float
    neg_max: float
    risky: bool = False  # 推荐阈值离负样本太近，不建议真的去改


@dataclass
class Evaluation:
    samples: list[SampleResult] = field(default_factory=list)
    stats: list[CheckpointStat] = field(default_factory=list)
    total_pos: int = 0
    total_neg: int = 0
    hit_pos: int = 0
    hit_neg: int = 0

    @property
    def accuracy(self) -> float:
        total = self.total_pos + self.total_neg
        if not total:
            return 0.0
        correct = self.hit_pos + (self.total_neg - self.hit_neg)
        return correct / total

    def text(self) -> str:
        if not self.samples:
            return "还没有样本。先用上面的按钮录几段：在车上 / 不在车上 各 20~30 帧。"
        lines = []
        lines.append(f"样本：在车上 {self.total_pos} 张 · 不在车上 {self.total_neg} 张")
        lines.append(
            f"当前判定：在车上命中 {self.hit_pos}/{self.total_pos} · "
            f"不在车上误判 {self.hit_neg}/{self.total_neg} · 准确率 {self.accuracy:.1%}"
        )
        lines.append("")
        lines.append("各检查点分数分布：")
        lines.append(f"{'检查点':<8}{'在车上最低':>10}{'中位':>8}{'不在中位':>10}{'不在最高':>10}")
        for st in self.stats:
            lines.append(
                f"{st.name[:6]:<8}{st.pos_min:>10.2f}{st.pos_median:>8.2f}"
                f"{st.neg_median:>10.2f}{st.neg_max:>10.2f}"
            )
        lines.append("")
        lines.append("阈值建议（优先保证不误报）：")
        risky_names: list[str] = []
        for st in self.stats:
            if st.risky:
                lines.append(
                    f"  {st.name[:8]:<9} 保持 {st.current:.2f}"
                    f"   （不在车上最高已到 {st.neg_max:.2f}，再调容易误判）"
                )
                risky_names.append(st.name)
                continue
            arrow = "→" if abs(st.recommended - st.current) >= 0.005 else "＝"
            lines.append(
                f"  {st.name[:8]:<9} 当前 {st.current:.2f} {arrow} 建议 {st.recommended:.2f}"
                f"   （命中 {st.tpr:.0%} / 误报 {st.fpr:.0%}）"
            )
        if risky_names:
            lines.append("")
            lines.append("余量不足：" + "、".join(risky_names) + " —— 调阈值收益很低，"
                         "想提升就换模板（「合成模板」/「追加为变体」）。")
        return "\n".join(lines)


def _threshold_curve(pos: list[float], neg: list[float]):
    """在“误报 0”的前提下取命中率最高的阈值，同分时取更靠上的（离负样本更远）。

    直接最大化 Youden 会把阈值推到“误报也不能再降”的边缘，实际用起来很容易
    被真实画面里的边角情况打穿，所以这里优先保证不误报。
    """
    if not pos and not neg:
        return 0.60, 0.0, 0.0

    # 两类完全分得开：取间隔中点（比顶到边界稳）
    if pos and neg and min(pos) > max(neg):
        t = float(np.clip(round((min(pos) + max(neg)) / 2.0, 2), 0.30, 0.90))
        tpr = sum(1 for s in pos if s >= t) / len(pos)
        fpr = sum(1 for s in neg if s >= t) / len(neg)
        return t, tpr, fpr

    best = None          # (tpr, t)
    for t in np.arange(0.30, 0.951, 0.01):
        t = round(float(t), 2)
        tpr = sum(1 for s in pos if s >= t) / len(pos) if pos else 0.0
        fpr = sum(1 for s in neg if s >= t) / len(neg) if neg else 0.0
        if fpr > 0:
            continue
        if best is None or tpr > best[0] + 1e-9 or (abs(tpr - best[0]) < 1e-9 and t > best[1]):
            best = (tpr, t)

    if best is not None and (best[0] > 0 or not pos):
        t = best[1]
        tpr = sum(1 for s in pos if s >= t) / len(pos) if pos else 0.0
        return t, tpr, 0.0

    # 找不到“零误报”的阈值（两类重叠），退回最大 Youden 并如实报告误报率
    best_j = None
    for t in np.arange(0.30, 0.951, 0.01):
        t = round(float(t), 2)
        tpr = sum(1 for s in pos if s >= t) / len(pos) if pos else 0.0
        fpr = sum(1 for s in neg if s >= t) / len(neg) if neg else 0.0
        j = tpr - fpr
        if best_j is None or j > best_j[0] + 1e-9 or (abs(j - best_j[0]) < 1e-9 and t > best_j[2]):
            best_j = (j, tpr, t, fpr)
    if best_j is None:
        return 0.60, 0.0, 0.0
    _, tpr, t, fpr = best_j
    return t, tpr, fpr


def evaluate(store: TrainingStore, detector, only_width: int | None = None) -> Evaluation:
    """逐张跑检测器，统计精度并给阈值建议。

    only_width：只评估这个画面宽度的样本（不同分辨率分开评估，阈值才不会被拉偏）。
    """
    ev = Evaluation()
    sizes: dict[Path, int] = {}

    def _use(path: Path) -> bool:
        if not only_width:
            return True
        width = sizes.get(path)
        if width is None:
            img = imread(path)
            width = int(img.shape[1]) if img is not None else 0
            sizes[path] = width
        return width == only_width

    by_label = {name: [p for p in store.list(name) if _use(p)] for name in LABELS}
    ev.total_pos = len(by_label["in_car"])
    ev.total_neg = len(by_label["out_car"])

    for label, paths in by_label.items():
        for path in paths:
            img = imread(path)
            if img is None:
                continue
            res = detector.detect(img)
            sample = SampleResult(path=path, label=label, scores=dict(res.scores), hit=bool(res.hit))
            ev.samples.append(sample)
            if label == "in_car" and sample.hit:
                ev.hit_pos += 1
            if label == "out_car" and sample.hit:
                ev.hit_neg += 1

    for cp in detector.checkpoints:
        if not cp.enabled:
            continue
        pos = [s.scores.get(cp.key, 0.0) for s in ev.samples if s.label == "in_car"]
        neg = [s.scores.get(cp.key, 0.0) for s in ev.samples if s.label == "out_car"]
        if not pos and not neg:
            continue
        rec, tpr, fpr = _threshold_curve(pos, neg)
        neg_max = max(neg) if neg else 0.0
        # 推荐阈值离“不在车上最高分”太近就别改了，真实画面一波动就误判
        risky = bool(neg) and (neg_max >= rec - 0.03)
        if risky:
            rec, tpr, fpr = float(cp.threshold), 0.0, 0.0
        ev.stats.append(
            CheckpointStat(
                key=cp.key,
                name=cp.name,
                current=float(cp.threshold),
                recommended=rec,
                tpr=tpr,
                fpr=fpr,
                pos_min=min(pos) if pos else 0.0,
                pos_median=float(np.median(pos)) if pos else 0.0,
                neg_median=float(np.median(neg)) if neg else 0.0,
                neg_max=neg_max,
                risky=risky,
            )
        )
    return ev


def group_by_width(paths: list[Path]) -> dict[int, list[Path]]:
    """按画面宽度分组：不同分辨率要各自合成一套模板，混在一起会糊。

    只读图片头拿宽度（PIL 的 open 是惰性的），比整张解码快一个数量级——
    样本有几百张时，打开「训练」页不会卡住。
    """
    groups: dict[int, list[Path]] = {}
    for path in paths:
        width = 0
        try:
            from PIL import Image

            with Image.open(path) as im:
                width = int(im.width)
        except Exception:
            img = imread(path)
            width = int(img.shape[1]) if img is not None else 0
        if width:
            groups.setdefault(width, []).append(path)
    return groups


def synthesize_template(images: list[Path], box_norm: list[float]) -> np.ndarray | None:
    """把多张同一区域的截图做逐像素中值，得到一张“只剩静态 UI”的模板。

    box_norm = [x, y, w, h]，归一化坐标。
    """
    if not images:
        return None
    x, y, w, h = box_norm
    stack: list[np.ndarray] = []
    shape: tuple[int, int] | None = None
    for path in images:
        img = imread(path)
        if img is None:
            continue
        H, W = img.shape[:2]
        x0, y0 = int(round(x * W)), int(round(y * H))
        x1, y1 = int(round((x + w) * W)), int(round((y + h) * H))
        if x1 - x0 < 8 or y1 - y0 < 8:
            continue
        crop = img[y0:y1, x0:x1]
        if shape is None:
            shape = crop.shape[:2]
        if crop.shape[:2] != shape:
            crop = cv2.resize(crop, (shape[1], shape[0]), interpolation=cv2.INTER_AREA)
        stack.append(crop.astype(np.float32))
    if not stack:
        return None
    # 中值：静态 UI 保留，半透明背景被抹平
    median = np.median(np.stack(stack, axis=0), axis=0)
    return np.clip(median, 0, 255).astype(np.uint8)
