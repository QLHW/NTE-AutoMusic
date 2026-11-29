"""主界面：网易云音乐风格。

布局：
    ┌─────────────────────────────────────────────┐
    │ 顶栏  异环·车载音乐            状态胶囊  ⚙   │
    ├───────┬─────────────────────────────────────┤
    │ 侧边栏 │  内容区（歌单 / 检测 / 设置 / 日志）  │
    │ 我的歌单│                                     │
    │ 行车检测│                                     │
    │ 设置   │                                     │
    │ 日志   │                                     │
    ├───────┴─────────────────────────────────────┤
    │ 播放条  封面 歌名/歌手  ⏮ ▶ ⏭  进度 模式 音量 │
    └─────────────────────────────────────────────┘
"""

from __future__ import annotations

import logging
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

import cv2
import numpy as np
from PIL import Image, ImageTk

from . import autostart
from . import render
from . import i18n
from . import shortcuts
from . import __version__
from .calib import crop_and_roi
from .config import CAPTURE_BACKEND_LABELS, PLAY_MODE_LABELS
from .imgio import imread, imwrite
from .paths import captures_dir, show_request_path, templates_dir
from .trackinfo import format_time

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- 配色（参考网易云）
BG = "#f5f6f7"
CARD = "#ffffff"
SIDEBAR = "#ededed"
SIDEBAR_HOVER = "#e3e3e3"
SIDEBAR_ACTIVE = "#ffffff"
LINE = "#e6e6e6"
TEXT = "#2f2f2f"
SUB = "#9b9b9b"
ACCENT = "#ec4141"
ACCENT_DARK = "#d63b3b"
GREEN = "#2bb673"
ORANGE = "#f0a020"

MODE_LABEL_TO_KEY = {v: k for k, v in PLAY_MODE_LABELS.items()}
BACKEND_LABEL_TO_KEY = {v: k for k, v in CAPTURE_BACKEND_LABELS.items()}

NAV_ITEMS = [
    ("detect", "🎯", "行车检测"),
    ("train", "🧪", "训练"),
    ("keys", "⌨", "快捷键"),
    ("settings", "⚙", "设置"),
    ("log", "📄", "运行日志"),
]


class CanvasSlider(tk.Canvas):
    """自己画的细长滑块（ttk.Scale 在浅色主题下常常看不清）。"""

    def __init__(self, parent, variable, lo: float, hi: float, length: int = 250,
                 bg: str = CARD, step: float | None = None, height: int = 18):
        super().__init__(parent, width=length, height=height, bg=bg,
                         highlightthickness=0, cursor="hand2")
        self.var = variable
        self.lo = float(lo)
        self.hi = float(hi)
        self.length = length
        self.step = step
        self._bg = bg
        self.bind("<Button-1>", self._set_from_event)
        self.bind("<B1-Motion>", self._set_from_event)
        self.bind("<Configure>", lambda _e: self._redraw())
        try:
            variable.trace_add("write", lambda *_: self._redraw())
        except Exception:
            pass
        self._redraw()

    def _value(self) -> float:
        try:
            return float(self.var.get())
        except Exception:
            return self.lo

    def _set_from_event(self, event) -> None:
        width = self.winfo_width() or self.length
        margin = 7
        ratio = (event.x - margin) / max(1, width - margin * 2)
        ratio = min(1.0, max(0.0, ratio))
        value = self.lo + ratio * (self.hi - self.lo)
        if self.step:
            value = round(value / self.step) * self.step
            value = round(value, 4)
        self.var.set(value)

    def _redraw(self) -> None:
        self.delete("all")
        width = self.winfo_width() or self.length
        if width <= 4:
            width = self.length
        height = int(self["height"])
        margin = 7
        y = height / 2
        span = (self.hi - self.lo) or 1.0
        ratio = min(1.0, max(0.0, (self._value() - self.lo) / span))
        x = margin + ratio * (width - margin * 2)
        self.create_line(margin, y, width - margin, y, fill="#e4e4e4", width=4, capstyle="round")
        self.create_line(margin, y, x, y, fill=ACCENT, width=4, capstyle="round")
        self.create_oval(x - 6, y - 6, x + 6, y + 6, fill="#ffffff", outline=ACCENT, width=2)


class _Stepper(tk.Frame):
    """小步进器：− [值] +。

    不用原生 Spinbox —— 在这台机器上它会被创建、有几何尺寸，但画不出来
    （和之前 ttk.Scale / ttk.Checkbutton 一个毛病），所以用三个普通控件拼。
    """

    def __init__(self, parent, var: tk.IntVar, lo: int = 0, hi: int = 5, bg: str = CARD):
        super().__init__(parent, bg=bg)
        self.var = var
        self.lo = lo
        self.hi = hi
        common = dict(relief="flat", bg="#f2f2f2", fg=TEXT, activebackground="#e4e4e4",
                      bd=0, highlightthickness=0, width=2, font=("Microsoft YaHei UI", 9))
        tk.Button(self, text="−", command=lambda: self._step(-1), **common).pack(side="left")
        tk.Label(self, textvariable=var, width=2, bg=bg, fg=TEXT,
                 font=("Consolas", 10)).pack(side="left")
        tk.Button(self, text="+", command=lambda: self._step(1), **common).pack(side="left")

    def _step(self, delta: int) -> None:
        try:
            value = int(self.var.get()) + delta
        except Exception:
            value = self.lo
        self.var.set(max(self.lo, min(self.hi, value)))


class LogHandler(logging.Handler):
    def __init__(self, widget: tk.Text):
        super().__init__()
        self.widget = widget

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self.widget.configure(state="normal")
            self.widget.insert("end", msg + "\n")
            lines = int(self.widget.index("end-1c").split(".")[0])
            if lines > 1500:
                self.widget.delete("1.0", f"{lines - 1200}.0")
            self.widget.see("end")
            self.widget.configure(state="disabled")
        except Exception:
            pass


class Ui:
    def __init__(self, app) -> None:
        self.app = app
        self.root = tk.Tk()
        self.root.title(f"异环 · 车载音乐  v{__version__}")
        self.root.configure(bg=BG)
        self.root.geometry("1120x820")
        self.root.minsize(1000, 740)
        try:
            ico = render.window_icon_path()
            if ico is not None:
                self.root.iconbitmap(default=str(ico))
        except Exception:
            pass

        self._closing = False
        self._syncing = False
        self._slider_meta: list = []
        self._nav_buttons: dict[str, dict] = {}
        self._current_page = "playlist"
        self._filter = ""
        self._rows: list[Path] = []
        self._search_job = None
        self._last_play_state = None

        self._setup_style()
        self._build_topbar()
        self._build_playerbar()      # 先占住底部
        self._build_body()
        self.show_page("playlist")

        self._install_log_handler()
        self.root.report_callback_exception = self._on_tk_error
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(200, self._tick)

    def _on_tk_error(self, exc_type, exc_value, exc_tb) -> None:
        """界面回调里出的错不要让它把程序带崩。

        打包成 windowed 后没有 stderr，Tk 默认的异常汇报会再抛 OSError(22)，
        直接把进程干掉——所以这里自己接管，只记日志 + 弹个提示。
        """
        log.error("界面回调异常", exc_info=(exc_type, exc_value, exc_tb))
        try:
            messagebox.showerror(
                "出错了",
                f"{exc_type.__name__}: {exc_value}\n\n详细信息见「运行日志」页，程序还能继续用。",
            )
        except Exception:
            pass

    # ------------------------------------------------------------------ 样式
    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        self.root.option_add("*Font", ("Microsoft YaHei UI", 9))

        style.configure(".", background=BG, foreground=TEXT)
        style.configure("TFrame", background=CARD)
        style.configure("Bg.TFrame", background=BG)
        style.configure("TLabel", background=CARD, foreground=TEXT)
        style.configure("Sub.TLabel", background=CARD, foreground=SUB)
        style.configure("Bg.TLabel", background=BG, foreground=TEXT)
        style.configure("Title.TLabel", background=CARD, foreground=TEXT, font=("Microsoft YaHei UI", 16, "bold"))

        style.configure("TButton", padding=(12, 5), background="#f2f2f2", foreground=TEXT, borderwidth=0)
        style.map("TButton", background=[("active", "#e8e8e8")])
        style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff", font=("Microsoft YaHei UI", 9, "bold"))
        style.map("Accent.TButton", background=[("active", ACCENT_DARK)])

        style.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT,
                        rowheight=34, borderwidth=0, font=("Microsoft YaHei UI", 9))
        style.configure("Treeview.Heading", background="#fafafa", foreground=SUB, borderwidth=0,
                        font=("Microsoft YaHei UI", 9))
        style.map("Treeview", background=[("selected", "#fde8e8")], foreground=[("selected", ACCENT)])
        style.map("Treeview.Heading", background=[("active", "#f2f2f2")])

        style.configure("TEntry", fieldbackground="#f6f6f6", foreground=TEXT, borderwidth=0, insertcolor=TEXT)
        style.configure("TCombobox", fieldbackground="#f6f6f6", foreground=TEXT, arrowcolor=SUB)
        style.map("TCombobox", fieldbackground=[("readonly", "#f6f6f6")], foreground=[("readonly", TEXT)])
        self.root.option_add("*TCombobox*Listbox.background", CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", "#fde8e8")
        self.root.option_add("*TCombobox*Listbox.selectForeground", ACCENT)
        style.configure("TCheckbutton", background=CARD, foreground=TEXT)
        style.configure("TRadiobutton", background=CARD, foreground=TEXT)
        style.configure("TScale", background=CARD, troughcolor="#e6e6e6")

    # ------------------------------------------------------------------ 顶栏
    def _build_topbar(self) -> None:
        bar = tk.Frame(self.root, bg=CARD, height=54, highlightthickness=1, highlightbackground=LINE)
        bar.pack(side="top", fill="x")
        bar.pack_propagate(False)

        logo = tk.Label(bar, bg=CARD, bd=0, highlightthickness=0,
                        image=render.app_logo(32))
        logo.pack(side="left", padx=(14, 8))

        tk.Label(bar, text="异环 · 车载音乐", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 12, "bold")).pack(side="left")
        tk.Label(bar, text="开车自动播放", bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(8, 0), pady=(4, 0))

        # 右侧：状态胶囊
        self._dot_color = None
        self.status_dot = tk.Label(bar, bg=CARD, bd=0, highlightthickness=0,
                                   image=render.dot(10, SUB))
        self.status_dot.pack(side="right", padx=(0, 10), pady=(20, 0))

        self.status_var = tk.StringVar(value="初始化…")
        self.status_label = tk.Label(bar, textvariable=self.status_var, bg=CARD, fg=SUB,
                                     font=("Microsoft YaHei UI", 9))
        self.status_label.pack(side="right", padx=(0, 4))

        self.backend_var = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.backend_var, bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8)).pack(side="right", padx=(0, 18))

        ttk.Button(bar, text="隐藏到托盘", command=self.hide).pack(side="right", padx=(0, 10), pady=10)

    # ------------------------------------------------------------------ 主体
    def _scrollwrap(self, page) -> tk.Frame:
        """把整页放进可滚动容器，返回真正用来放内容的内层 Frame。"""
        canvas = tk.Canvas(page, bg=CARD, highlightthickness=0, bd=0)
        bar = ttk.Scrollbar(page, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(canvas, bg=CARD)
        win = canvas.create_window((0, 0), window=inner, anchor="nw")

        def _resize(event) -> None:
            canvas.itemconfigure(win, width=event.width)

        def _region(_event=None) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))

        canvas.bind("<Configure>", _resize)
        inner.bind("<Configure>", _region)
        setattr(page, "_scroll_canvas", canvas)
        setattr(page, "_scroll_inner", inner)
        return inner

    def _bind_wheel(self, widget, canvas) -> None:
        """页面里所有控件滚轮都能滚动（只在指针位于本页时生效）。"""

        def _wheel(event) -> str:
            try:
                delta = int(-1 * (event.delta / 120))
                canvas.yview_scroll(delta, "units")
            except Exception:
                pass
            return "break"

        stack = [widget]
        while stack:
            cur = stack.pop()
            try:
                cur.bind("<MouseWheel>", _wheel, add="+")
            except Exception:
                pass
            try:
                stack.extend(cur.winfo_children())
            except Exception:
                pass

    def _build_body(self) -> None:
        body = tk.Frame(self.root, bg=BG)
        body.pack(side="top", fill="both", expand=True)

        # 侧边栏
        side = tk.Frame(body, bg=SIDEBAR, width=186)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)

        tk.Label(side, text="我的音乐", bg=SIDEBAR, fg=SUB,
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=18, pady=(18, 6))

        # 歌单区（全部歌曲 / 收藏 / 自建歌单），内容动态重建
        self.pl_sidebar = tk.Frame(side, bg=SIDEBAR)
        self.pl_sidebar.pack(fill="x")
        self._pl_rows: dict[str, dict] = {}

        tk.Label(side, text="工具", bg=SIDEBAR, fg=SUB,
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=18, pady=(12, 4))

        for key, icon, label in NAV_ITEMS:
            row = tk.Frame(side, bg=SIDEBAR, height=40)
            row.pack(fill="x")
            row.pack_propagate(False)
            bar_ind = tk.Frame(row, bg=SIDEBAR, width=3)
            bar_ind.pack(side="left", fill="y")
            icon_lbl = tk.Label(row, text=icon, bg=SIDEBAR, fg=TEXT, font=("Microsoft YaHei UI", 11))
            icon_lbl.pack(side="left", padx=(14, 8))
            text_lbl = tk.Label(row, text=label, bg=SIDEBAR, fg=TEXT, font=("Microsoft YaHei UI", 10))
            text_lbl.pack(side="left")

            widgets = (row, icon_lbl, text_lbl)
            for w in widgets + (bar_ind,):
                w.bind("<Button-1>", lambda _e, k=key: self.show_page(k))
                w.bind("<Enter>", lambda _e, k=key: self._nav_hover(k, True))
                w.bind("<Leave>", lambda _e, k=key: self._nav_hover(k, False))
            self._nav_buttons[key] = {"row": row, "icon": icon_lbl, "text": text_lbl, "ind": bar_ind}

        tk.Frame(side, bg=SIDEBAR).pack(fill="both", expand=True)

        self.side_info = tk.StringVar(value="")
        tk.Label(side, textvariable=self.side_info, bg=SIDEBAR, fg=SUB,
                 font=("Microsoft YaHei UI", 8), justify="left", anchor="w").pack(
            fill="x", padx=16, pady=(0, 14))

        # 内容区
        self.content = tk.Frame(body, bg=CARD, highlightthickness=1, highlightbackground=LINE)
        self.content.pack(side="left", fill="both", expand=True)

        self.pages: dict[str, tk.Frame] = {}
        self.pages["playlist"] = tk.Frame(self.content, bg=CARD)
        self.pages["nowplaying"] = tk.Frame(self.content, bg="#f7f7f8")
        self.pages["detect"] = tk.Frame(self.content, bg=CARD)
        self.pages["train"] = tk.Frame(self.content, bg=CARD)
        self.pages["keys"] = tk.Frame(self.content, bg=CARD)
        self.pages["settings"] = tk.Frame(self.content, bg=CARD)
        self.pages["log"] = tk.Frame(self.content, bg=CARD)

        # 快捷键状态要在建页面之前就绪（快捷键页建完会立即刷新一次）
        self._capture_action: str | None = None
        self._capture_g_action: str | None = None
        self._combo_to_action: dict[str, str] = {}

        self._build_page_playlist(self.pages["playlist"])
        from .nowplaying import NowPlayingView

        self.np_view = NowPlayingView(self.pages["nowplaying"], self.app)
        self.np_view.pack(fill="both", expand=True)
        # 长页面（检测/训练/快捷键/设置）放进可滚动容器，窗口矮时能下拉
        for _name, _builder in (
            ("detect", self._build_page_detect),
            ("train", self._build_page_train),
            ("keys", self._build_page_keys),
            ("settings", self._build_page_settings),
        ):
            _page = self.pages[_name]
            _inner = self._scrollwrap(_page)
            _builder(_inner)
            _canvas = getattr(_page, "_scroll_canvas", None)
            if _canvas is not None:
                self._bind_wheel(_inner, _canvas)
        self._build_page_log(self.pages["log"])

        # 全局按键：先给「录制中」用，其余按配置分发
        # 本地快捷键：用自定义 bindtag 抢在控件类绑定之前，
        # 否则焦点在按钮/单选上时，空格和方向键会被控件自己吃掉，看起来「快捷键不生效」
        self.root.bind_class("AppShortcut", "<KeyPress>", self._on_key)
        for w in self._all_widgets(self.root):
            try:
                tags = w.bindtags()
                if "AppShortcut" not in tags:
                    w.bindtags(("AppShortcut",) + tags)
            except Exception:
                pass

        # 界面语言：按配置选中文/英文，再把静态文本换一遍
        try:
            i18n.set_language(str(self.app.config.get("language") or "zh"))
            i18n.apply_to_tree(self.root)
            if i18n.is_en():
                self.root.title(f"{i18n.tr('异环 · 车载音乐')}  v{__version__}")
        except Exception:
            log.debug("应用界面语言失败", exc_info=True)

        # 快捷键映射必须在这里就绪：用户没打开过快捷键页也要能用
        try:
            self._refresh_hotkey_rows()
            self._refresh_gkey_rows()
        except Exception:
            log.debug("初始化快捷键状态失败", exc_info=True)

    def _nav_hover(self, key: str, entering: bool) -> None:
        if key == self._current_page:
            return
        bg = SIDEBAR_HOVER if entering else SIDEBAR
        info = self._nav_buttons[key]
        info["row"].configure(bg=bg)
        info["icon"].configure(bg=bg)
        info["text"].configure(bg=bg)

    def show_page(self, key: str) -> None:
        if key not in self.pages:
            return
        for page in self.pages.values():
            page.pack_forget()
        self.pages[key].pack(fill="both", expand=True)
        self._current_page = key
        for k, info in self._nav_buttons.items():
            active = k == key
            bg = SIDEBAR_ACTIVE if active else SIDEBAR
            info["row"].configure(bg=bg)
            info["icon"].configure(bg=bg, fg=ACCENT if active else TEXT)
            info["text"].configure(bg=bg, fg=ACCENT if active else TEXT,
                                   font=("Microsoft YaHei UI", 10, "bold" if active else "normal"))
            info["ind"].configure(bg=ACCENT if active else SIDEBAR)
        if key == "playlist":
            self.refresh_playlist_view()
        if key == "keys":
            # 每次进快捷键页都重新读一遍状态（全局键注册是异步的）
            try:
                self._refresh_hotkey_rows()
                self._refresh_gkey_rows()
                self.root.after(1200, self._refresh_gkey_rows)
            except Exception:
                pass
            self.refresh_playlist_sidebar()
        elif key == "train":
            self._refresh_train_counts()
            self._update_variant_label()

    # ------------------------------------------------------------------ 侧栏歌单
    def refresh_playlist_sidebar(self) -> None:
        if not hasattr(self, "pl_sidebar"):
            return
        for child in self.pl_sidebar.winfo_children():
            child.destroy()
        self._pl_rows = {}
        active = self.app.active_playlist()

        def add(key: str, icon: str, name: str, removable: bool = False) -> None:
            row = tk.Frame(self.pl_sidebar, bg=SIDEBAR, height=34)
            row.pack(fill="x")
            row.pack_propagate(False)
            ind = tk.Frame(row, bg=SIDEBAR, width=3)
            ind.pack(side="left", fill="y")
            icon_lbl = tk.Label(row, text=icon, bg=SIDEBAR, fg=TEXT, font=("Microsoft YaHei UI", 10))
            icon_lbl.pack(side="left", padx=(13, 7))
            text_lbl = tk.Label(row, text=name, bg=SIDEBAR, fg=TEXT, anchor="w",
                                font=("Microsoft YaHei UI", 9))
            text_lbl.pack(side="left", fill="x", expand=True, padx=(0, 6))
            is_active = key == active
            bg = SIDEBAR_ACTIVE if is_active else SIDEBAR
            for w in (row, icon_lbl, text_lbl, ind):
                w.configure(bg=bg)
                w.bind("<Button-1>", lambda _e, k=key: self._open_playlist(k))
                w.bind("<Button-3>", lambda e, k=key, r=removable: self._playlist_row_menu(e, k, r))
                w.bind("<Enter>", lambda _e, k=key: self._pl_hover(k, True))
                w.bind("<Leave>", lambda _e, k=key: self._pl_hover(k, False))
            if is_active:
                icon_lbl.configure(fg=ACCENT)
                text_lbl.configure(fg=ACCENT, font=("Microsoft YaHei UI", 9, "bold"))
                ind.configure(bg=ACCENT)
            self._pl_rows[key] = {"row": row, "icon": icon_lbl, "text": text_lbl,
                                  "ind": ind, "active": is_active}

        add("all", "🎵", "全部歌曲")
        add("favorites", "♥", "我的收藏")

        tk.Label(self.pl_sidebar, text="创建的歌单", bg=SIDEBAR, fg=SUB,
                 font=("Microsoft YaHei UI", 8)).pack(anchor="w", padx=18, pady=(8, 2))
        for entry in self.app.playlists():
            add(str(entry.get("id")), "♪", str(entry.get("name") or "未命名歌单"), removable=True)

        plus = tk.Label(self.pl_sidebar, text="＋ 新建歌单", bg=SIDEBAR, fg=SUB, anchor="w",
                        font=("Microsoft YaHei UI", 9), cursor="hand2")
        plus.pack(fill="x", padx=(22, 0), pady=(4, 2))
        plus.bind("<Button-1>", lambda _e: self._new_playlist_dialog())
        plus.bind("<Enter>", lambda _e: plus.configure(fg=ACCENT))
        plus.bind("<Leave>", lambda _e: plus.configure(fg=SUB))

    def _pl_hover(self, key: str, entering: bool) -> None:
        info = self._pl_rows.get(key)
        if not info or info.get("active"):
            return
        bg = SIDEBAR_HOVER if entering else SIDEBAR
        for w in (info["row"], info["icon"], info["text"]):
            w.configure(bg=bg)

    def _open_playlist(self, key: str) -> None:
        self.app.switch_playlist(key)
        self.show_page("playlist")

    def _playlist_row_menu(self, event, key: str, removable: bool) -> None:
        m = tk.Menu(self.root, tearoff=0, font=("Microsoft YaHei UI", 9))
        m.add_command(label="打开", command=lambda: self._open_playlist(key))
        if removable:
            m.add_separator()
            m.add_command(label="重命名…", command=lambda: self._rename_playlist_dialog(key))
            m.add_command(label="删除歌单", command=lambda: self._delete_playlist_dialog(key))
        try:
            m.tk_popup(event.x_root, event.y_root)
        finally:
            m.grab_release()

    def _new_playlist_dialog(self) -> None:
        name = simpledialog.askstring("新建歌单", "歌单名字：", parent=self.root)
        if name is None:
            return
        key = self.app.create_playlist(name)
        self.app.switch_playlist(key)
        self.show_page("playlist")

    def _add_songs_dialog(self) -> None:
        """往当前歌单里挑歌：列出「全部歌曲」，多选后一次加入。"""
        key = str(self.app.active_playlist())
        if not key.startswith("pl_"):
            messagebox.showinfo("添加歌曲", "先选中一个自建歌单，再点「＋ 添加歌曲」。")
            return

        pl = self.app.engine.playlist
        existing = {p for p in pl.tracks}
        all_tracks = list(self.app.engine.playlist.tracks)   # 当前可见范围
        # 用「全部歌曲」作为来源，而不是当前歌单
        try:
            all_tracks = list(self.app.all_tracks())
        except Exception:
            pass

        win = tk.Toplevel(self.root)
        win.title(f"添加歌曲到「{self.app.playlist_name(key)}」")
        win.configure(bg=CARD)
        win.transient(self.root)
        win.geometry("560x460")
        win.grab_set()

        tip = tk.StringVar(value=f"全部歌曲 {len(all_tracks)} 首，勾选后点「加入歌单」")
        top = tk.Frame(win, bg=CARD)
        top.pack(fill="x", padx=14, pady=(12, 6))
        tk.Label(top, textvariable=tip, bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        search = tk.StringVar()
        tk.Entry(top, textvariable=search, bg="#f6f6f6", relief="flat", width=16).pack(side="right")

        # 底部按钮栏先 pack（side=bottom），否则中间那棵树 expand 会把按钮挤没
        bar = tk.Frame(win, bg=CARD)
        bar.pack(side="bottom", fill="x", padx=14, pady=10)
        btn_add = ttk.Button(bar, text="加入歌单", style="Accent.TButton")
        btn_add.pack(side="right")
        ttk.Button(bar, text="取消", command=win.destroy).pack(side="right", padx=(0, 8))
        btn_all = ttk.Button(bar, text="全选")
        btn_all.pack(side="left")

        wrap = tk.Frame(win, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=14)
        tree = ttk.Treeview(wrap, columns=("title", "artist", "state"), show="headings",
                            selectmode="extended", height=12)
        tree.heading("title", text="标题")
        tree.heading("artist", text="歌手")
        tree.heading("state", text="状态")
        tree.column("title", width=260)
        tree.column("artist", width=150)
        tree.column("state", width=70, anchor="center")
        sb = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        shown: list = []

        def refresh(*_a) -> None:
            needle = search.get().strip().lower()
            tree.delete(*tree.get_children())
            shown.clear()
            for path in all_tracks:
                info = self.app.track_info(path)
                text = f"{info.display_title} {info.display_artist} {path.name}".lower()
                if needle and needle not in text:
                    continue
                already = path in existing
                tree.insert("", "end", iid=str(len(shown)),
                            values=(info.display_title, info.display_artist,
                                    "已在歌单" if already else ""),
                            tags=("in_pl",) if already else ())
                shown.append(path)
            tip.set(f"显示 {len(shown)} 首（共 {len(all_tracks)} 首）")

        tree.tag_configure("in_pl", foreground=SUB)
        search.trace_add("write", refresh)

        def do_add(*_a) -> None:
            picked = [shown[int(i)] for i in tree.selection() if i.isdigit()]
            picked = [p for p in picked if p not in existing]
            if not picked:
                messagebox.showinfo("添加歌曲", "没有选中新歌。", parent=win)
                return
            added = self.app.add_to_playlist(key, picked)
            self.pl_hint.set(f"已加入 {added} 首到「{self.app.playlist_name(key)}」")
            win.destroy()
            self.refresh_playlist_view()

        btn_add.configure(command=do_add)
        btn_all.configure(command=lambda: tree.selection_set(tree.get_children()))

        refresh()
        tree.bind("<Double-1>", lambda _e: do_add())

    def _rename_playlist_dialog(self, key: str) -> None:
        from tkinter import simpledialog as _sd

        name = _sd.askstring("重命名歌单", "新的名字：", initialvalue=self.app.playlist_name(key),
                             parent=self.root)
        if name:
            self.app.rename_playlist(key, name)

    def _delete_playlist_dialog(self, key: str) -> None:
        if not messagebox.askyesno("删除歌单", f"删除「{self.app.playlist_name(key)}」？\n（只删歌单，不动文件）"):
            return
        self.app.delete_playlist(key)
        self.show_page("playlist")

    # ------------------------------------------------------------------ 歌单页
    def _build_page_playlist(self, page: tk.Frame) -> None:
        head = tk.Frame(page, bg=CARD)
        head.pack(fill="x", padx=24, pady=(18, 6))

        self.pl_title = tk.StringVar(value="全部歌曲")
        tk.Label(head, textvariable=self.pl_title, bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 17, "bold")).pack(side="left")
        self.pl_count = tk.StringVar(value="共 0 首")
        tk.Label(head, textvariable=self.pl_count, bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(10, 0), pady=(6, 0))

        # 搜索框
        search_wrap = tk.Frame(head, bg="#f6f6f6")
        search_wrap.pack(side="right", padx=(8, 0))
        tk.Label(search_wrap, text="🔍", bg="#f6f6f6", fg=SUB).pack(side="left", padx=(8, 0))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._on_search())
        entry = tk.Entry(search_wrap, textvariable=self.search_var, bg="#f6f6f6", fg=TEXT,
                         relief="flat", width=16, insertbackground=TEXT)
        entry.pack(side="left", padx=(4, 8), pady=4)

        ttk.Button(head, text="打开文件夹", command=self.app.open_music_folder).pack(side="right", padx=(8, 0))
        ttk.Button(head, text="刷新", command=self.app.refresh_playlist).pack(side="right", padx=(8, 0))

        # 工具条
        tools = tk.Frame(page, bg=CARD)
        tools.pack(fill="x", padx=24, pady=(6, 10))
        ttk.Button(tools, text="▶ 播放选中", style="Accent.TButton",
                   command=self._play_selected).pack(side="left", padx=(0, 10))
        ttk.Button(tools, text="↑ 上移", command=lambda: self._move(-1)).pack(side="left", padx=3)
        ttk.Button(tools, text="↓ 下移", command=lambda: self._move(1)).pack(side="left", padx=3)
        ttk.Button(tools, text="⇈ 置顶", command=lambda: self._move_top()).pack(side="left", padx=3)
        self.btn_remove = ttk.Button(tools, text="移除", command=self._remove_selected)
        self.btn_remove.pack(side="left", padx=(10, 3))
        self.btn_restore = ttk.Button(tools, text="恢复隐藏", command=self.app.restore_hidden)
        self.btn_restore.pack(side="left", padx=3)
        self.btn_new_pl = ttk.Button(tools, text="＋ 新建歌单", command=self._new_playlist_dialog)
        self.btn_new_pl.pack(side="left", padx=(10, 3))
        self.btn_add_songs = ttk.Button(tools, text="＋ 添加歌曲", command=self._add_songs_dialog)
        self.btn_add_songs.pack(side="left", padx=3)
        self.tools_hint = tk.StringVar(value="")
        tk.Label(tools, textvariable=self.tools_hint, bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8)).pack(side="right")

        # 列表
        wrap = tk.Frame(page, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=24, pady=(0, 8))

        cols = ("idx", "fav", "title", "artist", "album", "dur")
        self.tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="extended")
        self.tree.heading("idx", text="#")
        self.tree.heading("fav", text="")
        self.tree.heading("title", text="标题")
        self.tree.heading("artist", text="歌手")
        self.tree.heading("album", text="专辑")
        self.tree.heading("dur", text="时长")
        self.tree.column("idx", width=46, anchor="center", stretch=False)
        self.tree.column("fav", width=28, anchor="center", stretch=False)
        self.tree.column("title", width=320, anchor="w")
        self.tree.column("artist", width=150, anchor="w")
        self.tree.column("album", width=230, anchor="w")
        self.tree.column("dur", width=70, anchor="center", stretch=False)
        self.tree.tag_configure("odd", background=CARD)
        self.tree.tag_configure("even", background="#fafafa")
        self.tree.tag_configure("playing", foreground=ACCENT)

        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda _e: self._play_selected())
        self.tree.bind("<Return>", lambda _e: self._play_selected())
        self.tree.bind("<Button-3>", self._on_tree_right_click)

        # 鼠标拖拽调整顺序
        self._drag_iid = ""
        self._drag_target = ""
        self._drag_moved = False
        self._drag_y = 0
        self.tree.bind("<ButtonPress-1>", self._on_drag_start, add="+")
        self.tree.bind("<B1-Motion>", self._on_drag_motion, add="+")
        self.tree.bind("<ButtonRelease-1>", self._on_drag_release, add="+")

        self.pl_hint = tk.StringVar(value="")
        tk.Label(page, textvariable=self.pl_hint, bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8), anchor="w").pack(fill="x", padx=26, pady=(0, 10))

    # ------------------------------------------------------------------ 全局快捷键
    def _refresh_gkey_rows(self) -> None:
        status = self.app.gkey_status()
        combos = self.app.gkeys()
        for action, row in getattr(self, "_gkey_rows", {}).items():
            combo = combos.get(action, "")
            if self._capture_g_action == action:
                row["value"].configure(text="请按键…", fg=ACCENT, bg="#f6f6f6")
                row["note"].configure(text="")
                continue
            ok = status.get(action, True)
            row["value"].configure(text=shortcuts.format_combo(combo) if combo else "未设置",
                                   fg=TEXT, bg="#f6f6f6" if ok else "#ffecec")
            if combo and not ok:
                row["note"].configure(text="热键被占用")
            else:
                row["note"].configure(text="")

    def _start_capture_global(self, action: str) -> None:
        self._capture_action = None
        self._capture_g_action = action
        self.gkeys_hint.set(f"正在设置全局「{self._gkey_rows[action]['label']}」，按 Esc 取消")
        self._refresh_gkey_rows()

    def _clear_gkey(self, action: str) -> None:
        self.app.set_gkey(action, "")
        self.gkeys_hint.set("已清除该全局快捷键")
        self._refresh_gkey_rows()

    def _reset_gkeys(self) -> None:
        self.app.reset_gkeys()
        self._capture_g_action = None
        self.gkeys_hint.set("已恢复全局默认")
        self._refresh_gkey_rows()

    def _finish_capture_global(self, combo: str) -> None:
        action = self._capture_g_action
        self._capture_g_action = None
        ok, reason = self.app.set_gkey(action, combo)
        if ok:
            self.gkeys_hint.set(f"已设为 {shortcuts.format_combo(combo)}")
        else:
            self.gkeys_hint.set(reason)
        self._refresh_gkey_rows()

    # ------------------------------------------------------------------ 快捷键页
    def _build_page_keys(self, page: tk.Frame) -> None:
        tk.Label(page, text="快捷键", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 17, "bold")).pack(anchor="w", padx=24, pady=(18, 2))
        tk.Label(page, text="只在主窗口有焦点时生效；全局热键只有 Ctrl+Alt+M（把窗口叫回来）。",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=24, pady=(0, 14))

        grid = tk.Frame(page, bg=CARD)
        grid.pack(fill="x", padx=24)
        grid.columnconfigure(3, weight=1)   # 右侧留白吸收多余宽度，按钮紧跟键位
        tk.Label(grid, text="动作", bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 9)).grid(
            row=0, column=0, sticky="w", pady=(0, 6))
        tk.Label(grid, text="快捷键", bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 9)).grid(
            row=0, column=1, sticky="w", padx=(60, 0), pady=(0, 6))

        self._key_rows: dict[str, dict] = {}
        for i, (_action, label, _default) in enumerate(shortcuts.ACTIONS, start=1):
            tk.Label(grid, text=label, bg=CARD, fg=TEXT, anchor="w",
                     font=("Microsoft YaHei UI", 9)).grid(row=i, column=0, sticky="w", pady=3)
            value = tk.Label(grid, text="", bg="#f6f6f6", fg=TEXT, width=16, anchor="w",
                             padx=8, pady=3, font=("Consolas", 9))
            value.grid(row=i, column=1, sticky="w", padx=(60, 10), pady=3)
            btns = tk.Frame(grid, bg=CARD)
            btns.grid(row=i, column=2, sticky="w")
            ttk.Button(btns, text="更改", width=6,
                       command=lambda a=_action: self._start_capture(a)).pack(side="left", padx=(0, 6))
            ttk.Button(btns, text="清除", width=6,
                       command=lambda a=_action: self._clear_hotkey(a)).pack(side="left")
            self._key_rows[_action] = {"value": value, "label": label}

        # ---------------- 全局快捷键（系统级） ----------------
        tk.Frame(page, bg=CARD, height=10).pack()
        tk.Label(page, text="全局快捷键（窗口没有焦点时也生效）", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w", padx=24, pady=(6, 2))
        ggrid = tk.Frame(page, bg=CARD)
        ggrid.pack(fill="x", padx=24)
        ggrid.columnconfigure(2, weight=1)
        self._gkey_rows: dict[str, dict] = {}
        for i, (action, label, _d) in enumerate(shortcuts.ACTIONS, start=0):
            if action not in shortcuts.GLOBAL_DEFAULTS:
                continue
            tk.Label(ggrid, text=label, bg=CARD, fg=TEXT, anchor="w",
                     font=("Microsoft YaHei UI", 9)).grid(row=i, column=0, sticky="w", pady=3)
            value = tk.Label(ggrid, text="", bg="#f6f6f6", fg=TEXT, width=16, anchor="w",
                             padx=8, pady=3, font=("Consolas", 9))
            value.grid(row=i, column=1, sticky="w", padx=(60, 10), pady=3)
            btns = tk.Frame(ggrid, bg=CARD)
            btns.grid(row=i, column=2, sticky="w")
            ttk.Button(btns, text="更改", width=6,
                       command=lambda a=action: self._start_capture_global(a)).pack(side="left", padx=(0, 6))
            ttk.Button(btns, text="清除", width=6,
                       command=lambda a=action: self._clear_gkey(a)).pack(side="left")
            note = tk.Label(ggrid, text="", bg=CARD, fg=ACCENT,
                            font=("Microsoft YaHei UI", 8), anchor="w")
            note.grid(row=i, column=3, sticky="w", padx=(10, 0))
            self._gkey_rows[action] = {"value": value, "note": note, "label": label}
        bar2 = tk.Frame(page, bg=CARD)
        bar2.pack(fill="x", padx=24, pady=(8, 0))
        ttk.Button(bar2, text="恢复全局默认", command=self._reset_gkeys).pack(side="left")
        self.gkeys_hint = tk.StringVar(value="")
        tk.Label(bar2, textvariable=self.gkeys_hint, bg=CARD, fg=GREEN,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(10, 0))
        tk.Frame(page, bg=CARD, height=8).pack()
        bar = tk.Frame(page, bg=CARD)
        bar.pack(fill="x", padx=24, pady=(10, 0))
        ttk.Button(bar, text="恢复全部默认", command=self._reset_hotkeys).pack(side="left")
        self.keys_hint = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.keys_hint, bg=CARD, fg=GREEN,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(10, 0))

        tk.Label(page, text="点「更改」后按下想要的组合键即可（Esc 取消）。"
                            "纯字母键也能用，但和输入框冲突时会被忽略。",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 8), justify="left").pack(
            anchor="w", padx=24, pady=(14, 0))

        self._refresh_hotkey_rows()
        self._refresh_gkey_rows()
        self.root.after(1500, self._refresh_gkey_rows)  # 等全局热键注册结果

    def _refresh_hotkey_rows(self) -> None:
        mapping = self.app.hotkeys()
        self._combo_to_action = {v: k for k, v in mapping.items() if v}
        for action, row in getattr(self, "_key_rows", {}).items():
            combo = mapping.get(action, "")
            if self._capture_action == action:
                row["value"].configure(text="请按键…", fg=ACCENT)
            else:
                row["value"].configure(text=shortcuts.format_combo(combo), fg=TEXT)

    def _start_capture(self, action: str) -> None:
        self._capture_action = action
        self.keys_hint.set(f"正在设置「{self._key_rows[action]['label']}」，按 Esc 取消")
        self._refresh_hotkey_rows()

    def _clear_hotkey(self, action: str) -> None:
        if self.app.set_hotkey(action, ""):
            self.keys_hint.set("已清除该快捷键")
            self._refresh_hotkey_rows()

    def _reset_hotkeys(self) -> None:
        self.app.reset_hotkeys()
        self._capture_action = None
        self.keys_hint.set("已恢复默认")
        self._refresh_hotkey_rows()

    def _all_widgets(self, root) -> list:
        out = [root]
        try:
            for child in root.winfo_children():
                out.extend(self._all_widgets(child))
        except Exception:
            pass
        return out

    def _on_key(self, event):
        keysym = (getattr(event, "keysym", "") or "").lower()

        # 录制模式（全局）：这一下按键就是新的系统级热键
        if getattr(self, "_capture_g_action", None):
            if keysym == "escape":
                self._capture_g_action = None
                self.gkeys_hint.set("已取消")
                self._refresh_gkey_rows()
                return "break"
            combo = shortcuts.normalize_event(event)
            if not combo:
                return "break"
            self._finish_capture_global(combo)
            return "break"

        # 录制模式（本地）：这一下按键就是新快捷键
        if self._capture_action:
            action = self._capture_action
            if keysym == "escape":
                self._capture_action = None
                self.keys_hint.set("已取消")
                self._refresh_hotkey_rows()
                return "break"
            combo = shortcuts.normalize_event(event)
            if not combo:
                return "break"
            if self.app.set_hotkey(action, combo):
                self.keys_hint.set(f"已设为 {shortcuts.format_combo(combo)}")
            self._capture_action = None
            self._refresh_hotkey_rows()
            return "break"

        # 正在输入框里打字时不抢按键
        try:
            cls = str(event.widget.winfo_class())
            if cls in ("Entry", "TEntry", "Text", "TCombobox", "Spinbox"):
                return None
        except Exception:
            pass

        combo = shortcuts.normalize_event(event)
        if not combo:
            return None
        action = getattr(self, "_combo_to_action", {}).get(combo)
        if not action:
            return None
        try:
            self._run_hotkey_action(action)
        except Exception:
            log.debug("快捷键动作失败", exc_info=True)
        return "break"

    def _run_hotkey_action(self, action: str) -> None:
        if action == "play_pause":
            self.app.toggle_play()
        elif action == "prev":
            self.app.prev_track()
        elif action == "next":
            self.app.next_track()
        elif action == "vol_up":
            self._nudge_volume(0.05)
        elif action == "vol_down":
            self._nudge_volume(-0.05)
        elif action == "favorite":
            self._toggle_fav_current()
        elif action == "queue":
            self.app.toggle_queue()
        elif action == "now_playing":
            self.show_page("playlist" if self._current_page == "nowplaying" else "nowplaying")

    def _nudge_volume(self, delta: float) -> None:
        try:
            cur = float(self.vol_var.get())
        except Exception:
            cur = 0.75
        self.vol_var.set(round(max(0.0, min(1.0, cur + delta)), 2))

    # ------------------------------------------------------------------ 检测页
    def _build_page_detect(self, page: tk.Frame) -> None:
        tk.Label(page, text="行车检测", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 17, "bold")).pack(anchor="w", padx=24, pady=(18, 2))
        tk.Label(page, text="靠画面识别判断是否在开车：四个元素各自命中后累加权重分，达到「所需分」即判定上车。\n"
                            "权重和阈值都能在下面直接调；「操作提示」和「安全提示」在实机样本里区分度最好，\n"
                            "第一视角看不到仪表盘，靠右侧操作提示兜底。",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 9), justify="left").pack(
            anchor="w", padx=24, pady=(0, 14))

        # 检查点状态
        chips = tk.Frame(page, bg=CARD)
        chips.pack(fill="x", padx=24)
        self.cp_labels: dict[str, dict] = {}
        for cp in self.app.engine.detector.checkpoints:
            if not cp.enabled:
                continue
            icon = {"dashboard": "🏎", "safety": "🛡", "music": "🎵", "hints": "⌨"}.get(cp.key, "•")
            card = tk.Frame(chips, bg="#fafafa", highlightthickness=1, highlightbackground=LINE)
            card.pack(side="left", padx=(0, 10), pady=(0, 4), ipadx=4, ipady=6)
            tk.Label(card, text=icon, bg="#fafafa", fg=SUB, font=("Segoe UI Emoji", 11)).pack(anchor="w", padx=10, pady=(6, 0))
            name_lbl = tk.Label(card, text=f"{cp.name} ×{cp.weight:g}", bg="#fafafa", fg=TEXT,
                                font=("Microsoft YaHei UI", 9))
            name_lbl.pack(anchor="w", padx=10)
            score = tk.Label(card, text="0.00", bg="#fafafa", fg=SUB, font=("Consolas", 12, "bold"))
            score.pack(anchor="w", padx=10, pady=(2, 6))
            self.cp_labels[cp.key] = {"card": card, "score": score, "name": name_lbl}

        # 标定
        cal = tk.Frame(page, bg=CARD)
        cal.pack(fill="x", padx=24, pady=(16, 0))
        ttk.Button(cal, text="🎯 一键自动标定（推荐）", style="Accent.TButton",
                   command=self.app.auto_calibrate).pack(side="left")
        tk.Label(cal, text="开着车时点一下，自动按预设位置重裁四块模板并复测",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(10, 0))

        cal2 = tk.Frame(page, bg=CARD)
        cal2.pack(fill="x", padx=24, pady=(10, 0))
        tk.Label(cal2, text="单独重标：", bg=CARD, fg=TEXT, font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.cal_target = tk.StringVar(value="")
        self.cal_combo = ttk.Combobox(cal2, textvariable=self.cal_target, values=[], state="readonly", width=16)
        self.cal_combo.pack(side="left", padx=(4, 8))
        ttk.Button(cal2, text="框选标定…", command=self.app.start_calibration_selected).pack(side="left")
        ttk.Button(cal2, text="重新载入模板", command=self.app.reload_template).pack(side="left", padx=(8, 0))
        ttk.Button(cal2, text="截一张看看", command=self.app.preview_frame).pack(side="left", padx=(8, 0))

        # 参数（两列排布，省高度）
        params = tk.Frame(page, bg=CARD)
        params.pack(fill="x", padx=24, pady=(18, 0))
        tk.Label(params, text="判定参数", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 11, "bold")).grid(row=0, column=0, columnspan=4, sticky="w")

        self.var_threshold = tk.DoubleVar(value=0.62)
        self.var_hits = tk.IntVar(value=2)
        self.var_buffer = tk.DoubleVar(value=3.0)
        self.var_fps = tk.DoubleVar(value=4.0)
        self.var_backend = tk.StringVar(value=CAPTURE_BACKEND_LABELS["auto"])

        self._slider(params, 1, 0, "仪表盘匹配阈值", self.var_threshold, 0.3, 0.99, 0.01)
        self._slider(params, 1, 1, "停车缓冲（秒）", self.var_buffer, 0.0, 10.0, 0.5)
        self._slider(params, 3, 0, "上车确认帧数", self.var_hits, 1, 8, 1)
        self._slider(params, 3, 1, "截屏频率（帧/秒）", self.var_fps, 1, 15, 1)

        backend_row = tk.Frame(page, bg=CARD)
        backend_row.pack(fill="x", padx=24, pady=(14, 0))
        tk.Label(backend_row, text="截屏后端", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        ttk.Combobox(backend_row, textvariable=self.var_backend,
                     values=list(CAPTURE_BACKEND_LABELS.values()),
                     state="readonly", width=20).pack(side="left", padx=(10, 12))
        ttk.Button(backend_row, text="保存并应用", style="Accent.TButton",
                   command=self._apply_detect).pack(side="left")

        # 权重（哪块更可信就把分数调大）
        weight_row = tk.Frame(page, bg=CARD)
        weight_row.pack(fill="x", padx=24, pady=(14, 0))
        tk.Label(weight_row, text="判定权重", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.weight_vars: dict[str, tk.IntVar] = {}
        short = {"dashboard": "仪表盘", "safety": "安全提示", "music": "音乐条", "hints": "操作提示"}
        for cp in self.app.engine.detector.checkpoints:
            if not cp.enabled:
                continue
            tk.Label(weight_row, text=short.get(cp.key, cp.name), bg=CARD, fg=SUB,
                     font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(10, 3))
            var = tk.IntVar(value=int(round(cp.weight)))
            _Stepper(weight_row, var, 0, 5).pack(side="left")
            self.weight_vars[cp.key] = var

        tk.Label(weight_row, text="所需分", bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(12, 3))
        self.required_var = tk.IntVar(value=int(round(self.app.engine.detector.required_weight)))
        _Stepper(weight_row, self.required_var, 1, 10).pack(side="left")

        # 每个检查点的匹配阈值（下拉选一个，拖滑块调它）
        thr_row = tk.Frame(page, bg=CARD)
        thr_row.pack(fill="x", padx=24, pady=(10, 0))
        tk.Label(thr_row, text="匹配阈值", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 9)).pack(side="left")

        self.thr_vars: dict[str, tk.DoubleVar] = {}
        for cp in self.app.engine.detector.checkpoints:
            if cp.enabled:
                self.thr_vars[cp.key] = tk.DoubleVar(value=round(float(cp.threshold), 2))

        self.thr_target = tk.StringVar(value="")
        names = [c.name for c in self.app.engine.detector.checkpoints if c.enabled]
        self.thr_combo = ttk.Combobox(thr_row, textvariable=self.thr_target, values=names,
                                      state="readonly", width=12)
        self.thr_combo.pack(side="left", padx=(10, 8))
        self.thr_combo.bind("<<ComboboxSelected>>", lambda _e: self._sync_thr_slider())

        self.thr_slider_var = tk.DoubleVar(value=0.60)
        CanvasSlider(thr_row, self.thr_slider_var, 0.35, 0.95, length=200, step=0.01).pack(side="left")
        self.thr_value = tk.Label(thr_row, text="0.60", bg=CARD, fg=TEXT,
                                  font=("Consolas", 9), width=5)
        self.thr_value.pack(side="left", padx=(6, 8))
        self.thr_slider_var.trace_add("write", lambda *_: self._on_thr_changed())

        ttk.Button(thr_row, text="保存判定设置", style="Accent.TButton",
                   command=self._apply_weights).pack(side="left", padx=(6, 0))
        self.weight_hint = tk.StringVar(value="")
        tk.Label(thr_row, textvariable=self.weight_hint, bg=CARD, fg=GREEN,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(10, 0))
        tk.Label(thr_row, text="阈值调高→更难触发、更不容易误识别", bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(10, 0))

        # 一票通过
        override_row = tk.Frame(page, bg=CARD)
        override_row.pack(fill="x", padx=24, pady=(8, 0))
        self.var_hints_override = tk.BooleanVar(value=bool(self.app.engine.detector.hints_override))
        tk.Checkbutton(override_row, text="右侧操作提示一出现就判定在车上（一票通过，不看所需分）",
                       variable=self.var_hints_override,
                       bg=CARD, fg=TEXT, activebackground=CARD, activeforeground=TEXT,
                       selectcolor="#ffffff", bd=0, highlightthickness=0, anchor="w",
                       font=("Microsoft YaHei UI", 9)).pack(side="left")
        tk.Label(override_row, text="右侧提示只在驾驶界面出现，所以它出现就说明在车上",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(10, 0))

        self._sync_thr_slider()

    def _slider(self, parent, row: int, col: int, label: str, var, lo: float, hi: float, step: float) -> None:
        wrap = tk.Frame(parent, bg=CARD)
        wrap.grid(row=row, column=col, sticky="w", padx=(0, 30), pady=(6, 0))
        head = tk.Frame(wrap, bg=CARD)
        head.pack(fill="x")
        tk.Label(head, text=label, bg=CARD, fg=TEXT, font=("Microsoft YaHei UI", 9)).pack(side="left")
        val_lbl = tk.Label(head, text="", bg=CARD, fg=SUB, font=("Consolas", 9))
        val_lbl.pack(side="left", padx=(8, 0))

        def _fmt(v) -> str:
            return f"{float(v):.2f}" if isinstance(step, float) else f"{int(float(v))}"

        slider = CanvasSlider(wrap, var, lo, hi, length=240, step=step)
        slider.pack(anchor="w", pady=(2, 0))

        def _update(*_args) -> None:
            try:
                val_lbl.configure(text=_fmt(var.get()))
            except Exception:
                pass

        try:
            var.trace_add("write", _update)
        except Exception:
            pass
        _update()

    def _refresh_slider_labels(self) -> None:
        for var, label, fmt in getattr(self, "_slider_meta", []):
            try:
                label.configure(text=fmt(var.get()))
            except Exception:
                pass

    # ------------------------------------------------------------------ 训练页
    def _build_page_train(self, page: tk.Frame) -> None:
        tk.Label(page, text="训练", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 17, "bold")).pack(anchor="w", padx=24, pady=(16, 2))
        tk.Label(page, text="采集实机画面 → 评估当前精度 → 推荐阈值 / 合成模板。分辨率要和平时玩的一致。",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 8)).pack(anchor="w", padx=24, pady=(0, 10))

        rec = tk.Frame(page, bg=CARD)
        rec.pack(fill="x", padx=24)
        tk.Label(rec, text="① 采集", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        tk.Label(rec, text="时长", bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(12, 3))
        self.var_rec_seconds = tk.IntVar(value=10)
        _Stepper(rec, self.var_rec_seconds, 5, 30).pack(side="left")
        tk.Label(rec, text="秒", bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(2, 12))
        ttk.Button(rec, text="● 录「在车上」", style="Accent.TButton",
                   command=lambda: self.app.start_recording("in_car", self.var_rec_seconds.get())
                   ).pack(side="left", padx=(0, 6))
        ttk.Button(rec, text="● 录「不在车上」",
                   command=lambda: self.app.start_recording("out_car", self.var_rec_seconds.get())
                   ).pack(side="left")

        self.train_status = tk.StringVar(value="")
        tk.Label(page, textvariable=self.train_status, bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8)).pack(anchor="w", padx=26, pady=(6, 0))

        tools = tk.Frame(page, bg=CARD)
        tools.pack(fill="x", padx=24, pady=(6, 0))
        ttk.Button(tools, text="刷新统计", command=self._refresh_train_counts).pack(side="left", padx=(0, 6))
        ttk.Button(tools, text="查看样本", command=self.app.show_training_samples).pack(side="left", padx=(0, 6))
        ttk.Button(tools, text="打开样本文件夹", command=self.app.open_training_folder).pack(side="left", padx=(0, 6))
        ttk.Button(tools, text="清空样本", command=self.app.clear_training_samples).pack(side="left")

        ev_row = tk.Frame(page, bg=CARD)
        ev_row.pack(fill="x", padx=24, pady=(12, 0))
        tk.Label(ev_row, text="② 评估", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        ttk.Button(ev_row, text="评估全部样本", style="Accent.TButton",
                   command=self._evaluate).pack(side="left", padx=(12, 6))
        self.var_eval_width = tk.StringVar(value="全部分辨率")
        self.eval_width_combo = ttk.Combobox(ev_row, textvariable=self.var_eval_width,
                                             values=["全部分辨率"], state="readonly", width=12)
        self.eval_width_combo.pack(side="left", padx=(0, 6))
        self.btn_apply_thr = ttk.Button(ev_row, text="应用推荐阈值", state="disabled",
                                        command=self._apply_recommended)
        self.btn_apply_thr.pack(side="left")
        self.eval_hint = tk.StringVar(value="")
        tk.Label(ev_row, textvariable=self.eval_hint, bg=CARD, fg=GREEN,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(10, 0))

        self.train_text = tk.Text(page, height=8, bg="#fbfbfb", fg="#4a4a4a", relief="flat",
                                  font=("Consolas", 8), padx=10, pady=8, wrap="none")
        self.train_text.pack(fill="both", expand=True, padx=24, pady=(6, 6))
        self.train_text.insert(
            "end",
            "还没有评估结果。\n\n"
            "用法：\n"
            "  1. 进游戏，点「录「在车上」」，程序会隐藏自己、连拍 N 秒；\n"
            "     下车后再点「录「不在车上」」。各录 2~3 段（每段 20~30 张）。\n"
            "  2. 点「评估全部样本」：会算出每个检查点的分数分布，\n"
            "     以及「命中率 − 误报率」最大的推荐阈值。\n"
            "  3. 想换模板：用「在车上」样本做多帧中值合成，背景会被抹平。\n\n"
            "注意：采集时分辨率要和平时玩的一致，否则分数不可比。",
        )
        self.train_text.configure(state="disabled")

        tpl_row = tk.Frame(page, bg=CARD)
        tpl_row.pack(fill="x", padx=24, pady=(0, 10))
        tk.Label(tpl_row, text="③ 合成模板", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        self.tpl_target = tk.StringVar(value="")
        names = [c.name for c in self.app.engine.detector.checkpoints if c.enabled]
        self.tpl_combo = ttk.Combobox(tpl_row, textvariable=self.tpl_target, values=names,
                                      state="readonly", width=12)
        self.tpl_combo.pack(side="left", padx=(10, 6))
        self.tpl_combo.bind("<<ComboboxSelected>>", lambda _e: self._update_variant_label())
        if names:
            self.tpl_target.set(names[0])
        ttk.Button(tpl_row, text="替换主模板",
                   command=lambda: self._synthesize(False)).pack(side="left", padx=(6, 0))
        ttk.Button(tpl_row, text="追加为变体",
                   command=lambda: self._synthesize(True)).pack(side="left", padx=(6, 0))
        self.variant_label = tk.StringVar(value="")
        tk.Label(tpl_row, textvariable=self.variant_label, bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(10, 0))
        ttk.Button(tpl_row, text="清除变体", command=self._clear_variants).pack(side="left", padx=(6, 0))
        tk.Label(page, text="换分辨率 / 换车型时用「追加为变体」；当前这套想覆盖就用「替换主模板」。",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 8)).pack(anchor="w", padx=26, pady=(2, 10))

    def _evaluate(self) -> None:
        text = self.var_eval_width.get()
        width = None
        if text and text.endswith("px"):
            try:
                width = int(text[:-2])
            except ValueError:
                width = None
        self.app.evaluate_training(width)

    def _refresh_eval_widths(self) -> None:
        try:
            widths = self.app.training_widths()
        except Exception:
            widths = []
        values = ["全部分辨率"] + [f"{w}px" for w in widths]
        self.eval_width_combo.configure(values=values)
        if self.var_eval_width.get() not in values:
            self.var_eval_width.set("全部分辨率")

    def _refresh_train_counts(self) -> None:
        counts = self.app.training_store.counts()
        self.train_status.set(
            f"样本：在车上 {counts.get('in_car', 0)} 张 · 不在车上 {counts.get('out_car', 0)} 张"
        )
        self._refresh_eval_widths()

    def on_recording_done(self, text: str, counts: dict) -> None:
        self.train_status.set(
            f"{text}　|　在车上 {counts.get('in_car', 0)} · 不在车上 {counts.get('out_car', 0)}"
        )

    def show_evaluation(self, ev) -> None:
        self._last_eval = ev
        self.train_text.configure(state="normal")
        self.train_text.delete("1.0", "end")
        self.train_text.insert("end", ev.text())
        self.train_text.configure(state="disabled")
        self.eval_hint.set("评估完成" if ev.samples else "")
        self.btn_apply_thr.configure(state="normal" if ev.samples else "disabled")

    def _apply_recommended(self) -> None:
        ev = getattr(self, "_last_eval", None)
        if ev is not None:
            self.app.apply_recommended_thresholds(ev)

    def _key_by_name(self, name: str) -> str:
        for cp in self.app.engine.detector.checkpoints:
            if cp.name == name:
                return cp.key
        return ""

    def _synthesize(self, append: bool = False) -> None:
        key = self._key_by_name(self.tpl_target.get())
        if key:
            self.app.synthesize_template(key, append=append)

    def _clear_variants(self) -> None:
        key = self._key_by_name(self.tpl_target.get())
        if key:
            self.app.clear_variants(key)
            self._update_variant_label()

    def _update_variant_label(self) -> None:
        key = self._key_by_name(self.tpl_target.get())
        cp = self.app.engine.detector.get(key) if key else None
        if cp is None:
            self.variant_label.set("")
            return
        extra = max(0, len(cp.detectors) - 1)
        self.variant_label.set(f"模板 {len(cp.detectors)} 套（变体 {extra}）" if extra else "模板 1 套")

    def show_sample_gallery(self, samples) -> None:
        """在程序里直接看训练样本（不依赖资源管理器——受限环境里打不开文件夹）。"""
        top = tk.Toplevel(self.root)
        top.title(f"训练样本 · {len(samples)} 张")
        top.configure(bg=CARD)
        top.geometry("940x640")
        top.attributes("-topmost", True)

        in_count = sum(1 for _p, label in samples if label == "in_car")
        head = tk.Frame(top, bg=CARD)
        head.pack(fill="x", padx=14, pady=(10, 6))
        tk.Label(head, text=f"在车上 {in_count} 张 · 不在车上 {len(samples) - in_count} 张",
                 bg=CARD, fg=TEXT, font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        tk.Label(head, text="绿框 = 在车上，灰框 = 不在车上", bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(12, 0))

        body = tk.Frame(top, bg=CARD)
        body.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        canvas = tk.Canvas(body, bg=CARD, highlightthickness=0)
        sb = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        inner = tk.Frame(canvas, bg=CARD)
        canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

        self._gallery_photos = []
        cols = 4
        for i, (path, label) in enumerate(samples):
            img = imread(path)
            if img is None:
                continue
            h, w = img.shape[:2]
            tw = 190
            th = max(1, int(round(h * tw / max(1, w))))
            pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)).resize((tw, th), Image.BILINEAR)
            photo = ImageTk.PhotoImage(pil)
            self._gallery_photos.append(photo)

            border = GREEN if label == "in_car" else "#c9c9c9"
            cell = tk.Frame(inner, bg=CARD, highlightthickness=2, highlightbackground=border)
            cell.grid(row=i // cols, column=i % cols, padx=6, pady=6)
            tk.Label(cell, image=photo, bg=CARD, bd=0).pack()
            tag = "在" if label == "in_car" else "不在"
            tk.Label(cell, text=f"{tag} · {path.name[-11:]}", bg=CARD, fg=SUB,
                     font=("Consolas", 7)).pack(pady=(2, 3))

        top.transient(self.root)

    def show_template_preview(self, img_bgr, name: str, apply_cb) -> None:
        top = tk.Toplevel(self.root)
        top.title(f"合成模板预览 · {name}")
        top.configure(bg=BG)
        top.attributes("-topmost", True)

        import cv2 as _cv2

        pil = Image.fromarray(_cv2.cvtColor(img_bgr, _cv2.COLOR_BGR2RGB))
        w, h = pil.size
        scale = min(3.0, 520 / max(1, w), 520 / max(1, h))
        photo = ImageTk.PhotoImage(pil.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.NEAREST))

        canvas = tk.Canvas(top, width=photo.width(), height=photo.height(), bg="#111", highlightthickness=0)
        canvas.create_image(0, 0, anchor="nw", image=photo)
        canvas.image = photo
        canvas.pack(padx=10, pady=10)

        tk.Label(top, text=f"{w}×{h} · 用「在车上」样本逐像素中值合成", bg=BG, fg=SUB,
                 font=("Microsoft YaHei UI", 8)).pack()

        bar = tk.Frame(top, bg=BG)
        bar.pack(pady=8)

        def do_apply() -> None:
            top.destroy()
            apply_cb()

        ttk.Button(bar, text="应用为新模板", style="Accent.TButton", command=do_apply).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="取消", command=top.destroy).pack(side="left")
        top.transient(self.root)
        top.grab_set()
    def _build_page_settings(self, page: tk.Frame) -> None:
        tk.Label(page, text="设置", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 17, "bold")).pack(anchor="w", padx=24, pady=(18, 14))

        box = tk.Frame(page, bg=CARD)
        box.pack(fill="x", padx=24)

        tk.Label(box, text="音乐文件夹", bg=CARD, fg=TEXT, font=("Microsoft YaHei UI", 9)).grid(row=0, column=0, sticky="w")
        self.dir_var = tk.StringVar(value="")
        ttk.Entry(box, textvariable=self.dir_var, width=62).grid(row=0, column=1, sticky="we", padx=10, pady=4)
        ttk.Button(box, text="浏览…", command=self._browse_dir).grid(row=0, column=2, padx=(0, 6))
        ttk.Button(box, text="应用", command=self._apply_dir).grid(row=0, column=3)
        box.columnconfigure(1, weight=1)

        self.var_autostart = tk.BooleanVar(value=True)
        self.var_watch_game = tk.BooleanVar(value=True)
        self.var_startmini = tk.BooleanVar(value=True)
        tk.Checkbutton(box, text="开机自动启动（自动注册，启动后隐藏到托盘）",
                       variable=self.var_autostart,
                       command=self._on_autostart, bg=CARD, fg=TEXT, activebackground=CARD,
                       activeforeground=TEXT, selectcolor="#ffffff", bd=0, highlightthickness=0,
                       anchor="w", font=("Microsoft YaHei UI", 9)).grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(16, 0))
        tk.Checkbutton(box, text="启动《异环》时自动启动本程序（同样隐藏到托盘）",
                       variable=self.var_watch_game,
                       command=self._on_watch_game, bg=CARD, fg=TEXT, activebackground=CARD,
                       activeforeground=TEXT, selectcolor="#ffffff", bd=0, highlightthickness=0,
                       anchor="w", font=("Microsoft YaHei UI", 9)).grid(
            row=2, column=0, columnspan=4, sticky="w", pady=(4, 0))
        tk.Checkbutton(box, text="手动启动时也最小化到托盘", variable=self.var_startmini,
                       command=self._on_startmini, bg=CARD, fg=TEXT, activebackground=CARD,
                       activeforeground=TEXT, selectcolor="#ffffff", bd=0, highlightthickness=0,
                       anchor="w", font=("Microsoft YaHei UI", 9)).grid(
            row=3, column=0, columnspan=4, sticky="w", pady=(4, 0))

        # 判定逻辑：手动播放的歌，下车不掐掉
        self.var_keep_manual = tk.BooleanVar(value=True)
        tk.Checkbutton(box, text="判定逻辑：手动播放的歌，下车时不自动停止",
                       variable=self.var_keep_manual, command=self._on_keep_manual,
                       bg=CARD, fg=TEXT, activebackground=CARD, activeforeground=TEXT,
                       selectcolor="#ffffff", bd=0, highlightthickness=0, anchor="w",
                       font=("Microsoft YaHei UI", 9)).grid(
            row=4, column=0, columnspan=4, sticky="w", pady=(4, 0))
        tk.Label(box, text="只有「上车自动播放」拉起的音乐，才会因为仪表盘消失而淡出停止",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 8), anchor="w").grid(
            row=5, column=0, columnspan=4, sticky="w", pady=(2, 0))
        self.autostart_hint = tk.StringVar(value="")
        tk.Label(box, textvariable=self.autostart_hint, bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8), anchor="w", justify="left").grid(
            row=6, column=0, columnspan=4, sticky="w", pady=(6, 0))

        # 界面语言
        self.var_language = tk.StringVar(value="zh")
        lang_row = tk.Frame(box, bg=CARD)
        lang_row.grid(row=9, column=0, columnspan=4, sticky="w", pady=(4, 0))
        tk.Label(lang_row, text="界面语言 / Language", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 10))
        for value, label in (("zh", "中文"), ("en", "English")):
            tk.Radiobutton(lang_row, text=label, value=value, variable=self.var_language,
                           command=self._on_language, bg=CARD, fg=TEXT, activebackground=CARD,
                           activeforeground=TEXT, selectcolor="#ffffff", bd=0,
                           highlightthickness=0, anchor="w",
                           font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 16))

        # 关闭窗口时的行为
        self.var_hide_mode = tk.StringVar(value="taskbar")
        hide_row = tk.Frame(box, bg=CARD)
        hide_row.grid(row=7, column=0, columnspan=4, sticky="w", pady=(12, 0))
        tk.Label(hide_row, text="关闭窗口时", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 10))
        for value, label in (("taskbar", "最小化到任务栏"), ("tray", "隐藏到托盘"),
                             ("quit", "关闭软件")):
            tk.Radiobutton(hide_row, text=label, value=value, variable=self.var_hide_mode,
                           command=self._on_hide_mode, bg=CARD, fg=TEXT, activebackground=CARD,
                           activeforeground=TEXT, selectcolor="#ffffff", bd=0,
                           highlightthickness=0, anchor="w",
                           font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 18))
        tk.Label(box, text="隐藏到托盘后若找不到图标，按 Ctrl+Alt+M 可叫回窗口",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 8), anchor="w").grid(
            row=8, column=0, columnspan=4, sticky="w", pady=(2, 0))
        ttk.Button(box, text="托盘自检", command=self._on_tray_check).grid(
            row=17, column=0, sticky="w", pady=(10, 4))

        # 重新上车时的行为
        reenter = tk.Frame(page, bg=CARD)
        reenter.pack(fill="x", padx=24, pady=(18, 0))
        tk.Label(reenter, text="重新上车时", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
        self.var_on_reenter = tk.StringVar(value="next")
        row = tk.Frame(reenter, bg=CARD)
        row.pack(anchor="w", pady=(6, 0))
        for value, label in (("next", "播放下一首"),
                             ("restart", "重播上次这首（从头）"),
                             ("resume", "继续播放上次进度")):
            tk.Radiobutton(row, text=label, value=value, variable=self.var_on_reenter,
                           command=self._on_reenter, bg=CARD, fg=TEXT, activebackground=CARD,
                           activeforeground=TEXT, selectcolor="#ffffff", bd=0,
                           highlightthickness=0, anchor="w",
                           font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 20))
        tk.Label(reenter,
                 text="下车后音乐淡出停止；下次上车按这里的选择决定从哪首、从哪个位置开始",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 8)).pack(anchor="w", pady=(4, 0))

        # ---------------- 异环启动绑定 ----------------
        tk.Label(box, text="异环启动绑定", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 10, "bold")).grid(
            row=10, column=0, columnspan=4, sticky="w", pady=(16, 2))
        self.bind_status_var = tk.StringVar(value="")
        tk.Label(box, textvariable=self.bind_status_var, bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 8), anchor="w", justify="left").grid(
            row=11, column=0, columnspan=4, sticky="w", pady=(0, 4))

        self.var_bind_mode = tk.StringVar(value="scan")
        mode_row = tk.Frame(box, bg=CARD)
        mode_row.grid(row=12, column=0, columnspan=4, sticky="w")
        for value, label in (("scan", "① 自动扫盘"), ("auto", "② 启动时自动绑定"),
                             ("manual", "③ 手动选择启动项")):
            tk.Radiobutton(mode_row, text=label, value=value, variable=self.var_bind_mode,
                           command=self._on_bind_mode, bg=CARD, fg=TEXT, activebackground=CARD,
                           activeforeground=TEXT, selectcolor="#ffffff", bd=0,
                           highlightthickness=0, anchor="w",
                           font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 16))

        act_row = tk.Frame(box, bg=CARD)
        act_row.grid(row=13, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self.var_scan_drive = tk.StringVar(value="D:")
        self.scan_drive_box = ttk.Combobox(act_row, textvariable=self.var_scan_drive,
                                           values=self._drive_letters(), width=5, state="readonly")
        self.scan_drive_box.pack(side="left")
        self.btn_scan = ttk.Button(act_row, text="扫描该盘", command=self._on_scan_game)
        self.btn_scan.pack(side="left", padx=(6, 10))
        self.btn_capture = ttk.Button(act_row, text="识别正在运行的异环",
                                      command=self._on_capture_game)
        self.btn_capture.pack(side="left", padx=(0, 10))
        ttk.Button(act_row, text="解除绑定", command=self._on_unbind_game).pack(side="left")

        # 手动绑定的路径行（仿「音乐文件夹」：输入框 + 浏览… + 应用）
        path_row = tk.Frame(box, bg=CARD)
        path_row.grid(row=15, column=0, columnspan=4, sticky="we", pady=(6, 0))
        tk.Label(path_row, text="启动项路径", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 10))
        self.var_game_exe = tk.StringVar(value="")
        self.game_path_entry = tk.Entry(path_row, textvariable=self.var_game_exe, bg="#f6f6f6",
                                        fg=TEXT, relief="flat", insertbackground=TEXT,
                                        width=50, font=("Consolas", 9))
        self.game_path_entry.pack(side="left", ipady=4)
        self.btn_browse_game = ttk.Button(path_row, text="浏览…", command=self._on_browse_game)
        self.btn_browse_game.pack(side="left", padx=(8, 6))
        self.btn_apply_game = ttk.Button(path_row, text="应用", command=self._on_apply_game)
        self.btn_apply_game.pack(side="left")

        self.bind_hint = tk.StringVar(value="")
        tk.Label(box, textvariable=self.bind_hint, bg=CARD, fg=GREEN,
                 font=("Microsoft YaHei UI", 8), anchor="w").grid(
            row=14, column=0, columnspan=4, sticky="w", pady=(4, 0))
        tk.Label(box, text="绑定后：这个启动项一运行，本程序就自动启动并隐藏到托盘（按完整路径识别）",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 8), anchor="w").grid(
            row=16, column=0, columnspan=4, sticky="w", pady=(0, 8))

        audio = tk.Frame(page, bg=CARD)
        audio.pack(fill="x", padx=24, pady=(18, 0))
        tk.Label(audio, text="淡入淡出", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 11, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
        self.var_fade_in = tk.DoubleVar(value=0.8)
        self.var_fade_out = tk.DoubleVar(value=1.5)
        self._slider(audio, 1, 0, "淡入（秒）", self.var_fade_in, 0.0, 5.0, 0.1)
        self._slider(audio, 1, 1, "淡出（秒）", self.var_fade_out, 0.0, 5.0, 0.1)
        ttk.Button(audio, text="保存音效设置", command=self._apply_audio).grid(row=2, column=0, sticky="w", pady=(12, 0))

        tk.Label(page, text="提示：游戏内的车载电台/音乐请自行关掉，本插件不修改游戏音量。",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 8)).pack(anchor="w", padx=24, pady=(18, 0))
        tk.Label(page, text="NTE-AutoMusic · 纯屏幕识别，不注入游戏、不修改游戏文件",
                 bg=CARD, fg=SUB, font=("Microsoft YaHei UI", 8)).pack(anchor="w", padx=24, pady=(4, 0))

    # ------------------------------------------------------------------ 日志页
    def _build_page_log(self, page: tk.Frame) -> None:
        tk.Label(page, text="运行日志", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei UI", 17, "bold")).pack(anchor="w", padx=24, pady=(18, 10))
        wrap = tk.Frame(page, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=24, pady=(0, 16))
        self.log_text = tk.Text(wrap, bg="#fbfbfb", fg="#4a4a4a", insertbackground=TEXT,
                                relief="flat", wrap="word", font=("Consolas", 9), padx=10, pady=8)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set, state="disabled")
        self.log_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    def _install_log_handler(self) -> None:
        h = LogHandler(self.log_text)
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
        h.setLevel(logging.INFO)
        logging.getLogger().addHandler(h)

    # ------------------------------------------------------------------ 播放条
    def _build_playerbar(self) -> None:
        bar = tk.Frame(self.root, bg=CARD, height=88, highlightthickness=1, highlightbackground=LINE)
        bar.pack(side="bottom", fill="x")
        bar.pack_propagate(False)

        # 左：封面 + 曲名。整块固定宽度，长歌名用省略号截断，
        # 否则歌名一长就会把中间的控制区挤偏。
        left = tk.Frame(bar, bg=CARD)
        left.pack(side="left", padx=(18, 0))

        self.cover = tk.Canvas(left, width=56, height=56, bg=CARD, highlightthickness=0, cursor="hand2")
        self.cover.pack(side="left", pady=16)
        self.cover.bind("<Button-1>", lambda _e: self.app.show_now_playing())
        self._draw_cover(False)

        info = tk.Frame(left, bg=CARD, width=176, height=60)
        info.pack(side="left", padx=(14, 0))
        info.pack_propagate(False)
        self.track_label = tk.Label(info, text="未在播放", bg=CARD, fg=TEXT,
                                    font=("Microsoft YaHei UI", 12, "bold"), anchor="w")
        self.track_label.pack(anchor="w", pady=(12, 0))
        self.artist_label = tk.Label(info, text="把歌丢进 Music 文件夹即可", bg=CARD, fg=SUB,
                                     font=("Microsoft YaHei UI", 9), anchor="w")
        self.artist_label.pack(anchor="w", pady=(2, 0))
        self._info_width = 174

        # 收藏按钮（心形）
        self.fav_btn = tk.Label(left, bg=CARD, bd=0, highlightthickness=0, cursor="hand2",
                                image=render.heart(20, False, ACCENT, SUB))
        self.fav_btn.pack(side="left", padx=(10, 0), pady=(0, 2))
        self.fav_btn.bind("<Button-1>", lambda _e: self._toggle_fav_current())
        self.fav_btn.bind("<Enter>", lambda _e: self.fav_btn.configure(bg=CARD))
        self._fav_key = None

        # 中：控制 + 进度。左右两块会被 _balance_playerbar 调成等宽，
        # 这一块才会真正落在窗口中央。
        center = tk.Frame(bar, bg=CARD)
        center.pack(side="left", fill="both", expand=True)

        btns = tk.Frame(center, bg=CARD)
        btns.pack(pady=(13, 0))
        self._transport_button(btns, "prev", self.app.prev_track)
        self.play_canvas = tk.Canvas(btns, width=52, height=52, bg=CARD, highlightthickness=0, cursor="hand2")
        self.play_canvas.pack(side="left", padx=16)
        self.play_canvas.bind("<Button-1>", lambda _e: self.app.toggle_play())
        self.play_canvas.bind("<Enter>", lambda _e: self._draw_play_button(self._playing, hover=True))
        self.play_canvas.bind("<Leave>", lambda _e: self._draw_play_button(self._playing))
        self._playing = False
        self._last_playing_shown = None
        self._draw_play_button(False)
        self._transport_button(btns, "next", self.app.next_track)

        progress = tk.Frame(center, bg=CARD)
        progress.pack(fill="x", padx=52, pady=(1, 0))
        self.time_cur = tk.StringVar(value="00:00")
        tk.Label(progress, textvariable=self.time_cur, bg=CARD, fg=SUB,
                 font=("Consolas", 8), width=6, anchor="e").pack(side="left")
        self.progress_canvas = tk.Canvas(progress, height=14, bg=CARD, highlightthickness=0,
                                         cursor="hand2")
        self.progress_canvas.pack(side="left", fill="x", expand=True, padx=8, pady=(0, 2))
        self._progress_ratio = 0.0
        self._drag_ratio = None
        self._duration = 0.0
        self.progress_canvas.bind("<Configure>", lambda _e: self._draw_progress())
        self.progress_canvas.bind("<Enter>", lambda _e: self._draw_progress(hover=True))
        self.progress_canvas.bind("<Leave>", lambda _e: self._draw_progress())
        self.progress_canvas.bind("<Button-1>", self._on_progress_press)
        self.progress_canvas.bind("<B1-Motion>", self._on_progress_move)
        self.progress_canvas.bind("<ButtonRelease-1>", self._on_progress_release)
        self.time_tot = tk.StringVar(value="00:00")
        tk.Label(progress, textvariable=self.time_tot, bg=CARD, fg=SUB,
                 font=("Consolas", 8), width=6, anchor="w").pack(side="left")

        # 右：模式 + 音量
        right = tk.Frame(bar, bg=CARD)
        right.pack(side="right", padx=(0, 20))

        self.mode_btn = tk.Label(right, text="列表循环", bg=CARD, fg=TEXT, cursor="hand2",
                                 font=("Microsoft YaHei UI", 9))
        self.mode_btn.pack(side="left", padx=(0, 14))
        self.mode_btn.bind("<Button-1>", lambda _e: self._cycle_mode())

        self.queue_btn = tk.Label(right, text="☰", bg=CARD, fg=TEXT, cursor="hand2",
                                  font=("Segoe UI Symbol", 13))
        self.queue_btn.pack(side="left", padx=(0, 16))
        self.queue_btn.bind("<Button-1>", lambda _e: self.app.toggle_queue())
        self.queue_btn.bind("<Enter>", lambda _e: self.queue_btn.configure(fg=ACCENT))
        self.queue_btn.bind("<Leave>", lambda _e: self.queue_btn.configure(fg=TEXT))

        self.vol_icon = tk.Label(right, bg=CARD, bd=0, highlightthickness=0, cursor="hand2",
                                 image=render.volume((24, 22), 0.75, ACCENT, SUB))
        self.vol_icon.pack(side="left")
        self.vol_icon.bind("<Button-1>", lambda _e: self._toggle_mute())
        self._last_volume = 0.75
        self.vol_var = tk.DoubleVar(value=0.75)
        vol = CanvasSlider(right, self.vol_var, 0.0, 1.0, length=88, height=20)
        vol.pack(side="left", padx=(8, 0))
        self.vol_var.trace_add("write", lambda *_: self._on_volume())
        self._draw_volume_icon(0.75)

        # 左右两块补齐到同样宽度，中间控制区才会居中
        self._pl_left = left
        self._pl_right = right
        self._pl_left_pad = tk.Frame(left, bg=CARD, width=0)
        self._pl_left_pad.pack(side="left")
        self._pl_right_pad = tk.Frame(right, bg=CARD, width=0)
        self._pl_right_pad.pack(side="left")

        # 重新按「左 → 右 → 中间（expand）」的顺序 pack。
        # 否则 expand 的中间先占满，右侧那块会被挤窄。
        for w in (left, center, right):
            w.pack_forget()
        left.pack(side="left", padx=(18, 0))
        right.pack(side="right", padx=(0, 20))
        center.pack(side="left", fill="both", expand=True)

        bar.bind("<Configure>", lambda _e: self.root.after_idle(self._balance_playerbar))
        self.root.after(300, self._balance_playerbar)

    def _balance_playerbar(self) -> None:
        """让播放条左右两块等宽，这样中间的控制区正好落在窗口中央。"""
        try:
            left, right = self._pl_left, self._pl_right
            lw = left.winfo_reqwidth() - self._pl_left_pad.winfo_reqwidth()
            rw = right.winfo_reqwidth() - self._pl_right_pad.winfo_reqwidth()
        except Exception:
            return
        target = max(lw, rw)
        self._pl_left_pad.configure(width=max(0, target - lw))
        self._pl_right_pad.configure(width=max(0, target - rw))

    def _transport_button(self, parent, kind: str, command) -> tk.Canvas:
        c = tk.Canvas(parent, width=32, height=32, bg=CARD, highlightthickness=0, cursor="hand2")
        c.pack(side="left")

        def draw(color: str = TEXT) -> None:
            c.delete("all")
            c.create_image(0, 0, anchor="nw", image=render.transport(kind, 32, color))

        draw()
        c.bind("<Button-1>", lambda _e: command())
        c.bind("<Enter>", lambda _e: draw(ACCENT))
        c.bind("<Leave>", lambda _e: draw(TEXT))
        return c

    def _draw_cover(self, playing: bool, track=None) -> None:
        c = self.cover
        key = (str(track) if track else "", playing)
        if key == getattr(self, "_cover_key", None):
            return
        self._cover_key = key
        c.delete("all")
        image = None
        if track is not None:
            cover = self.app.cover_path(track)
            if cover is not None:
                image = render.cover_image(cover, 56, ACCENT, CARD)
        c.create_image(0, 0, anchor="nw",
                       image=image if image is not None else render.disc(56, playing, ACCENT, CARD))

    def _draw_play_button(self, playing: bool, hover: bool = False) -> None:
        self._playing = playing
        c = self.play_canvas
        c.delete("all")
        c.create_image(0, 0, anchor="nw",
                       image=render.play_button(52, playing, ACCENT, ACCENT_DARK, hover))

    def _toggle_fav_current(self) -> None:
        try:
            cur = self.app.engine.playlist.current()
        except Exception:
            cur = None
        if cur is None:
            return
        fav = self.app.is_favorite(cur)
        self.app.set_favorite([cur], not fav)
        self._fav_key = None          # 强制重画
        self._refresh_fav_button(cur)
        info = self.app.track_info(cur)
        self.pl_hint.set(f"{'已取消收藏' if fav else '已收藏'}：{info.display_title}")

    def _refresh_fav_button(self, track) -> None:
        if track is None:
            key = None
        else:
            key = (str(track), self.app.is_favorite(track))
        if key == self._fav_key:
            return
        self._fav_key = key
        filled = bool(key[1]) if key else False
        try:
            # 未收藏用深灰描边（浅灰在 20px 下几乎看不见）
            self.fav_btn.configure(
                image=render.heart(22, filled, ACCENT, SUB if filled else "#6f6f6f")
            )
        except Exception:
            pass

    def _draw_progress(self, hover: bool = False) -> None:
        c = self.progress_canvas
        c.delete("all")
        w = c.winfo_width() or 240
        h = c.winfo_height() or 12
        cy = h // 2
        ratio = self._drag_ratio if self._drag_ratio is not None else self._progress_ratio
        bar_h = 6 if (hover or self._drag_ratio is not None) else 3
        c.create_rectangle(0, cy - bar_h // 2, w, cy + bar_h // 2, fill="#ededed", outline="")
        filled = max(0.0, min(1.0, ratio)) * w
        if filled > 0:
            c.create_rectangle(0, cy - bar_h // 2, filled, cy + bar_h // 2, fill=ACCENT, outline="")
            size = 14 if (hover or self._drag_ratio is not None) else 11
            c.create_image(filled - size / 2, cy - size / 2, anchor="nw",
                           image=render.thumb(size, ACCENT))
        # 缓存点击位置，供以后做拖动进度用
        self._progress_width = w

    # ---- 拖动进度条
    def _ratio_from_x(self, x: int) -> float:
        w = max(1, self.progress_canvas.winfo_width())
        return max(0.0, min(1.0, x / float(w)))

    def _on_progress_press(self, event) -> None:
        if self._duration <= 0:
            return
        self._drag_ratio = self._ratio_from_x(event.x)
        self._draw_progress(hover=True)
        self.time_cur.set(format_time(self._drag_ratio * self._duration))

    def _on_progress_move(self, event) -> None:
        if self._drag_ratio is None:
            return
        self._drag_ratio = self._ratio_from_x(event.x)
        self._draw_progress(hover=True)
        self.time_cur.set(format_time(self._drag_ratio * self._duration))

    def _on_progress_release(self, event) -> None:
        if self._drag_ratio is None:
            return
        ratio = self._ratio_from_x(event.x)
        self._drag_ratio = None
        self._progress_ratio = ratio
        self._draw_progress(hover=True)
        if self._duration > 0:
            self.app.seek(ratio * self._duration)
        self.tools_hint.set("")

    # ------------------------------------------------------------------ 刷新
    def _tick(self) -> None:
        if self._closing:
            return
        self._check_show_request()
        try:
            self._refresh()
        except Exception:
            log.exception("界面刷新异常")
        try:
            self._watch_hidden()
        except Exception:
            pass
        self.root.after(250, self._tick)

    def _check_show_request(self) -> None:
        """用户又双击了一次 exe：把窗口叫出来（托盘图标可能被折叠/不可见）。"""
        try:
            req = show_request_path()
            if req.exists():
                req.unlink(missing_ok=True)
                self.show()
                log.info("收到显示请求，已打开主窗口")
        except Exception:
            pass

    def _status_of(self, s) -> tuple[str, str]:
        if not s.template_ok:
            return ORANGE, "模板未就绪"
        if not s.game_running:
            return SUB, "游戏未运行"
        if not s.window_found:
            return ORANGE, "游戏加载中"
        if s.frozen:
            return ORANGE, "已切出游戏"
        if s.driving:
            return GREEN, "开车中 · 自动播放"
        return SUB, "等待上车"

    def _refresh(self) -> None:
        s = self.app.engine.snapshot()
        color, text = self._status_of(s)
        try:
            if color != self._dot_color:
                self._dot_color = color
                self.status_dot.configure(image=render.dot(10, color))
            self.status_var.set(text)
            music_txt = "电台播放中" if s.music_on else "电台未开"
            self.backend_var.set(f"{s.backend or '—'} · {music_txt} · 命中 {s.hit_weight:.0f}/{s.required_weight:.0f}")

            playing = s.playing
            if playing != self._last_playing_shown:
                self._last_playing_shown = playing
                self._draw_play_button(playing)

            track = s.track or ""
            cur = self.app.engine.playlist.current()
            # 封面跟着当前曲目走（_draw_cover 内部有缓存，每帧调用不会重复解码）
            self._draw_cover(playing, cur)
            dur = 0.0
            if cur is not None:
                info = self.app.track_info(cur)
                title = info.display_title
                artist = f"{info.display_artist} · {info.duration_text}"
                self.time_tot.set(info.duration_text)
                dur = info.duration
            else:
                title = track or "未在播放"
                artist = "把歌丢进 Music 文件夹即可" if not track else ""
                self.time_tot.set("00:00")
            # 固定宽度 + 省略号：歌名再长也不会把中间的控制区挤偏
            self._set_elided(self.track_label, title, self._info_width)
            self._set_elided(self.artist_label, artist, self._info_width)
            self._refresh_fav_button(cur)

            pos = max(0.0, self.app.engine.player.position_sec())
            if dur > 0:
                pos = min(pos, dur)
            self.time_tot.set(format_time(dur) if dur > 0 else "00:00")
            self._duration = dur
            if self._drag_ratio is None:
                self.time_cur.set(format_time(pos))
                self._progress_ratio = (pos / dur) if dur > 0 else 0.0
                self._draw_progress()

            mode = self.app.engine.playlist.mode
            self.mode_btn.configure(text=PLAY_MODE_LABELS.get(mode, "列表循环"))

            self.side_info.set(
                f"检查点 {len(self.app.engine.detector.checkpoints)} 项\n"
                f"得分 {s.score:.2f} · {s.detect_ms:.0f} ms"
            )
            for key, widgets in self.cp_labels.items():
                score = s.checkpoints.get(key)
                if score is None:
                    widgets["score"].configure(text="--", fg=SUB)
                    continue
                hit = key in s.hit_keys
                widgets["score"].configure(text=f"{score:.2f}", fg=GREEN if hit else SUB)
                widgets["card"].configure(highlightbackground=GREEN if hit else LINE)

            # 播放状态/当前曲目变了才重建列表，避免每 250ms 刷一次表
            cur_path = self.app.engine.playlist.current()
            state = (bool(s.playing), str(cur_path) if cur_path else "")
            if state != self._last_play_state:
                self._last_play_state = state
                self.refresh_playlist_view()
        except Exception:
            log.debug("刷新状态失败", exc_info=True)

    # ------------------------------------------------------------------ 歌单渲染
    def _on_search(self) -> None:
        # 输入时防抖，避免每敲一个字就把整张表重建一遍
        if self._search_job is not None:
            try:
                self.root.after_cancel(self._search_job)
            except Exception:
                pass
        self._search_job = self.root.after(220, self._apply_search)

    def _apply_search(self) -> None:
        self._search_job = None
        self._filter = self.search_var.get().strip().lower()
        self.refresh_playlist_view()

    def refresh_playlist_view(self) -> None:
        pl = self.app.engine.playlist
        current = pl.current()
        playing = self.app.engine.player.is_active
        self.tree.delete(*self.tree.get_children())
        self._rows = []
        total_sec = 0.0

        for i, path in enumerate(pl.tracks):
            info = self.app.track_info(path)
            total_sec += info.duration
            if self._filter and self._filter not in f"{info.display_title} {info.display_artist} {path.name}".lower():
                continue
            is_current = (path == current) and playing
            tags = ["even" if len(self._rows) % 2 else "odd"]
            if is_current:
                tags.append("playing")
            title = f"♪ {info.display_title}" if is_current else info.display_title
            self.tree.insert(
                "", "end", iid=str(len(self._rows)),
                values=(i + 1, "♥" if self.app.is_favorite(path) else "", title,
                        info.display_artist, info.album or "—", info.duration_text),
                tags=tuple(tags),
            )
            self._rows.append(path)

        key = self.app.active_playlist()
        self.pl_title.set(self.app.playlist_name(key))
        try:
            self.btn_remove.configure(
                text="取消收藏" if key == "favorites" else ("从歌单移除" if key.startswith("pl_") else "移除")
            )
            self.btn_restore.configure(state="normal" if key == "all" else "disabled")
            # 只有自建歌单才能往里加歌；全部歌曲/收藏不给这个按钮
            self.btn_add_songs.configure(state="normal" if key.startswith("pl_") else "disabled")
        except Exception:
            pass

        total = len(pl.tracks)
        shown = len(self._rows)
        count_text = f"共 {total} 首"
        if total:
            count_text += f" · {format_time(total_sec)}"
        if self._filter:
            count_text = f"筛选 {shown}/{total} 首"
        self.pl_count.set(count_text)
        if total:
            hint = "双击播放 · 拖动行可调整顺序 · 右键可收藏/添加到歌单/删除"
            if key == "favorites":
                hint = "这是收藏的歌单 · 右键「取消收藏」可移出"
            elif key.startswith("pl_"):
                hint = "自定义歌单 · 在「全部歌曲」里右键「添加到歌单」往里加歌"
            self.pl_hint.set(hint)
        else:
            self.pl_hint.set(
                "歌单为空：把 mp3 / flac / ogg / wav 丢进 Music 文件夹，再点「刷新」"
                if key == "all" else
                "这个歌单还没有歌 · 去「全部歌曲」里右键「添加到歌单」"
            )
        if current is not None and playing:
            for i, p in enumerate(self._rows):
                if p == current:
                    self.tree.selection_set(str(i))
                    self.tree.see(str(i))
                    break
        else:
            self.tree.selection_remove(*self.tree.selection())

    def _selected_indices(self) -> list[int]:
        return sorted(int(i) for i in self.tree.selection())

    def _selected_paths(self) -> list:
        return [self._rows[i] for i in self._selected_indices() if i < len(self._rows)]

    def _on_drag_start(self, event) -> None:
        """记下按下的这一行，准备拖动排序。"""
        self._drag_iid = self.tree.identify_row(event.y) or ""
        self._drag_target = ""
        self._drag_moved = False
        self._drag_y = event.y
        self.tree.configure(cursor="hand2")

    def _on_drag_motion(self, event) -> None:
        if not self._drag_iid:
            return
        if not self._drag_moved and abs(event.y - self._drag_y) < 6:
            return
        if not self._drag_moved:
            self._drag_moved = True
            self.tree.configure(cursor="fleur")
            self.pl_hint.set("拖动到目标位置松开即可调整顺序")
        # 拖动时把经过的那一行高亮，给个反馈
        target = self.tree.identify_row(event.y)
        if target and target != self._drag_iid:
            self._drag_target = target
            self.tree.selection_set(target)
        # 靠近上下边缘自动滚动
        try:
            height = self.tree.winfo_height()
            if event.y < 24:
                self.tree.yview_scroll(-1, "units")
            elif event.y > height - 24:
                self.tree.yview_scroll(1, "units")
        except Exception:
            pass

    def _on_drag_release(self, event) -> None:
        src, dst = self._drag_iid, self._drag_target
        moved = self._drag_moved
        self._drag_iid = ""
        self._drag_target = ""
        self._drag_moved = False
        try:
            self.tree.configure(cursor="")
        except Exception:
            pass

        if not moved:
            return                      # 只是点了一下，走原来的点选逻辑
        if self._filter:
            self.pl_hint.set("搜索状态下不能拖动排序，请先清空搜索框")
            self.refresh_playlist_view()
            return
        if not src or not dst or src == dst:
            self.pl_hint.set("")
            self.refresh_playlist_view()
            return

        order = list(self._rows)
        try:
            src_i, dst_i = int(src), int(dst)
            item = order.pop(src_i)
            order.insert(dst_i, item)
        except Exception:
            self.refresh_playlist_view()
            return
        self.pl_hint.set("顺序已更新")
        self.app.reorder_tracks(order)

    def _on_tree_right_click(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        if row not in self.tree.selection():
            self.tree.selection_set(row)
        self.tree.focus(row)
        self._show_track_menu(event.x_root, event.y_root)

    def _show_track_menu(self, x_root: int, y_root: int) -> None:
        m = self._build_track_menu()
        if m is None:
            return
        try:
            m.tk_popup(x_root, y_root)
        finally:
            m.grab_release()

    def _build_track_menu(self) -> tk.Menu | None:
        paths = self._selected_paths()
        if not paths:
            return None
        pl = self.app.engine.playlist
        n = len(paths)
        suffix = f"（{n} 首）" if n > 1 else ""
        fav_all = all(self.app.is_favorite(p) for p in paths)
        cur = pl.current()
        can_next = n == 1 and cur is not None and paths[0] in pl.tracks and paths[0] != cur

        m = tk.Menu(self.root, tearoff=0, font=("Microsoft YaHei UI", 9))
        m.add_command(label=f"▶   播放{suffix}", command=self._play_selected)
        m.add_command(label="⏭   下一首播放", command=self._play_next_selected,
                      state="normal" if can_next else "disabled")
        m.add_separator()
        m.add_command(label="↑   上移", command=lambda: self._move(-1))
        m.add_command(label="↓   下移", command=lambda: self._move(1))
        m.add_command(label="⇈   置顶", command=self._move_top)
        m.add_command(label="⇊   置底", command=self._move_bottom)
        m.add_separator()
        sub = tk.Menu(m, tearoff=0, font=("Microsoft YaHei UI", 9))
        sub.add_command(label="♥   我的收藏",
                        command=lambda: self._add_selected_to("favorites"))
        if self.app.playlists():
            sub.add_separator()
            for entry in self.app.playlists():
                pid = str(entry.get("id"))
                sub.add_command(label=f"♪   {entry.get('name')}",
                                command=lambda k=pid: self._add_selected_to(k))
        else:
            sub.add_command(label="（还没建歌单）", state="disabled")
        sub.add_separator()
        sub.add_command(label="＋  新建歌单…", command=self._new_playlist_dialog)
        m.add_cascade(label="≡   添加到歌单", menu=sub)
        m.add_separator()
        m.add_command(label="♡   取消收藏" if fav_all else "♥   收藏",
                      command=self._toggle_fav_selected)
        m.add_command(label="⧉   复制文件路径", command=self._copy_paths_selected)
        m.add_separator()
        m.add_command(label="✕   从歌单移除", command=self._remove_selected)
        return m

    def _play_next_selected(self) -> None:
        paths = self._selected_paths()
        if len(paths) == 1:
            self.app.play_next(paths[0])
            self.tools_hint.set("已排到下一首")

    def _move_bottom(self) -> None:
        sel = self._selected_indices()
        if not sel:
            return
        rows = [self._rows[i] for i in sel if i < len(self._rows)]
        pl = self.app.engine.playlist
        indices = [pl.tracks.index(p) for p in rows if p in pl.tracks]
        self.app.move_tracks_to_bottom(indices)

    def _toggle_fav_selected(self) -> None:
        paths = self._selected_paths()
        if not paths:
            return
        fav_all = all(self.app.is_favorite(p) for p in paths)
        self.app.set_favorite(paths, not fav_all)
        self.tools_hint.set("已取消收藏" if fav_all else "已加入收藏")
        self.refresh_playlist_view()

    def _add_selected_to(self, key: str) -> None:
        paths = self._selected_paths()
        if not paths:
            return
        added = self.app.add_to_playlist(key, paths)
        name = self.app.playlist_name(key)
        self.tools_hint.set(f"已加入「{name}」 {added} 首" if added else f"「{name}」里已经有了")

    def _copy_paths_selected(self) -> None:
        paths = self._selected_paths()
        if not paths:
            return
        text = "\n".join(str(p) for p in paths)
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.tools_hint.set(f"已复制 {len(paths)} 个路径")
        except Exception:
            pass

    def _play_selected(self) -> None:
        sel = self._selected_indices()
        if not sel or sel[0] >= len(self._rows):
            return
        pl = self.app.engine.playlist
        try:
            idx = pl.tracks.index(self._rows[sel[0]])
        except ValueError:
            return
        self.app.play_index(idx)

    def _move(self, delta: int) -> None:
        sel = self._selected_indices()
        if not sel:
            return
        rows = [self._rows[i] for i in sel if i < len(self._rows)]
        pl = self.app.engine.playlist
        indices = [pl.tracks.index(p) for p in rows if p in pl.tracks]
        self.app.move_tracks(indices, delta)

    def _move_top(self) -> None:
        sel = self._selected_indices()
        if not sel:
            return
        rows = [self._rows[i] for i in sel if i < len(self._rows)]
        pl = self.app.engine.playlist
        indices = [pl.tracks.index(p) for p in rows if p in pl.tracks]
        self.app.move_tracks(indices, -999)

    def _remove_selected(self) -> None:
        sel = self._selected_indices()
        if not sel:
            return
        rows = [self._rows[i] for i in sel if i < len(self._rows)]
        pl = self.app.engine.playlist
        indices = [pl.tracks.index(p) for p in rows if p in pl.tracks]
        if not indices:
            return
        key = self.app.active_playlist()
        if key == "favorites":
            ask = f"把这 {len(indices)} 首从收藏里去掉？"
        elif key.startswith("pl_"):
            ask = f"从当前歌单移除这 {len(indices)} 首？（不会删除文件）"
        else:
            ask = f"从歌单里移除这 {len(indices)} 首？（不会删除文件）"
        if messagebox.askyesno("确认", ask):
            self.app.remove_tracks(indices)

    # ------------------------------------------------------------------ 事件
    def _on_mode(self, _event=None) -> None:
        key = MODE_LABEL_TO_KEY.get(self.mode_btn.cget("text"), "loop_all")
        self.app.set_mode(key)

    def _cycle_mode(self) -> None:
        order = ["sequential", "loop_all", "loop_one", "shuffle"]
        cur = self.app.engine.playlist.mode
        nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "loop_all"
        self.app.set_mode(nxt)

    def _draw_volume_icon(self, level: float) -> None:
        self.vol_icon.configure(image=render.volume((22, 20), level, ACCENT, SUB))

    def _on_volume(self, _value=None) -> None:
        if self._syncing:
            return
        vol = float(self.vol_var.get())
        try:
            self._draw_volume_icon(vol)
        except Exception:
            pass
        self.app.set_volume(vol)

    def _toggle_mute(self) -> None:
        if float(self.vol_var.get()) > 0.001:
            self._last_volume = float(self.vol_var.get())
            self.vol_var.set(0.0)
        else:
            self.vol_var.set(self._last_volume or 0.75)

    def _set_elided(self, label: tk.Label, text: str, max_px: int) -> None:
        """把文本按像素宽度截断并加省略号，保证布局不被长文本撑开。"""
        try:
            font = tkfont.Font(font=label.cget("font"))
            if font.measure(text) <= max_px:
                shown = text
            else:
                lo, hi = 0, len(text)
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if font.measure(text[:mid] + "…") <= max_px:
                        lo = mid
                    else:
                        hi = mid - 1
                shown = text[:lo] + "…"
        except Exception:
            shown = text
        if label.cget("text") != shown:
            label.configure(text=shown)

    def _current_thr_key(self) -> str:
        name = self.thr_target.get()
        for cp in self.app.engine.detector.checkpoints:
            if cp.name == name:
                return cp.key
        for cp in self.app.engine.detector.checkpoints:
            if cp.enabled:
                return cp.key
        return ""

    def _sync_thr_slider(self) -> None:
        names = [c.name for c in self.app.engine.detector.checkpoints if c.enabled]
        self.thr_combo.configure(values=names)
        if names and self.thr_target.get() not in names:
            self.thr_target.set(names[0])
        key = self._current_thr_key()
        var = self.thr_vars.get(key)
        if var is not None:
            self.thr_slider_var.set(round(float(var.get()), 2))
        self._update_thr_value()

    def _on_thr_changed(self) -> None:
        key = self._current_thr_key()
        var = self.thr_vars.get(key)
        if var is not None:
            try:
                var.set(round(float(self.thr_slider_var.get()), 2))
            except Exception:
                pass
        self._update_thr_value()

    def _update_thr_value(self) -> None:
        try:
            self.thr_value.configure(text=f"{float(self.thr_slider_var.get()):.2f}")
        except Exception:
            pass

    def _apply_weights(self) -> None:
        weights = {k: int(v.get()) for k, v in self.weight_vars.items()}
        thresholds = {k: round(float(v.get()), 2) for k, v in self.thr_vars.items()}
        self.app.apply_detection(
            weights,
            int(self.required_var.get()),
            bool(self.var_hints_override.get()),
            thresholds,
        )
        self.weight_hint.set("已保存并生效")

    def refresh_weight_ui(self) -> None:
        for cp in self.app.engine.detector.checkpoints:
            lab = self.cp_labels.get(cp.key)
            if lab:
                lab["name"].configure(text=f"{cp.name} ×{cp.weight:g}")
            var = self.weight_vars.get(cp.key)
            if var is not None:
                var.set(int(round(cp.weight)))
            thr = self.thr_vars.get(cp.key)
            if thr is not None:
                thr.set(round(float(cp.threshold), 2))
        try:
            self.required_var.set(int(round(self.app.engine.detector.required_weight)))
            self.var_hints_override.set(bool(self.app.engine.detector.hints_override))
        except Exception:
            pass
        self._sync_thr_slider()
        try:
            self._update_variant_label()
        except Exception:
            pass

    def _apply_detect(self) -> None:
        self.app.apply_detect_settings(
            threshold=float(self.var_threshold.get()),
            enter_hits=int(self.var_hits.get()),
            exit_buffer=float(self.var_buffer.get()),
            fps=float(self.var_fps.get()),
            backend=BACKEND_LABEL_TO_KEY.get(self.var_backend.get(), "auto"),
        )

    def _apply_dir(self) -> None:
        self.app.set_music_dir(self.dir_var.get())

    def _apply_audio(self) -> None:
        self.app.set_audio(float(self.var_fade_in.get()), float(self.var_fade_out.get()))

    def _browse_dir(self) -> None:
        d = filedialog.askdirectory(initialdir=self.dir_var.get() or str(Path.home()))
        if d:
            self.dir_var.set(d)
            self.app.set_music_dir(d)

    def _on_reenter(self) -> None:
        self.app.set_on_reenter(self.var_on_reenter.get())

    def _on_hide_mode(self) -> None:
        self.app.set_hide_mode(self.var_hide_mode.get())

    def _on_tray_check(self) -> None:
        ok, detail = self.app.check_tray()
        if ok:
            messagebox.showinfo("托盘自检", detail)
            return
        if self.app.can_fix_tray_by_elevating():
            if messagebox.askyesno("托盘自检", detail +
                                   "\n\n本程序已尝试自动以管理员权限重启（只试一次）。\n"
                                   "现在再试一次？重启后托盘图标即可使用。"):
                if not self.app.restart_elevated():
                    messagebox.showwarning("托盘自检", "提权重启被系统拒绝了。\n"
                                                     "可以改用「最小化到任务栏」，不影响使用。")
            return
        messagebox.showwarning("托盘自检", detail)

    def _on_autostart(self) -> None:
        self.app.set_autostart(bool(self.var_autostart.get()))
        self.refresh_autostart_hint()

    def _on_watch_game(self) -> None:
        self.app.set_watch_game(bool(self.var_watch_game.get()))
        self.refresh_autostart_hint()

    def refresh_autostart_hint(self) -> None:
        try:
            main_on = autostart.is_enabled("main")
            watch_on = autostart.is_enabled("watch")
        except Exception:
            main_on = watch_on = False
        parts = []
        parts.append("开机自启：" + ("已注册，启动后隐藏到托盘" if main_on else "未注册"))
        parts.append("异环启动监听：" + ("已注册（轻量常驻，游戏一启动就拉起）" if watch_on else "未注册"))
        self.autostart_hint.set("　|　".join(parts))

    def _on_startmini(self) -> None:
        self.app.set_start_minimized(bool(self.var_startmini.get()))

    # ------------------------------------------------------------------ 异环启动绑定
    def _drive_letters(self) -> list[str]:
        """列出系统里真实存在的盘符（用 GetLogicalDrives，别靠路径试探）。"""
        try:
            import ctypes

            mask = ctypes.windll.kernel32.GetLogicalDrives()
            drives = [chr(65 + i) + ":" for i in range(26) if mask & (1 << i)]
            if drives:
                return drives
        except Exception:
            pass
        return ["D:"]

    def _refresh_bind_status(self) -> None:
        try:
            mode = str(self.app.config.get("game_bind_mode") or "scan")
            labels = {"scan": "① 自动扫盘", "auto": "② 启动时自动绑定", "manual": "③ 手动选择"}
            self.var_bind_mode.set(mode)
            self.bind_status_var.set(
                f"当前绑定：{self.app.bind_status()}　（方式：{labels.get(mode, mode)}）")
            drive = str(self.app.config.get("game_scan_drive") or "D:")
            if drive in self._drive_letters():
                self.var_scan_drive.set(drive)
            self.var_game_exe.set(str(self.app.config.get("game_exe") or ""))
            self._apply_bind_mode_state(mode)
        except Exception:
            pass

    def _on_bind_mode(self) -> None:
        mode = self.var_bind_mode.get()
        self.app.set_bind_mode(mode)
        if mode == "auto":
            self.bind_hint.set("已开启：下次你手动启动异环时，会自动把它的启动项绑上")
        elif mode == "manual":
            self.bind_hint.set("在下方「启动项路径」里选一个 exe，点「应用」完成绑定")
        else:
            self.bind_hint.set("选好盘符后点「扫描该盘」自动查找异环")
        self._refresh_bind_status()

    def _apply_bind_mode_state(self, mode: str) -> None:
        """① 才允许扫盘、② 才允许识别运行中的、③ 才允许改路径框。"""
        try:
            self.scan_drive_box.configure(state="readonly" if mode == "scan" else "disabled")
            self.btn_scan.configure(state="normal" if mode == "scan" else "disabled")
            self.btn_capture.configure(state="normal" if mode == "auto" else "disabled")
            manual = mode == "manual"
            self.game_path_entry.configure(state="normal" if manual else "disabled",
                                           bg="#f6f6f6" if manual else "#eeeeee")
            self.btn_browse_game.configure(state="normal" if manual else "disabled")
            self.btn_apply_game.configure(state="normal" if manual else "disabled")
        except Exception:
            pass

    def _on_browse_game(self) -> None:
        path = filedialog.askopenfilename(
            title="选择异环的启动程序",
            filetypes=[("可执行文件", "*.exe"), ("所有文件", "*.*")],
            parent=self.root,
        )
        if path:
            self.var_game_exe.set(path)
            self.bind_hint.set("已选择，点「应用」完成绑定")

    def _on_apply_game(self) -> None:
        path = self.var_game_exe.get().strip()
        if not path:
            messagebox.showinfo("绑定", "请先点「浏览…」选择异环的启动程序。", parent=self.root)
            return
        if self.app.bind_game_exe(path):
            self.bind_hint.set(f"已绑定：{path}")
            self._refresh_bind_status()
        else:
            messagebox.showwarning("绑定失败", f"这个文件不存在或无法访问：\n{path}",
                                   parent=self.root)

    def _on_scan_game(self) -> None:
        drive = self.var_scan_drive.get() or "D:"
        self.app.set_scan_drive(drive)
        self.bind_hint.set(f"正在扫描 {drive} …（大硬盘可能要十几秒）")
        self.app.scan_for_game(drive)
        self._poll_scan(drive, 0)

    def _poll_scan(self, drive: str, ticks: int) -> None:
        """轮询扫盘结果（Tk 不能从工作线程直接回调）。"""
        hits = self.app.take_scan_result()
        if hits is None:
            if ticks > 240:                       # 最多等 2 分钟
                self.bind_hint.set("扫描超时，换个盘或用手动选择")
                return
            self.root.after(500, lambda: self._poll_scan(drive, ticks + 1))
            return
        if not hits:
            self.bind_hint.set(f"{drive} 没找到异环的启动程序，换个盘或用手动选择")
            return
        self._pick_binding(hits, f"{drive} 扫到 {len(hits)} 个候选，双击选择要绑定的启动项")

    def _on_capture_game(self) -> None:
        path = ""
        try:
            path = self.app.try_capture_game_exe()
        except Exception:
            pass
        if not path:
            self.bind_hint.set("现在没检测到异环在运行，请先启动游戏再点这个按钮")
            return
        if self.app.bind_game_exe(path):
            self.bind_hint.set(f"已绑定：{path}")
            self._refresh_bind_status()

    def _on_unbind_game(self) -> None:
        self.app.unbind_game_exe()
        self.bind_hint.set("已解除绑定（改为按进程名监听）")
        self._refresh_bind_status()

    def _pick_binding(self, paths: list, title: str) -> None:
        win = tk.Toplevel(self.root)
        win.title("选择异环启动项")
        win.configure(bg=CARD)
        win.transient(self.root)
        win.geometry("640x380")
        win.grab_set()
        tk.Label(win, text=title, bg=CARD, fg=SUB,
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=14, pady=(12, 6))
        wrap = tk.Frame(win, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=14)
        bar = tk.Frame(win, bg=CARD)
        bar.pack(side="bottom", fill="x", padx=14, pady=10)
        tree = ttk.Treeview(wrap, columns=("path",), show="headings", selectmode="browse")
        tree.heading("path", text="路径")
        tree.column("path", width=600)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        for i, p in enumerate(paths):
            tree.insert("", "end", iid=str(i), values=(p,))
        if paths:
            tree.selection_set("0")

        def choose(*_a) -> None:
            sel = tree.selection()
            if not sel:
                return
            path = paths[int(sel[0])]
            if self.app.bind_game_exe(path):
                self.bind_hint.set(f"已绑定：{path}")
                self._refresh_bind_status()
                win.destroy()
            else:
                messagebox.showwarning("绑定失败", f"这个文件不存在或无法访问：\n{path}", parent=win)

        ttk.Button(bar, text="绑定这个", style="Accent.TButton", command=choose).pack(side="right")
        ttk.Button(bar, text="取消", command=win.destroy).pack(side="right", padx=(0, 8))
        tree.bind("<Double-1>", choose)
    def _on_language(self) -> None:
        code = self.var_language.get()
        self.app.set_language(code)
        i18n.set_language(code)
        try:
            i18n.apply_to_tree(self.root)
            self.root.title(f"{i18n.tr('异环 · 车载音乐')}  v{__version__}")
        except Exception:
            log.debug("切换语言失败", exc_info=True)

    def _on_keep_manual(self) -> None:
        self.app.set_keep_manual_on_exit(bool(self.var_keep_manual.get()))

    # ------------------------------------------------------------------ 配置同步
    def sync_from_config(self) -> None:
        c = self.app.config
        self._syncing = True
        try:
            self.vol_var.set(float(c.get("volume", 0.75)))
            self.dir_var.set(c.get("music_dir", ""))
            self.var_threshold.set(float(c.get("threshold", 0.62)))
            self.var_hits.set(int(c.get("enter_hits", 2)))
            self.var_buffer.set(float(c.get("exit_buffer_sec", 3.0)))
            self.var_fps.set(float(c.get("capture_fps", 4)))
            self.var_backend.set(CAPTURE_BACKEND_LABELS.get(c.get("capture_backend", "auto"), "自动选择"))
            self.var_autostart.set(bool(c.get("autostart", True)))
            self.var_watch_game.set(bool(c.get("watch_game", True)))
            self.var_on_reenter.set(str(c.get("on_reenter", "next")))
            self.var_hide_mode.set(self._close_mode())
            self.var_startmini.set(bool(c.get("start_minimized", True)))
            self.var_keep_manual.set(bool(c.get("keep_manual_on_exit", True)))
            self.var_language.set(str(c.get("language") or "zh"))
            self._refresh_bind_status()
            self.var_fade_in.set(float(c.get("fade_in_sec", 0.8)))
            self.var_fade_out.set(float(c.get("fade_out_sec", 1.5)))
            self.mode_btn.configure(text=PLAY_MODE_LABELS.get(c.get("play_mode", "loop_all"), "列表循环"))
        finally:
            self._syncing = False
        self._refresh_slider_labels()

    def sync_cal_targets(self) -> None:
        names = [c.name for c in self.app.engine.detector.checkpoints if c.enabled]
        self.cal_combo.configure(values=names)
        if names and self.cal_target.get() not in names:
            self.cal_target.set(names[0])
        try:
            self.tpl_combo.configure(values=names)
            if names and self.tpl_target.get() not in names:
                self.tpl_target.set(names[0])
        except Exception:
            pass

    # ------------------------------------------------------------------ 显隐
    def show(self) -> None:
        self._hidden_at = None
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.focus_force()
        except tk.TclError:
            pass

    def hide(self) -> None:
        tray = getattr(self.app, "tray", None)
        want_tray = bool(self.app.config.get("hide_to_tray", False))
        try:
            icon = getattr(tray, "_icon", None)
            log.info(
                "隐藏窗口：want_tray=%s visible=%s failed=%s icon.visible=%s hwnd=%s",
                want_tray, getattr(tray, "visible", None), getattr(tray, "failed", None),
                getattr(icon, "visible", None), getattr(icon, "_hwnd", None),
            )
        except Exception:
            pass
        if not want_tray or tray is None or not tray.visible:
            # 默认缩到任务栏：托盘图标可能被系统折叠或干脆不显示，用户会找不到
            try:
                self.root.iconify()
            except Exception:
                pass
            self.pl_hint.set("已最小化到任务栏——点任务栏图标即可恢复")
            return
        self.root.withdraw()
        self._hidden_at = time.monotonic()
        if not getattr(self, "_hide_hint_shown", False):
            self._hide_hint_shown = True
            tray.notify("已隐藏到托盘。找不到图标就按 Ctrl+Alt+M 叫回窗口，"
                        "或在设置里改成「最小化到任务栏」。")

    def _watch_hidden(self) -> None:
        """窗口藏起来了但托盘挂了 → 自动把窗口恢复出来，避免无从找回。"""
        hidden_at = getattr(self, "_hidden_at", None)
        if hidden_at is None:
            return
        tray = getattr(self.app, "tray", None)
        if tray is not None and tray.visible:
            return
        if time.monotonic() - hidden_at < 3.0:
            return
        log.warning("窗口已隐藏但托盘不可用，自动恢复")
        self.show()
        self.pl_hint.set("托盘不可用，已自动恢复窗口（关闭窗口会最小化到任务栏）")

    def _on_close(self) -> None:
        mode = self._close_mode()
        if mode == "quit":
            log.info("关闭窗口：按设置直接退出程序")
            self.app.quit_app()
            return
        self.hide()

    def _close_mode(self) -> str:
        """读「关闭窗口时」的设置，兼容只有 hide_to_tray 的旧配置。"""
        try:
            mode = str(self.app.config.get("on_close") or "")
        except Exception:
            mode = ""
        if mode in ("taskbar", "tray", "quit"):
            return mode
        return "tray" if self.app.config.get("hide_to_tray", True) else "taskbar"

    def destroy(self) -> None:
        self._closing = True
        try:
            self.root.destroy()
        except tk.TclError:
            pass


# ====================================================================== 标定
class CalibrationWindow:
    """全屏显示一张游戏截图，鼠标拖框选，保存为模板。"""

    def __init__(self, parent: tk.Misc, frame_bgr: np.ndarray, on_saved) -> None:
        self.on_saved = on_saved
        self.orig = frame_bgr
        self.h, self.w = frame_bgr.shape[:2]

        self.top = tk.Toplevel(parent)
        self.top.title("标定：框选区域（ESC 取消）")
        self.top.configure(bg="#111111")
        self.top.attributes("-topmost", True)

        sw, sh = self.top.winfo_screenwidth(), self.top.winfo_screenheight()
        self.scale = min((sw * 0.94) / self.w, (sh * 0.88) / self.h, 1.0)
        disp_w, disp_h = int(self.w * self.scale), int(self.h * self.scale)

        pil = Image.fromarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB))
        self.photo = ImageTk.PhotoImage(pil.resize((disp_w, disp_h), Image.LANCZOS))

        self.canvas = tk.Canvas(self.top, width=disp_w, height=disp_h, bg="#000",
                                highlightthickness=0, cursor="crosshair")
        self.canvas.pack(pady=(10, 6))
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)

        self.rect_id = None
        self.start_xy = None
        self.box = None

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.top.bind("<Escape>", lambda _e: self.top.destroy())
        self.top.bind("<Return>", lambda _e: self._save())

        bar = tk.Frame(self.top, bg="#111111")
        bar.pack(fill="x", padx=12, pady=(0, 10))
        self.info = tk.StringVar(value="框住要识别的界面元素，尽量包含固定的边框/文字，避开会变的数字。")
        tk.Label(bar, textvariable=self.info, bg="#111111", fg="#dddddd",
                 font=("Microsoft YaHei UI", 10)).pack(side="left", fill="x", expand=True)
        ttk.Button(bar, text="取消", command=self.top.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(bar, text="保存为模板", style="Accent.TButton", command=self._save).pack(side="right")

        self.top.transient(parent)
        self.top.grab_set()

    def _on_press(self, e) -> None:
        self.start_xy = (e.x, e.y)
        if self.rect_id:
            self.canvas.delete(self.rect_id)
        self.rect_id = self.canvas.create_rectangle(e.x, e.y, e.x, e.y, outline=ACCENT, width=2)

    def _on_drag(self, e) -> None:
        if self.start_xy and self.rect_id:
            self.canvas.coords(self.rect_id, self.start_xy[0], self.start_xy[1], e.x, e.y)

    def _on_release(self, e) -> None:
        if not self.start_xy:
            return
        x0, y0 = self.start_xy
        x1, y1 = e.x, e.y
        bx0, bx1 = sorted((x0, x1))
        by0, by1 = sorted((y0, y1))
        if bx1 - bx0 < 12 or by1 - by0 < 12:
            self.info.set("框太小了，请重新框选（至少 12×12 像素）。")
            self.box = None
            return
        self.box = (bx0, by0, bx1, by1)
        self.info.set(
            f"已选 {int((bx1 - bx0) / self.scale)} × {int((by1 - by0) / self.scale)} 像素，回车或点“保存为模板”。")

    def _box_to_image(self):
        if not self.box:
            return None
        x0, y0, x1, y1 = self.box
        return (x0 / self.scale, y0 / self.scale, x1 / self.scale, y1 / self.scale)

    def _save(self) -> None:
        box = self._box_to_image()
        if box is None:
            self.info.set("请先在画面上拖出要识别的区域。")
            return
        crop, roi = crop_and_roi(self.orig, box)
        if crop is None:
            self.info.set("框太小了，请重新框选（至少 8×8 像素）。")
            return

        out = templates_dir() / "dashboard.png"
        if not imwrite(out, crop):
            self.info.set(f"模板写入失败：{out}")
            return
        imwrite(captures_dir() / "calibration-source.png", self.orig)

        try:
            self.on_saved(out, roi, crop, self.w)
        except Exception:
            log.exception("保存模板回调失败")
        self.top.destroy()
