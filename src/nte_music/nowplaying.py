"""「正在播放」页：嵌在主窗口里（不再单独开窗）。

左边是旋转的黑胶，右边是曲目信息 + 逐行歌词，随播放进度高亮。
切换歌曲、播放/暂停用底部播放条；播放条右侧另有「播放列表」按钮，弹出当前队列。
"""

from __future__ import annotations

import logging
import tkinter as tk
from pathlib import Path

from PIL import Image, ImageDraw, ImageTk

from . import lyrics as lyrics_mod
from . import render
from .trackinfo import format_time

log = logging.getLogger(__name__)

BG = "#f7f7f8"
TEXT = "#2f2f2f"
SUB = "#9b9b9b"
ACCENT = "#ec4141"

DISC_SIZE = 268
FRAME_MS = 33        # 约 30fps：每帧实时旋转
DEG_PER_FRAME = 3.2  # ≈ 3.8 秒一圈


class NowPlayingView(tk.Frame):
    """放在主窗口内容区里的「正在播放」页。"""

    def __init__(self, parent, app) -> None:
        super().__init__(parent, bg=BG)
        self.app = app
        self._track: Path | None = None
        self._lines: list[lyrics_mod.LyricLine] = []
        self._active = -1
        self._ranges: list[tuple[str, str]] = []
        self._disc_base = None
        self._disc_photo = None
        self._angle = 0.0
        self._ratio = 0.0

        self._build()
        self._tick()
        self._spin()

    # ------------------------------------------------------------------ 界面
    def _build(self) -> None:
        # 顶部：收起按钮
        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", padx=18, pady=(10, 0))
        back = tk.Label(top, text="⌄", bg=BG, fg=SUB, cursor="hand2",
                        font=("Microsoft YaHei UI", 18, "bold"))
        back.pack(side="left")
        back.bind("<Button-1>", lambda _e: self.app.ui.show_page("playlist"))
        back.bind("<Enter>", lambda _e: back.configure(fg=TEXT))
        back.bind("<Leave>", lambda _e: back.configure(fg=SUB))
        tk.Label(top, text="正在播放", bg=BG, fg=SUB,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(8, 0))

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=22, pady=(4, 10))

        left = tk.Frame(body, bg=BG, width=DISC_SIZE + 20, height=DISC_SIZE)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        self.disc = tk.Canvas(left, width=DISC_SIZE, height=DISC_SIZE, bg=BG, highlightthickness=0)
        self.disc.pack(side="top", pady=(18, 0))
        self.disc_image = self.disc.create_image(DISC_SIZE // 2, DISC_SIZE // 2,
                                                 image=render.disc(DISC_SIZE, False, ACCENT, BG))

        right = tk.Frame(body, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=(26, 0))

        self.title_var = tk.StringVar(value="未在播放")
        tk.Label(right, textvariable=self.title_var, bg=BG, fg=TEXT, anchor="w",
                 font=("Microsoft YaHei UI", 18, "bold")).pack(fill="x")
        self.meta_var = tk.StringVar(value="")
        tk.Label(right, textvariable=self.meta_var, bg=BG, fg=SUB, anchor="w",
                 font=("Microsoft YaHei UI", 9)).pack(fill="x", pady=(6, 0))
        self.source_var = tk.StringVar(value="")
        tk.Label(right, textvariable=self.source_var, bg=BG, fg=SUB, anchor="w",
                 font=("Microsoft YaHei UI", 8)).pack(fill="x", pady=(2, 10))

        wrap = tk.Frame(right, bg=BG)
        wrap.pack(fill="both", expand=True)
        self.text = tk.Text(wrap, bg=BG, fg=SUB, relief="flat", wrap="word", bd=0,
                            highlightthickness=0, padx=4, pady=4, cursor="arrow",
                            font=("Microsoft YaHei UI", 10), spacing1=6, spacing3=6)
        self.text.pack(side="left", fill="both", expand=True)
        self.text.configure(state="disabled")
        self.text.tag_configure("active", foreground=ACCENT,
                                font=("Microsoft YaHei UI", 11, "bold"))

        bottom = tk.Frame(self, bg=BG)
        bottom.pack(fill="x", padx=22, pady=(0, 10))
        self.time_var = tk.StringVar(value="00:00 / 00:00")
        tk.Label(bottom, textvariable=self.time_var, bg=BG, fg=SUB,
                 font=("Consolas", 9), width=13, anchor="w").pack(side="left")
        self.progress = tk.Canvas(bottom, height=12, bg=BG, highlightthickness=0)
        self.progress.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.progress.bind("<Configure>", lambda _e: self._draw_progress())

    # ------------------------------------------------------------------ 刷新
    def _tick(self) -> None:
        try:
            if self.winfo_ismapped():
                self._refresh()
        except Exception:
            log.debug("刷新播放详情失败", exc_info=True)
        self.after(250, self._tick)

    def _refresh(self) -> None:
        engine = self.app.engine
        track = engine.playlist.current()
        if track != self._track:
            self._load_track(track)
        elif track is not None and not getattr(self, "_disc_art_base", None):
            # 上次取封面失败（文件一时被占用等），这里补一次
            if self.app.cover_path(track) is not None:
                self._prepare_disc(track)
        pos = engine.player.position_sec()
        info = self.app.track_info(track) if track is not None else None
        dur = info.duration if info else 0.0
        if dur:
            self.time_var.set(f"{format_time(min(pos, dur))} / {format_time(dur)}")
        self._draw_progress(pos / dur if dur else 0.0)
        self._update_highlight(pos)

    def _load_track(self, track: Path | None) -> None:
        self._track = track
        self._active = -1
        if track is None:
            self.title_var.set("未在播放")
            self.meta_var.set("")
            self.source_var.set("")
            self._set_lyrics([])
            self._prepare_disc(None)
            return

        info = self.app.track_info(track)
        self.title_var.set(info.display_title)
        self.meta_var.set(f"{info.display_artist}　·　{info.album or '—'}　·　{info.duration_text}")
        self._prepare_disc(track)

        lines, source = lyrics_mod.load(track)
        self.source_var.set(f"歌词来源：{source}" if source else "")
        self._set_lyrics(lines)
    # ------------------------------------------------------------------ 黑胶
    def _cover_photo(self, track: Path):
        cover = self.app.cover_path(track)
        if cover is None:
            return None
        try:
            img = Image.open(cover).convert("RGB")
            w, h = img.size
            side = min(w, h)
            img = img.crop(((w - side) // 2, (h - side) // 2,
                            (w - side) // 2 + side, (h - side) // 2 + side))
            return img.resize((int(DISC_SIZE * 0.62), int(DISC_SIZE * 0.62)), Image.LANCZOS)
        except Exception:
            return None

    def _prepare_disc(self, track: Path | None) -> None:
        """底盘静态（抗锯齿画一次）+ 只有封面圆片在转。

        整张盘一起转的话，每次旋转都会让最外圈的黑边重新采样，边缘会闪、会有锯齿。
        把「黑盘 + 中心孔」固定住、只转中间的封面，边缘就永远是平滑的，
        顺带每帧只需旋转 166px（约 2ms），比转整张快一倍。
        """
        self._disc_base = None
        self._disc_photo = None
        self._angle = 0.0
        self.disc.delete("all")

        art = self._cover_photo(track) if track is not None else None
        if art is None:
            self.disc_image = self.disc.create_image(0, 0, anchor="nw",
                                                     image=render.disc(DISC_SIZE, True, ACCENT, BG))
            return

        scale = 4
        big = DISC_SIZE * scale
        # 黑盘（4 倍绘制再缩小，边缘才有灰度过渡）
        vinyl = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        d = ImageDraw.Draw(vinyl)
        d.ellipse([0, 0, big - 1, big - 1], fill=(28, 28, 28, 255))
        # 一圈圈细纹，模拟黑胶的沟槽（颜色压得很低，只在近处看得出来）
        c = big // 2
        r = int(big * 0.47)
        while r > int(big * 0.31):
            d.ellipse([c - r, c - r, c + r, c + r], outline=(35, 35, 35, 255), width=max(1, scale // 2))
            r -= int(big * 0.012)
        bg_photo = ImageTk.PhotoImage(vinyl.resize((DISC_SIZE, DISC_SIZE), Image.LANCZOS))

        # 封面圆片（同样是 4 倍遮罩后缩小）
        art_size = art.size[0]
        art_big = art.resize((art_size * scale, art_size * scale), Image.LANCZOS)
        mask = Image.new("L", art_big.size, 0)
        ImageDraw.Draw(mask).ellipse([0, 0, art_big.size[0] - 1, art_big.size[1] - 1], fill=255)
        art_rgba = art_big.convert("RGBA")
        art_rgba.putalpha(mask)
        art_photo = ImageTk.PhotoImage(art_rgba.resize((art_size, art_size), Image.LANCZOS))

        offset = (DISC_SIZE - art_size) // 2
        self.disc.create_image(0, 0, anchor="nw", image=bg_photo)
        self._disc_art_item = self.disc.create_image(offset, offset, anchor="nw", image=art_photo)

        # 中心孔（画在最上层，不跟着转）
        hole = int(DISC_SIZE * 0.0225)
        hole_big = Image.new("RGBA", (hole * 2 * scale,) * 2, (0, 0, 0, 0))
        ImageDraw.Draw(hole_big).ellipse([0, 0, hole * 2 * scale - 1, hole * 2 * scale - 1],
                                         fill=(20, 20, 20, 255))
        hole_photo = ImageTk.PhotoImage(hole_big.resize((hole * 2, hole * 2), Image.LANCZOS))
        c = DISC_SIZE // 2
        self.disc.create_image(c - hole, c - hole, anchor="nw", image=hole_photo)

        # 引用要留住，否则会被 GC 掉变白块
        self._disc_bg_photo = bg_photo
        self._disc_hole_photo = hole_photo
        self._disc_art_photo = art_photo
        self._disc_art_base = art_rgba.resize((art_size, art_size), Image.LANCZOS)
        self._disc_base = True          # 标记：有内容可转

    def _spin(self) -> None:
        try:
            if getattr(self, "_disc_art_base", None) is not None and self.winfo_ismapped() \
                    and self.app.engine.player.is_playing:
                self._angle = (self._angle + DEG_PER_FRAME) % 360.0
                rotated = self._disc_art_base.rotate(-self._angle, resample=Image.BICUBIC)
                self._disc_art_photo.paste(rotated)
        except Exception:
            log.debug("黑胶旋转失败", exc_info=True)
        self.after(FRAME_MS, self._spin)

    # ------------------------------------------------------------------ 歌词
    def _set_lyrics(self, lines) -> None:
        self._lines = lines
        self._ranges = []
        self._active = -1
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        if not lines:
            self.text.insert("end", "没有找到歌词。\n\n"
                                    "把同名的 .lrc 文件放在歌曲旁边即可显示；\n"
                                    "也支持读取 mp3 内嵌的歌词（USLT / SYLT）。")
        else:
            for line in lines:
                start = self.text.index("end-1c")
                self.text.insert("end", line.text + "\n")
                end = self.text.index("end-1c")
                self._ranges.append((start, end))
        self.text.configure(state="disabled")

    def _update_highlight(self, pos: float) -> None:
        if not self._lines:
            return
        idx = -1
        for i, line in enumerate(self._lines):
            if line.time is None:
                return
            if line.time <= pos + 0.2:
                idx = i
            else:
                break
        if idx == self._active:
            return
        if 0 <= self._active < len(self._ranges):
            start, end = self._ranges[self._active]
            self.text.tag_remove("active", start, end)
        self._active = idx
        if 0 <= idx < len(self._ranges):
            start, end = self._ranges[idx]
            self.text.tag_add("active", start, end)
            self.text.see(start)
            self.text.yview_scroll(-7, "units")

    # ------------------------------------------------------------------ 进度
    def _draw_progress(self, ratio: float | None = None) -> None:
        c = self.progress
        w = c.winfo_width() or 300
        if ratio is not None:
            self._ratio = max(0.0, min(1.0, ratio))
        c.delete("all")
        cy = 6
        c.create_rectangle(0, cy - 2, w, cy + 2, fill="#e8e8e8", outline="")
        filled = self._ratio * w
        if filled > 0:
            c.create_rectangle(0, cy - 2, filled, cy + 2, fill=ACCENT, outline="")
