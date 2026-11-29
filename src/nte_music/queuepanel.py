"""播放列表面板（仿网易云底部「播放列表」浮层）。

从播放条右侧的列表按钮弹出，显示当前歌单的曲目，点一行就切歌。
"""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import ttk

from .trackinfo import format_time

log = logging.getLogger(__name__)

BG = "#ffffff"
TEXT = "#2f2f2f"
SUB = "#9b9b9b"
ACCENT = "#ec4141"
LINE = "#e6e6e6"


class QueuePanel(tk.Toplevel):
    def __init__(self, app) -> None:
        super().__init__(app.ui.root)
        self.app = app
        self.alive = True
        self.title("播放列表")
        self.configure(bg=BG)
        try:
            self.transient(app.ui.root)
        except Exception:
            pass
        self._place_near_bar()
        self.protocol("WM_DELETE_WINDOW", self.close)

        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=14, pady=(10, 6))
        self.count_var = tk.StringVar(value="播放列表")
        tk.Label(head, textvariable=self.count_var, bg=BG, fg=TEXT,
                 font=("Microsoft YaHei UI", 11, "bold")).pack(side="left")
        ttk.Button(head, text="回到当前", command=self._jump_current).pack(side="right")

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        cols = ("idx", "title", "artist", "dur")
        self.tree = ttk.Treeview(body, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("idx", text="#")
        self.tree.heading("title", text="标题")
        self.tree.heading("artist", text="歌手")
        self.tree.heading("dur", text="时长")
        self.tree.column("idx", width=36, anchor="center", stretch=False)
        self.tree.column("title", width=210, anchor="w")
        self.tree.column("artist", width=110, anchor="w")
        self.tree.column("dur", width=56, anchor="center", stretch=False)
        self.tree.tag_configure("playing", foreground=ACCENT)
        sb = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda _e: self._play_selected())
        self.tree.bind("<Return>", lambda _e: self._play_selected())

        self.refresh()
        self._tick()

    # ------------------------------------------------------------------
    def _place_near_bar(self) -> None:
        try:
            root = self.app.ui.root
            rw, rh = root.winfo_width(), root.winfo_height()
            rx, ry = root.winfo_rootx(), root.winfo_rooty()
            w, h = 470, 520
            x = max(rx + 40, rx + rw - w - 26)
            y = max(ry + 40, ry + rh - h - 96)
            self.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            self.geometry("470x520")

    def refresh(self) -> None:
        pl = self.app.engine.playlist
        current = pl.current()
        self.tree.delete(*self.tree.get_children())
        keys: list[int] = []
        for i, path in enumerate(pl.tracks):
            info = self.app.track_info(path)
            is_current = path == current
            self.tree.insert(
                "", "end", iid=str(i),
                values=(i + 1, info.display_title, info.display_artist, info.duration_text),
                tags=("playing",) if is_current else (),
            )
            if is_current:
                keys.append(i)
        self.count_var.set(f"播放列表（{len(pl.tracks)}）")
        if keys:
            iid = str(keys[0])
            self.tree.selection_set(iid)
            self.tree.see(iid)

    def _play_selected(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        try:
            self.app.play_index(int(sel[0]))
        except Exception:
            return
        self.refresh()

    def _jump_current(self) -> None:
        pl = self.app.engine.playlist
        cur = pl.current()
        if cur is None:
            return
        try:
            self.app.play_index(pl.tracks.index(cur))
        except Exception:
            pass
        self.refresh()

    def _tick(self) -> None:
        if not self.alive:
            return
        try:
            if self.winfo_ismapped():
                self.refresh()
        except Exception:
            pass
        self.after(800, self._tick)

    def close(self) -> None:
        self.alive = False
        try:
            self.destroy()
        except Exception:
            pass