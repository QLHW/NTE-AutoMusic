"""歌单：文件夹扫描、四种播放模式、顺序持久化。"""

from __future__ import annotations

import random
import re
from pathlib import Path

PLAYABLE_EXTS = {".mp3", ".flac", ".ogg", ".opus", ".wav"}
KNOWN_AUDIO_EXTS = PLAYABLE_EXTS | {".m4a", ".wma", ".aac", ".ape"}

_NUM_RE = re.compile(r"(\d+)")


def natural_key(text: str) -> list:
    """自然排序：'track2' 排在 'track10' 前面。"""
    parts = _NUM_RE.split(text.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def pretty_name(path: Path) -> str:
    """把文件名美化成可读标题：去掉前导序号和常见后缀。"""
    stem = path.stem
    stem = re.sub(r"^\s*\d{1,3}[\s._\-、]+", "", stem)
    stem = stem.replace("_", " ").strip()
    return stem or path.stem


def scan_folder(root: Path | str, recursive: bool = True) -> list[Path]:
    root = Path(root)
    if not root.exists():
        return []
    it = root.rglob("*") if recursive else root.glob("*")
    files = [p for p in it if p.is_file() and p.suffix.lower() in PLAYABLE_EXTS]
    files.sort(key=lambda p: natural_key(str(p.relative_to(root))))
    return files


class Playlist:
    def __init__(self, mode: str = "loop_all", rng: random.Random | None = None) -> None:
        self.tracks: list[Path] = []
        self.root: Path | None = None
        self.index: int = 0
        self.mode: str = mode
        self._rng = rng or random.Random()
        self._bag: list[int] = []

    # ------------------------------------------------------------------ 载入
    def reload(
        self,
        folder: Path | str,
        saved_order: list[str] | None = None,
        hidden: list[str] | None = None,
    ) -> None:
        self.root = Path(folder)
        hidden_set = {str(h) for h in (hidden or [])}
        found = [p for p in scan_folder(self.root) if str(p.relative_to(self.root)) not in hidden_set]
        by_rel = {str(p.relative_to(self.root)): p for p in found}

        ordered: list[Path] = []
        if saved_order:
            for rel in saved_order:
                p = by_rel.pop(rel, None)
                if p is not None:
                    ordered.append(p)
        # 新增的文件按名字顺序追加到末尾
        rest = sorted(by_rel.values(), key=lambda p: natural_key(str(p.relative_to(self.root))))
        self.tracks = ordered + rest
        if self.tracks:
            self.index = min(self.index, len(self.tracks) - 1)
        else:
            self.index = 0
        self._bag.clear()

    def load_explicit(self, paths: list[Path] | list[str], keep_index: bool = False) -> None:
        """直接载入一串曲目（自定义歌单 / 收藏用），不扫描目录。"""
        old = self.index
        seen: set[str] = set()
        tracks: list[Path] = []
        for raw in paths:
            p = Path(raw)
            key = str(p).lower()
            if key in seen:
                continue
            seen.add(key)
            tracks.append(p)
        self.tracks = tracks
        if keep_index and tracks:
            self.index = min(old, len(tracks) - 1)
        else:
            self.index = 0
        self._bag.clear()

    def order_snapshot(self) -> list[str]:
        if not self.root:
            return []
        out = []
        for p in self.tracks:
            try:
                out.append(str(p.relative_to(self.root)))
            except ValueError:
                out.append(str(p))
        return out

    # ------------------------------------------------------------------ 查询
    @property
    def empty(self) -> bool:
        return not self.tracks

    def current(self) -> Path | None:
        if not self.tracks:
            return None
        self.index = max(0, min(self.index, len(self.tracks) - 1))
        return self.tracks[self.index]

    def label(self, i: int | None = None) -> str:
        p = self.tracks[i if i is not None else self.index] if self.tracks else None
        return pretty_name(p) if p else "（无歌曲）"

    def set_index(self, i: int) -> None:
        if not self.tracks:
            self.index = 0
            return
        self.index = max(0, min(int(i), len(self.tracks) - 1))

    # ------------------------------------------------------------------ 推进
    def _draw_shuffle(self) -> int:
        """洗牌袋：一轮内不重复。"""
        if not self._bag:
            self._bag = list(range(len(self.tracks)))
            self._rng.shuffle(self._bag)
            # 避免刚播完的那首成为下一首
            if len(self._bag) > 1 and self._bag[0] == self.index:
                self._bag.append(self._bag.pop(0))
        return self._bag.pop(0)

    def advance(self, natural_end: bool = True, keep_index_on_single_loop: bool = False) -> Path | None:
        """切到下一首。返回 None 表示列表已经放完（顺序播放模式）。"""
        if not self.tracks:
            return None

        if self.mode == "shuffle":
            self.index = self._draw_shuffle()
            return self.current()

        if self.mode == "loop_one" and natural_end and keep_index_on_single_loop:
            return self.current()

        if self.mode == "loop_all":
            self.index = (self.index + 1) % len(self.tracks)
            return self.current()

        if self.mode == "sequential":
            if self.index + 1 < len(self.tracks):
                self.index += 1
                return self.current()
            return None

        # loop_one：显式切歌时也往下走，否则点“下一首”会没反应
        self.index = (self.index + 1) % len(self.tracks)
        return self.current()

    def previous(self) -> Path | None:
        if not self.tracks:
            return None
        if self.mode == "shuffle":
            self.index = self._draw_shuffle()
        else:
            self.index = (self.index - 1) % len(self.tracks)
        return self.current()

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        if mode == "shuffle":
            self._bag.clear()

    def start_from_beginning(self) -> Path | None:
        """切歌单后按播放方式挑第一首。

        随机播放：从新歌单里随机挑一首；
        其它模式（顺序 / 列表循环 / 单曲循环）：从第一首开始。
        """
        if not self.tracks:
            return None
        if self.mode == "shuffle":
            self._bag.clear()
            self.index = self._rng.randrange(len(self.tracks))
        else:
            self.index = 0
        return self.current()
