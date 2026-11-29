"""应用装配：配置 + 引擎 + 界面 + 托盘。"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import threading
import time
from pathlib import Path

import cv2
import tkinter as tk
from tkinter import messagebox, ttk

from . import autostart
from . import __version__
from .checkpoints import preset_box, roi_from_preset
from .config import Config
from .engine import AutoMusicEngine
from .imgio import imread, imwrite
from .paths import data_dir, logs_dir, templates_dir
from .playlist import pretty_name
from .trackinfo import TrackInfo, TrackInfoCache
from .training import LABELS, TrainingStore, evaluate, synthesize_template
from .tray import TrayIcon
from .ui import BG, SUB, TEXT, CalibrationWindow, Ui
from .winutil import open_folder

log = logging.getLogger(__name__)


def _ensure_tempdir() -> None:
    """把临时目录指到程序自己的 data 目录。

    pystray 显示托盘图标时要把图标写成临时 .ico；如果系统临时目录不可写
    （受限账户、被安全软件、或者沙箱），pystray 会整条链路失败，
    托盘图标永远加不上。指到 data\\tmp 就绕开了这个坑。
    """
    try:
        import tempfile

        d = data_dir() / "tmp"
        d.mkdir(parents=True, exist_ok=True)
        tempfile.tempdir = str(d)
        log.info("临时目录：%s", d)
    except Exception:
        log.debug("设置临时目录失败", exc_info=True)


def setup_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)

    fmt = logging.Formatter("%(asctime)s %(levelname)-7s [%(name)s] %(message)s", "%Y-%m-%d %H:%M:%S")

    # 日志文件打不开也不能让程序起不来：可能是权限、被占用、磁盘满。
    # 打不开就退化成「只输出到 stderr」，功能照常。
    try:
        fh = logging.handlers.RotatingFileHandler(
            logs_dir() / "nte-automusic.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except Exception:
        try:
            print("日志文件不可写，改为仅控制台输出：", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)
        except Exception:
            pass

    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    if sys.stderr is not None:  # --windowed 打包后 stderr 可能为 None
        root.addHandler(ch)


class PreviewWindow:
    """把“当前画面 + 匹配结果”显示出来，用于调阈值。"""

    def __init__(self, parent: tk.Misc, annotated_bgr, score: float, threshold: float, backend: str) -> None:
        self.top = tk.Toplevel(parent)
        self.top.title(f"检测预览 — 得分 {score:.3f} / 阈值 {threshold:.2f}（{backend}）")
        self.top.configure(bg=BG)
        self.top.attributes("-topmost", True)

        h, w = annotated_bgr.shape[:2]
        sw, sh = self.top.winfo_screenwidth(), self.top.winfo_screenheight()
        scale = min((sw * 0.9) / w, (sh * 0.82) / h, 1.0)
        pil = cv2.cvtColor(annotated_bgr, cv2.COLOR_BGR2RGB)
        from PIL import Image, ImageTk

        img = Image.fromarray(pil).resize((int(w * scale), int(h * scale)), Image.LANCZOS)
        self.photo = ImageTk.PhotoImage(img)

        canvas = tk.Canvas(self.top, width=img.width, height=img.height, bg="#000", highlightthickness=0)
        canvas.pack(padx=8, pady=8)
        canvas.create_image(0, 0, anchor="nw", image=self.photo)

        verdict = "✓ 判定为开车" if score >= threshold else "✗ 判定为未开车"
        color = "#3ddc84" if score >= threshold else "#ff6b6b"
        tk.Label(
            self.top,
            text=f"{verdict}　得分 {score:.3f}　阈值 {threshold:.2f}　后端 {backend}",
            bg=BG,
            fg=color,
            font=("Microsoft YaHei UI", 11, "bold"),
        ).pack(pady=(0, 8))
        ttk.Button(self.top, text="关闭", command=self.top.destroy).pack(pady=(0, 10))
        self.top.transient(parent)


class App:
    def __init__(self) -> None:
        self.config = Config().load()
        setup_logging()
        _ensure_tempdir()
        log.info("=" * 60)
        log.info("NTE-AutoMusic v%s 启动，数据目录：%s", __version__, data_dir())

        self.track_cache = TrackInfoCache()
        self.engine = AutoMusicEngine(self.config)
        self.training_store = TrainingStore()
        self.force_tray = False
        self.now_playing = None
        self._recording = False
        self._record_count = 0
        self._record_label = ""
        self.ui = Ui(self)
        self.tray = TrayIcon(self)

        self.ui.sync_from_config()
        self.ui.refresh_playlist_view()
        self.ui.sync_cal_targets()
        self._sync_autostart_state()
        if not self.engine.detector.ready:
            # 首次使用直接把人带到“检测”页去标定
            try:
                self.ui.show_page("detect")
            except Exception:
                pass

        self.engine.start()
        self.tray.start()
        self._start_hotkey()
        self._ensure_watcher()
        self._prime_metadata()
        log.info("监听进程：%s，音乐目录：%s", self.config.get("watch_process"), self.config.get("music_dir"))

    def _ensure_watcher(self) -> None:
        """主程序启动时保证监听器也在跑。

        「游戏启动时自动拉起本程序」完全依赖监听器进程（--watch）。以前只有登录时
        由启动项拉起它，一旦监听器被关掉（或启动项没写成功），联动就悄悄失效了。
        这里让主程序自己补上，用户只要开过一次程序，联动就会恢复。
        """
        try:
            if not self.config.get("watch_game", True):
                return
            from . import autostart

            if autostart.watch_running():
                return
            if autostart.spawn_watch():
                log.info("监听器未在运行，已自动补启动")
        except Exception:
            log.debug("补启动监听器失败", exc_info=True)

    # ------------------------------------------------------------------ 运行
    def _start_hotkey(self) -> None:
        """注册全局快捷键（系统级）。"""
        try:
            from . import shortcuts
            from .hotkey import GlobalHotkeys

            def dispatch(action: str) -> None:
                try:
                    self.ui.root.after(0, self.ui._run_hotkey_action, action)
                except Exception:
                    pass

            def changed() -> None:
                try:
                    self.ui.root.after(0, self.ui._refresh_gkey_rows)
                except Exception:
                    pass

            self.global_hotkeys = GlobalHotkeys(dispatch, on_change=changed)
            self.global_hotkeys.start(shortcuts.sanitize_global(self.config.get("gkeys")))
        except Exception:
            log.debug("启动全局快捷键失败", exc_info=True)

    def gkeys(self) -> dict[str, str]:
        from . import shortcuts

        return shortcuts.sanitize_global(self.config.get("gkeys"))

    def gkey_status(self) -> dict[str, bool]:
        try:
            return self.global_hotkeys.status()
        except Exception:
            return {}

    def set_gkey(self, action: str, combo: str) -> tuple[bool, str]:
        """设置一个全局快捷键；被占用/冲突时返回 (False, 原因)。"""
        from . import shortcuts

        mapping = self.gkeys()
        combo = (combo or "").strip().lower()
        if combo:
            from .hotkey import combo_to_mods_vk

            if combo_to_mods_vk(combo) is None:
                return False, "这个组合键无法注册（需要 Ctrl/Alt/Shift + 字母或方向键）"
            for other, value in mapping.items():
                if other != action and value == combo:
                    return False, f"和「{shortcuts.LABELS.get(other, other)}」的全局键重复"
        mapping[action] = combo
        self.config["gkeys"] = mapping
        self.config.save()
        try:
            self.global_hotkeys.reregister(mapping)
        except Exception:
            pass
        log.info("全局快捷键：%s -> %s", action, combo or "（未设置）")
        return True, ""

    def reset_gkeys(self) -> None:
        self.config["gkeys"] = {}
        self.config.save()
        try:
            self.global_hotkeys.reregister(self.gkeys())
        except Exception:
            pass

    def run(self) -> None:
        def _maybe_hide() -> None:
            if self.tray.failed:
                # 托盘加不上不能就那样把窗口杵在桌面上：改成最小化到任务栏，
                # 至少和「隐藏」的意图一致，用户点任务栏就能回来。
                log.warning("托盘不可用，改为最小化到任务栏")
            if self.force_tray or self.config.get("start_minimized", True):
                self.ui.hide()
                log.info("已最小化到托盘，双击托盘图标打开面板")

        self.ui.root.after(900, _maybe_hide)
        self.ui.root.mainloop()

    def quit_app(self) -> None:
        log.info("正在退出…")

        def _do():
            try:
                self.config.save()
            except Exception:
                pass
            try:
                self.engine.shutdown()
            except Exception:
                log.exception("关闭引擎失败")
            try:
                self.tray.stop()
            except Exception:
                pass
            self.ui.destroy()

        try:
            self.ui.root.after(0, _do)
        except Exception:
            _do()

    # ------------------------------------------------------------------ 托盘/界面桥接
    @property
    def listening(self) -> bool:
        return getattr(self.engine, "_running", False)

    @property
    def tray_track_text(self) -> str:
        s = self.engine.snapshot()
        return s.track or "（无歌曲）"

    @property
    def tray_status_text(self) -> str:
        s = self.engine.snapshot()
        if s.driving:
            return "状态：开车中 · 自动播放"
        if s.frozen:
            return "状态：已切出游戏"
        if not s.game_running:
            return "状态：游戏未运行"
        return "状态：等待上车"

    def can_fix_tray_by_elevating(self) -> bool:
        """托盘失败是不是「权限低于资源管理器」导致的、并且能靠提权修复。"""
        try:
            from . import winutil

            needs, _mine, _shell = winutil.tray_needs_elevation()
            return bool(needs)
        except Exception:
            return False

    def restart_elevated(self) -> bool:
        """以管理员身份重新启动自己（用于让托盘图标可用）。

        注意：**确认新进程起来了才退出自己**。之前是先 quit 再请求提权，
        提权被系统拦掉时窗口就凭空消失，用户只能重开。
        """
        try:
            from . import winutil

            args = ["--elevated-ok"]
            if self.config.get("start_minimized", True):
                args.append("--tray")
            ok = winutil.relaunch_elevated_async(args, timeout=10.0)
            log.info("请求以管理员身份重启：%s", ok)
            if ok:
                # 已经交给新实例了，这里才退出
                self.quit_app()
            return ok
        except Exception:
            log.exception("提权重启失败")
            return False

    def check_tray(self) -> tuple[bool, str]:
        """托盘自检：把托盘图标的真实状态和 Win32 错误码回报给界面。

        不做「重启托盘」这种操作——失败通常是权限/系统策略导致的，重试大概率还是失败，
        反而可能卡住界面；这里只如实报告。
        """
        from . import winutil

        tray = self.tray
        mine = winutil.integrity_level()
        shell = winutil.shell_integrity_level()

        def _il(v) -> str:
            return {0x1000: "低", 0x2000: "中", 0x3000: "高", 0x4000: "系统"}.get(v or 0, str(v or "未知"))

        info = f"本程序权限：{_il(mine)}　资源管理器：{_il(shell)}"

        if tray.visible:
            return True, (f"托盘图标已经在任务栏里。\n\n{info}\n\n"
                          "如果眼睛看不到，是 Windows 把它折叠或隐藏了：\n"
                          "设置 → 个性化 → 任务栏 → 通知区域 →「选择哪些图标显示在任务栏上」\n"
                          "把 NTE-AutoMusic 打开即可。")
        return False, (
            "托盘图标没能加进任务栏。\n\n"
            f"{info}\n"
            f"失败阶段：{tray.last_stage or '未知'}\n"
            f"Win32 错误码：{tray.last_error or '无'}\n\n"
            "常见原因：\n"
            "· 错误码 5 → 程序权限低于资源管理器，系统不允许加托盘图标；\n"
            "  点下面的「是」会以管理员身份重启一次，之后托盘就能用。\n"
            "· 错误码 0 → 系统策略/安全软件拦截了通知区域。"
        )

    def show_window(self) -> None:
        self.ui.root.after(0, self.ui.show)

    # ------------------------------------------------------------------ 播放动作
    def toggle_play(self) -> None:
        self.engine.toggle_play_pause()
        self.ui.root.after(0, self.ui.refresh_playlist_view)

    def next_track(self) -> None:
        self.engine.next_track()
        self.ui.root.after(0, self.ui.refresh_playlist_view)

    def prev_track(self) -> None:
        self.engine.prev_track()
        self.ui.root.after(0, self.ui.refresh_playlist_view)

    def seek(self, seconds: float) -> None:
        """拖动进度条后跳转。"""
        try:
            if self.engine.seek(seconds):
                log.info("跳转到 %.1f 秒", seconds)
        except Exception:
            log.warning("跳转失败", exc_info=True)

    def play_index(self, i: int) -> None:
        self.engine.play_index(i)
        self.ui.root.after(150, self.ui.refresh_playlist_view)

    def set_mode(self, mode: str) -> None:
        self.engine.set_mode(mode)
        self.ui.root.after(0, self.ui.refresh_playlist_view)

    def set_volume(self, v: float) -> None:
        self.engine.set_volume(v)
        # 拖动滑块会连续触发，防抖后再落盘
        if getattr(self, "_vol_job", None) is not None:
            try:
                self.ui.root.after_cancel(self._vol_job)
            except Exception:
                pass
        self._vol_job = self.ui.root.after(800, self._persist_volume)

    def _persist_volume(self) -> None:
        self._vol_job = None
        self.config.save()

    # ------------------------------------------------------------------ 歌单
    def track_info(self, path: Path | str) -> TrackInfo:
        return self.track_cache.get(Path(path))

    def cover_path(self, path: Path | str) -> Path | None:
        """歌曲内嵌的封面图（没有则 None，界面会退回黑胶占位图）。"""
        try:
            return self.track_cache.cover(Path(path))
        except Exception:
            return None

    def show_now_playing(self) -> None:
        """点播放条封面：切到内嵌的「正在播放」页（不再另开窗口）。"""
        try:
            self.ui.show_page("nowplaying")
        except Exception:
            log.warning("打开正在播放页失败", exc_info=True)

    def toggle_queue(self) -> None:
        """播放条右侧的「播放列表」按钮：弹出/收起当前队列。"""
        try:
            panel = getattr(self, "queue_panel", None)
            if panel is not None and panel.alive:
                panel.close()
                self.queue_panel = None
                return
            from .queuepanel import QueuePanel

            self.queue_panel = QueuePanel(self)
        except Exception:
            log.warning("打开播放列表失败", exc_info=True)

    def _prime_metadata(self) -> None:
        paths = list(self.engine.playlist.tracks)
        if not paths:
            return

        def work() -> None:
            try:
                self.track_cache.prime(paths)
            finally:
                try:
                    self.ui.root.after(0, self.ui.refresh_playlist_view)
                except Exception:
                    pass

        threading.Thread(target=work, name="tags", daemon=True).start()

    def refresh_playlist(self) -> None:
        self.engine.reload_playlist()
        self.ui.refresh_playlist_view()
        self._prime_metadata()
        log.info("歌单已刷新，共 %d 首", len(self.engine.playlist.tracks))

    def open_music_folder(self) -> None:
        p = Path(self.config.get("music_dir", ""))
        try:
            p.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            messagebox.showerror("文件夹不可用", f"无法创建或访问：\n{p}\n\n{exc}")
            return

        ok, err = open_folder(p)
        if ok:
            return

        self._copy_text(str(p))
        messagebox.showinfo(
            "路径已复制",
            "这个运行环境不允许程序直接调起资源管理器。\n\n"
            f"文件夹路径已复制到剪贴板，粘贴到资源管理器地址栏回车即可：\n{p}\n\n"
            "小提示：把 NTE-AutoMusic.exe 放到普通目录、用资源管理器双击启动，"
            "「打开文件夹」和托盘图标就会正常工作。",
        )
        log.warning("打开文件夹失败：%s", err)

    def _copy_text(self, text: str) -> None:
        try:
            self.ui.root.clipboard_clear()
            self.ui.root.clipboard_append(text)
            self.ui.root.update_idletasks()
        except Exception:
            log.debug("复制到剪贴板失败", exc_info=True)

    def move_tracks(self, indices: list[int], delta: int) -> None:
        pl = self.engine.playlist
        order = list(range(len(pl.tracks)))
        sel = set(indices)
        seq = sorted(sel, reverse=delta > 0)
        moved = False
        for i in seq:
            j = i + delta
            if j < 0 or j >= len(order) or j in sel:
                continue
            order[i], order[j] = order[j], order[i]
            sel.discard(i)
            sel.add(j)
            moved = True
        if not moved:
            return
        pl.tracks = [pl.tracks[k] for k in order]
        cur = pl.current()
        if cur is not None:
            pl.index = pl.tracks.index(cur) if cur in pl.tracks else 0
        self.engine.persist_playlist_order()
        self.ui.refresh_playlist_view()

    def remove_tracks(self, indices: list[int]) -> None:
        self.engine.hide_tracks(indices)
        self.ui.refresh_playlist_view()
        log.info("已从歌单隐藏 %d 首（可在设置里恢复）", len(indices))

    # ------------------------------------------------------------------ 歌单集合
    def playlists(self) -> list[dict]:
        return self.engine.playlist_entries()

    def active_playlist(self) -> str:
        return self.engine.active_playlist

    def playlist_name(self, key: str) -> str:
        if key == "favorites":
            return "我的收藏"
        if key.startswith("pl_"):
            for entry in self.playlists():
                if str(entry.get("id")) == key:
                    return str(entry.get("name") or "未命名歌单")
        return "全部歌曲"

    def switch_playlist(self, key: str) -> None:
        if key == self.engine.active_playlist:
            self.ui.refresh_playlist_view()
            return
        self.engine.switch_playlist(key)
        self.ui.refresh_playlist_view()
        self.ui.refresh_playlist_sidebar()
        log.info("切换到歌单：%s", self.playlist_name(key))
        if getattr(self.engine, "_switch_pending", False):
            mode = self.engine.playlist.mode
            how = "随机挑一首" if mode == "shuffle" else "从第一首开始"
            try:
                self.ui.pl_hint.set(f"已切到「{self.playlist_name(key)}」，当前这首放完后{how}")
            except Exception:
                pass

    def create_playlist(self, name: str = "") -> str:
        name = (name or "").strip() or f"新建歌单 {len(self.playlists()) + 1}"
        pid = f"pl_{int(time.time() * 1000) % 10**9}"
        entry = {"id": pid, "name": name, "tracks": [], "created": int(time.time())}
        items = list(self.config.get("playlists") or [])
        items.append(entry)
        self.config["playlists"] = items
        self.config.save()
        self.ui.refresh_playlist_sidebar()
        log.info("新建歌单：%s", name)
        return pid

    def rename_playlist(self, key: str, name: str) -> None:
        name = (name or "").strip()
        if not name:
            return
        for entry in self.config.get("playlists") or []:
            if str(entry.get("id")) == key:
                entry["name"] = name
                self.config.save()
                self.ui.refresh_playlist_sidebar()
                return

    def delete_playlist(self, key: str) -> None:
        items = [e for e in (self.config.get("playlists") or []) if str(e.get("id")) != key]
        self.config["playlists"] = items
        if self.engine.active_playlist == key:
            self.config["active_playlist"] = "all"
        self.config.save()
        self.engine.reload_playlist(keep_index=False)
        self.ui.refresh_playlist_sidebar()
        self.ui.refresh_playlist_view()
        log.info("删除歌单：%s", key)

    def all_tracks(self) -> list:
        """音乐文件夹里的全部曲目（「添加歌曲」对话框的来源，与当前歌单无关）。"""
        try:
            from .playlist import scan_folder

            root = self.config.get("music_dir") or ""
            if root:
                found = scan_folder(root, recursive=True)
                if found:
                    return found
        except Exception:
            log.debug("扫描音乐目录失败", exc_info=True)
        try:
            return list(self.engine.playlist.tracks)
        except Exception:
            return []

    def add_to_playlist(self, key: str, paths: list) -> int:
        """把曲目加进指定歌单，返回新增数量。"""
        added = 0
        if key == "favorites":
            fav = self.favorites()
            for p in paths:
                if str(p) not in fav:
                    fav.add(str(p))
                    added += 1
            self.config["favorites"] = sorted(fav)
        else:
            for entry in self.config.get("playlists") or []:
                if str(entry.get("id")) != key:
                    continue
                tracks = list(entry.get("tracks") or [])
                existing = {str(t) for t in tracks}
                for p in paths:
                    if str(p) not in existing:
                        tracks.append(str(p))
                        existing.add(str(p))
                        added += 1
                entry["tracks"] = tracks
                break
        self.config.save()
        if self.engine.active_playlist == key:
            self.engine.reload_playlist(keep_index=True)
            self.ui.refresh_playlist_view()
        self.ui.refresh_playlist_sidebar()
        log.info("加入歌单 %s：新增 %d 首", self.playlist_name(key), added)
        return added


    def favorites(self) -> set[str]:
        return {str(p) for p in (self.config.get("favorites") or [])}

    def is_favorite(self, path) -> bool:
        return str(path) in self.favorites()

    def set_favorite(self, paths: list, value: bool) -> None:
        fav = self.favorites()
        for p in paths:
            if value:
                fav.add(str(p))
            else:
                fav.discard(str(p))
        self.config["favorites"] = sorted(fav)
        self.config.save()
        if self.engine.active_playlist == "favorites":
            self.engine.reload_playlist(keep_index=True)
        log.info("%s收藏 %d 首（共 %d 首收藏）", "加入" if value else "取消",
                 len(paths), len(fav))

    def reorder_tracks(self, paths: list) -> None:
        """按给定顺序重排整个歌单（拖拽排序用）。"""
        pl = self.engine.playlist
        known = set(pl.tracks)
        new_order = [p for p in paths if p in known]
        # 补上可能不在视图里的（例如被搜索过滤掉的），保持它们原来的相对顺序
        for p in pl.tracks:
            if p not in new_order:
                new_order.append(p)
        if len(new_order) != len(pl.tracks):
            return
        current = pl.current()
        pl.tracks[:] = new_order
        if current is not None and current in pl.tracks:
            pl.index = pl.tracks.index(current)
        self.engine.persist_playlist_order()
        self.ui.refresh_playlist_view()
        log.info("歌单顺序已调整（拖拽）")

    def move_track_to(self, path, index: int) -> None:
        """把某一首移到指定位置（「下一首播放」用）。"""
        pl = self.engine.playlist
        if path not in pl.tracks:
            return
        cur = pl.current()
        pl.tracks.remove(path)
        index = max(0, min(int(index), len(pl.tracks)))
        pl.tracks.insert(index, path)
        if cur is not None and cur in pl.tracks:
            pl.index = pl.tracks.index(cur)
        self.engine.persist_playlist_order()
        self.ui.refresh_playlist_view()

    def play_next(self, path) -> None:
        """插到当前曲目后面，相当于「下一首播放」。"""
        pl = self.engine.playlist
        cur = pl.current()
        if cur is None or path not in pl.tracks:
            self.ui.refresh_playlist_view()
            return
        target = pl.tracks.index(cur) + 1
        if pl.tracks.index(path) < target:
            target -= 1
        self.move_track_to(path, target)

    def move_tracks_to_bottom(self, indices: list[int]) -> None:
        pl = self.engine.playlist
        picked = [pl.tracks[i] for i in sorted(indices) if 0 <= i < len(pl.tracks)]
        if not picked:
            return
        cur = pl.current()
        rest = [p for p in pl.tracks if p not in picked]
        pl.tracks = rest + picked
        if cur is not None and cur in pl.tracks:
            pl.index = pl.tracks.index(cur)
        self.engine.persist_playlist_order()
        self.ui.refresh_playlist_view()

    def restore_hidden(self) -> None:
        self.engine.restore_hidden_tracks()
        self.ui.refresh_playlist_view()

    def set_music_dir(self, folder: str) -> None:
        folder = (folder or "").strip().strip('"')
        if not folder:
            return
        p = Path(folder)
        if not p.exists():
            messagebox.showerror("目录不存在", f"找不到目录：\n{p}")
            return
        self.config["music_dir"] = str(p)
        self.config.save()
        self.refresh_playlist()

    # ------------------------------------------------------------------ 设置
    def apply_detect_settings(self, threshold: float, enter_hits: int, exit_buffer: float, fps: float, backend: str) -> None:
        c = self.config
        c["threshold"] = round(float(threshold), 3)
        for cp in c.get("checkpoints") or []:
            if cp.get("key") == "dashboard":
                cp["threshold"] = round(float(threshold), 3)
        c["enter_hits"] = max(1, int(enter_hits))
        c["exit_buffer_sec"] = round(float(exit_buffer), 2)
        c["capture_fps"] = max(1, int(fps))
        c["capture_backend"] = backend
        c.save()

        self.engine.reload_detector()
        self.ui.sync_cal_targets()
        self.engine.source.fps = int(fps)
        if backend != self.engine.source.preferred:
            self.engine.source.preferred = backend
            self.engine.source.close()
        log.info("检测参数已更新：阈值 %.2f，上车帧数 %d，缓冲 %.1fs，%d fps，后端 %s",
                 threshold, enter_hits, exit_buffer, fps, backend)

    def apply_detection(self, weights: dict[str, int], required: int,
                        hints_override: bool, thresholds: dict[str, float]) -> None:
        """一次性应用权重 / 所需分 / 一票通过 / 各检查点阈值。"""
        c = self.config
        for cp in c.get("checkpoints") or []:
            key = cp.get("key")
            if key in weights:
                cp["weight"] = float(weights[key])
            if key in thresholds:
                cp["threshold"] = round(float(thresholds[key]), 2)
        c["required_weight"] = max(1, int(required))
        c["hints_override"] = bool(hints_override)
        c.save()
        self.engine.reload_detector()
        self.ui.refresh_weight_ui()
        log.info(
            "判定设置已更新：权重%s，阈值%s，所需 %s 分，一票通过=%s",
            weights, thresholds, c["required_weight"], c["hints_override"],
        )

    # ------------------------------------------------------------------ 训练
    @property
    def recording(self) -> bool:
        return self._recording

    @property
    def record_count(self) -> int:
        return self._record_count

    def start_recording(self, label: str, seconds: int = 10) -> None:
        if self._recording:
            return
        s = self.engine.snapshot()
        if not s.window_found:
            messagebox.showwarning("找不到游戏窗口", "请先把《异环》开起来，并保持窗口在前台。")
            return
        self._recording = True
        self._record_count = 0
        self._record_label = label
        self.ui.hide()

        def work() -> None:
            end = time.time() + max(3, int(seconds))
            while self._recording and time.time() < end:
                frame = self.engine.capture_once(timeout=2.0)
                if frame is not None and self.training_store.save_frame(frame, label):
                    self._record_count += 1
                time.sleep(0.4)
            self._recording = False
            self.ui.root.after(0, self._finish_recording)

        threading.Thread(target=work, name="train-capture", daemon=True).start()
        log.info("开始录制样本：%s，%s 秒", LABELS.get(label, label), seconds)

    def stop_recording(self) -> None:
        self._recording = False

    def _finish_recording(self) -> None:
        self.ui.show()
        name = LABELS.get(self._record_label, self._record_label)
        self.ui.on_recording_done(f"已保存 {self._record_count} 张「{name}」样本", self.training_store.counts())
        log.info("录制结束：%s 张（%s）", self._record_count, name)

    def evaluate_training(self, only_width: int | None = None) -> None:
        def work() -> None:
            try:
                det = self.engine._make_detector()
                ev = evaluate(self.training_store, det, only_width=only_width)
            except Exception:
                log.exception("训练评估失败")
                self.ui.root.after(0, lambda: self.ui.on_recording_done("评估失败，详情见日志", {}))
                return
            self.ui.root.after(0, lambda: self.ui.show_evaluation(ev))

        threading.Thread(target=work, name="train-eval", daemon=True).start()

    def training_widths(self) -> list[int]:
        """样本里出现过的分辨率（带缓存，样本数量/时间变了才重算）。"""
        from .training import group_by_width

        paths = self.training_store.list("in_car") + self.training_store.list("out_car")
        try:
            newest = max((p.stat().st_mtime for p in paths), default=0.0)
        except Exception:
            newest = 0.0
        stamp = (len(paths), newest)
        cache = getattr(self, "_widths_cache", None)
        if cache is not None and cache[0] == stamp:
            return cache[1]
        widths = sorted(group_by_width(paths).keys())
        self._widths_cache = (stamp, widths)
        return widths

    def apply_recommended_thresholds(self, ev) -> None:
        changed: dict[str, float] = {}
        for st in ev.stats:
            if getattr(st, "risky", False):
                continue
            if abs(st.recommended - st.current) < 0.005:
                continue
            for cp in self.config.get("checkpoints") or []:
                if cp.get("key") == st.key:
                    cp["threshold"] = round(st.recommended, 2)
                    changed[st.key] = round(st.recommended, 2)
        if not changed:
            messagebox.showinfo("阈值", "当前阈值已经接近推荐值，不需要调整。")
            return
        self.config.save()
        self.engine.reload_detector()
        self.ui.refresh_weight_ui()
        messagebox.showinfo("已应用", "已更新阈值：\n" + "\n".join(f"{k} → {v}" for k, v in changed.items()))
        log.info("按训练结果更新阈值：%s", changed)

    def synthesize_template(self, key: str, append: bool = False) -> None:
        """用「在车上」样本合成模板。

        append=False：用样本最多的那一组替换主模板；
        append=True ：把每个分辨率各合成一套，作为“变体”追加（多分辨率/多车型用）。
        """
        from .checkpoints import PRESETS, roi_from_preset
        from .training import group_by_width

        images = self.training_store.list("in_car")
        if len(images) < 5:
            messagebox.showwarning("样本不足", "「在车上」样本少于 5 张，先多录几段。")
            return

        cp = next((c for c in self.config.get("checkpoints") or [] if c.get("key") == key), None)
        if cp is None:
            messagebox.showerror("找不到检查点", f"配置里没有 {key}")
            return

        box = PRESETS.get(key)
        if box is None:
            roi = cp.get("roi") or [0.0, 0.0, 1.0, 1.0]
            box = tuple(roi)

        groups = {w: ps for w, ps in group_by_width(images).items() if len(ps) >= 3}
        if not groups:
            messagebox.showerror("合成失败", "没有哪个分辨率的样本够 3 张。")
            return

        made: list[tuple[int, "np.ndarray"]] = []
        for width in sorted(groups, key=lambda w: -len(groups[w])):
            tpl = synthesize_template(groups[width], list(box))
            if tpl is not None:
                made.append((width, tpl))
        if not made:
            messagebox.showerror("合成失败", "样本读不出来，或尺寸差异过大。")
            return

        def apply() -> None:
            if append:
                variants = cp.setdefault("variants", [])
                existing = {str(v.get("template")) for v in variants}
                added = 0
                for width, tpl in made:
                    name = f"{key}_v{width}.png"
                    if name in existing:
                        continue
                    out = templates_dir() / name
                    if not imwrite(out, tpl):
                        continue
                    variants.append({
                        "template": name,
                        "roi": roi_from_preset(key) or cp.get("roi"),
                        "threshold": round(float(cp.get("threshold", 0.7)), 2),
                        "width": int(width),
                        "note": f"{width}px",
                    })
                    added += 1
                if not added:
                    messagebox.showinfo("没有新增", "这些分辨率的变体已经存在了。")
                    return
                self.config.save()
                self.engine.reload_detector()
                self.ui.refresh_weight_ui()
                log.info("为 %s 追加了 %d 套变体模板", key, added)
                messagebox.showinfo("已追加", f"新增 {added} 套变体（{', '.join(f'{w}px' for w, _ in made)}），\n"
                                            "检测时任一命中就算看到这个元素。")
            else:
                width, tpl = max(made, key=lambda item: len(groups[item[0]]))
                out = templates_dir() / f"{key}.png"
                if not imwrite(out, tpl):
                    messagebox.showerror("写入失败", str(out))
                    return
                cp["template"] = out.name
                cp["roi"] = roi_from_preset(key) or cp.get("roi")
                cp["template_width"] = int(width)
                self.config.save()
                self.engine.reload_detector()
                self.ui.refresh_weight_ui()
                log.info("用 %d 张 %dpx 样本替换了 %s 的主模板", len(groups[width]), width, key)
                messagebox.showinfo("已替换", f"主模板已更新（基于 {width}px 的 {len(groups[width])} 张样本）。")

        self.ui.show_template_preview(made[0][1], str(cp.get("name") or key), apply)

    def clear_variants(self, key: str) -> None:
        for cp in self.config.get("checkpoints") or []:
            if cp.get("key") == key and cp.get("variants"):
                cp["variants"] = []
                self.config.save()
                self.engine.reload_detector()
                self.ui.refresh_weight_ui()
                log.info("清空了 %s 的模板变体", key)
                return
        messagebox.showinfo("变体", "这个检查点没有变体。")

    def open_training_folder(self) -> None:
        folder = self.training_store.root
        folder.mkdir(parents=True, exist_ok=True)
        ok, err = open_folder(folder)
        if ok:
            return
        self._copy_text(str(folder))
        log.warning("打开训练样本目录失败：%s", err)
        messagebox.showinfo(
            "路径已复制",
            "这个运行环境不允许程序直接调起资源管理器。\n\n"
            f"样本目录已复制到剪贴板，粘贴到资源管理器地址栏即可：\n{folder}\n\n"
            "也可以直接点「查看样本」，在程序里看。",
        )

    def show_training_samples(self) -> None:
        samples: list[tuple[Path, str]] = []
        for label in ("in_car", "out_car"):
            samples.extend((p, label) for p in self.training_store.list(label))
        if not samples:
            messagebox.showinfo("没有样本", "还没有录过样本。先用「录「在车上」/「录「不在车上」」录几段。")
            return
        self.ui.show_sample_gallery(samples)

    def clear_training_samples(self) -> None:
        if not messagebox.askyesno("确认", "删除所有训练样本？（不可恢复）"):
            return
        self.training_store.clear()
        self.ui.on_recording_done("样本已清空", self.training_store.counts())

    def set_audio(self, fade_in: float, fade_out: float) -> None:
        self.config["fade_in_sec"] = round(float(fade_in), 2)
        self.config["fade_out_sec"] = round(float(fade_out), 2)
        self.config.save()
        self.engine.player.fade_in_sec = float(fade_in)
        self.engine.player.fade_out_sec = float(fade_out)
        log.info("淡入 %.1fs / 淡出 %.1fs", fade_in, fade_out)

    def set_autostart(self, flag: bool) -> None:
        self.config["autostart_retry_at"] = 0     # 用户主动切换，立即重试
        ok = autostart.set_enabled("main", flag)
        self.config["autostart"] = bool(flag) and ok
        self.config.save()
        if flag and not ok:
            messagebox.showerror(
                "设置失败",
                "写入开机启动项失败（可能被杀软或权限设置拦截）。\n\n"
                "手动办法：按 Win+R 输入 shell:startup 回车，把本程序的快捷方式拖进打开的文件夹即可。",
            )
        log.info("开机自启：%s", "开" if flag and ok else "关")

    def set_watch_game(self, flag: bool) -> None:
        ok = autostart.set_enabled("watch", flag)
        self.config["watch_game"] = bool(flag) and ok
        self.config.save()
        if flag and not ok:
            messagebox.showerror(
                "设置失败",
                "写入「游戏启动时拉起」启动项失败（可能被杀软拦截）。",
            )
        log.info("异环启动时自动拉起：%s", "开" if flag and ok else "关")

    def sync_autostart(self) -> dict[str, str]:
        """启动时**只读**检查自启动项，不写注册表。

        以前这里会「发现不一致就补写」，结果每次启动都写一次注册表，
        火绒之类的杀软就会每次弹「是否允许修改启动项」。改成只读检查：
        真正写入只在用户点开关时发生，也就是**最多一次**确认。
        """
        want_main = bool(self.config.get("autostart", False))
        want_watch = bool(self.config.get("watch_game", False))
        status: dict[str, str] = {}
        for kind, want in (("main", want_main), ("watch", want_watch)):
            try:
                enabled = autostart.is_enabled(kind)
            except Exception:
                enabled = False
            if want and enabled:
                status[kind] = "已启用"
            elif want and not enabled:
                status[kind] = "未生效（把开关关掉再打开即可重写）"
            elif not want and enabled:
                status[kind] = "残留（把开关关掉即可清除）"
            else:
                status[kind] = "已关闭"
        # 首次运行自动注册一次（之后只读检查，避免每次启动都触发杀软询问）
        if not self.config.get("autostart_attempted"):
            need = (want_main and status.get("main") != "已启用") or \
                   (want_watch and status.get("watch") != "已启用")
            if need:
                self.config["autostart_attempted"] = True
                try:
                    self.config.save()
                except Exception:
                    pass
                log.info("首次运行：尝试自动注册启动项（只会尝试这一次）")
                try:
                    autostart.set_enabled("watch", bool(want_watch))
                    autostart.set_enabled("main", bool(want_main))
                except Exception:
                    log.debug("自动注册启动项失败", exc_info=True)
                for kind, want in (("main", want_main), ("watch", want_watch)):
                    try:
                        enabled = autostart.is_enabled(kind)
                    except Exception:
                        enabled = False
                    if want and enabled:
                        status[kind] = "已启用"
                    elif want and not enabled:
                        status[kind] = "未生效（把开关关掉再打开即可重写）"

        log.info("自启动检查：开机 %s / 游戏监听 %s", status.get("main"), status.get("watch"))
        return status

    def set_hide_mode(self, mode: str) -> None:
        """关闭窗口时：taskbar=最小化到任务栏 / tray=隐藏到托盘 / quit=直接退出程序。"""
        if mode not in ("taskbar", "tray", "quit"):
            mode = "tray"
        self.config["on_close"] = mode
        self.config["hide_to_tray"] = (mode == "tray")
        self.config.save()
        log.info("关闭窗口时：%s", {"taskbar": "最小化到任务栏",
                                    "tray": "隐藏到托盘",
                                    "quit": "退出程序"}[mode])


    # ------------------------------------------------------------------ 异环启动绑定
    def bind_status(self) -> str:
        path = str(self.config.get("game_exe") or "")
        if not path:
            return "未绑定（按进程名 %s 监听）" % self.config.get("watch_process", "HTGame.exe")
        return path

    def bind_game_exe(self, path) -> bool:
        """把某个启动项绑成「异环」的启动入口。"""
        from pathlib import Path

        p = Path(str(path).strip().strip('"'))
        if not p.exists():
            log.warning("绑定失败，文件不存在：%s", p)
            return False
        self.config["game_exe"] = str(p)
        self.config["watch_process"] = p.name
        self.config["watch_game"] = True
        self.config.save()
        log.info("已绑定异环启动项：%s（方式：%s）", p, self.config.get("game_bind_mode"))
        self._ensure_watcher()
        return True

    def unbind_game_exe(self) -> None:
        self.config["game_exe"] = ""
        self.config["watch_process"] = "HTGame.exe"
        self.config.save()
        log.info("已解除异环启动项绑定")

    def set_bind_mode(self, mode: str) -> None:
        if mode not in ("scan", "auto", "manual"):
            mode = "scan"
        self.config["game_bind_mode"] = mode
        self.config.save()
        log.info("绑定方式：%s", {"scan": "自动扫盘", "auto": "启动时自动绑定",
                                  "manual": "手动选择"}[mode])

    def set_scan_drive(self, drive: str) -> None:
        self.config["game_scan_drive"] = str(drive or "D:")
        self.config.save()

    # ------------------------------------------------------------------ 扫盘
    GAME_EXE_NAMES = ("htgame.exe", "ntegame.exe", "ntelauncher.exe",
                      "neverness.exe", "circular.exe")

    def take_scan_result(self):
        """取扫盘结果；None 表示还在扫。UI 用 after 轮询（Tk 不能跨线程调用）。"""
        hits = getattr(self, "_scan_hits", None)
        if hits is None:
            return None
        self._scan_hits = None
        return hits

    def scan_for_game(self, drive: str, max_hits: int = 40) -> None:
        """扫描指定盘/目录找异环的启动程序（后台线程，结果放 _scan_hits）。"""
        import threading

        from pathlib import Path

        def work() -> None:
            hits: list[str] = []
            raw = str(drive).strip().rstrip("\\/")
            root = Path(raw + ("\\" if len(raw) == 2 else ""))
            skip = {"windows", "$recycle.bin", "system volume information", "programdata",
                    "appdata", "node_modules", ".git", "dist", "build"}
            try:
                for cur, dirs, files in os.walk(root):
                    dirs[:] = [d for d in dirs if d.lower() not in skip]
                    depth = cur[len(str(root)):].count(os.sep)
                    if depth > 8:
                        dirs[:] = []
                        continue
                    for name in files:
                        low = name.lower()
                        if low in self.GAME_EXE_NAMES:
                            hits.append(str(Path(cur) / name))
                            if len(hits) >= max_hits:
                                raise StopIteration
            except StopIteration:
                pass
            except Exception:
                log.debug("扫盘失败", exc_info=True)
            self._scan_hits = hits

        self._scan_hits = None
        threading.Thread(target=work, name="scan-game", daemon=True).start()

    def try_capture_game_exe(self) -> str:
        """看看异环现在是不是在跑，返回它的 exe 路径（用于方式二）。"""
        import psutil

        names = {n for n in self.GAME_EXE_NAMES} | {
            str(self.config.get("watch_process") or "htgame.exe").lower()
        }
        try:
            for proc in psutil.process_iter(["exe", "name"]):
                exe = proc.info.get("exe") or ""
                name = (proc.info.get("name") or "").lower()
                if exe and (name in names or "htgame" in name):
                    return exe
        except Exception:
            log.debug("读取进程路径失败", exc_info=True)
        return ""
    # ------------------------------------------------------------------ 快捷键
    def hotkeys(self) -> dict[str, str]:
        from .shortcuts import sanitize

        return sanitize(self.config.get("hotkeys"))

    def set_hotkey(self, action: str, combo: str) -> bool:
        from .shortcuts import find_conflict, format_combo

        mapping = self.hotkeys()
        other = find_conflict(mapping, combo, skip_action=action)
        if other:
            messagebox.showwarning(
                "快捷键冲突",
                f"{format_combo(combo)} 已经被「{other}」占用了，换一个吧。",
            )
            return False
        mapping[action] = combo
        self.config["hotkeys"] = mapping
        self.config.save()
        log.info("快捷键已更新：%s -> %s", action, format_combo(combo))
        return True

    def reset_hotkeys(self) -> None:
        self.config["hotkeys"] = {}
        self.config.save()
        log.info("快捷键已恢复默认")

    def set_on_reenter(self, mode: str) -> None:
        self.engine.set_on_reenter(mode)
        log.info("重新上车时：%s", {"next": "播放下一首", "restart": "重播上次这首",
                                    "resume": "继续上次进度"}.get(mode, mode))

    def set_language(self, code: str) -> None:
        """界面语言：zh / en。静态文本立即切换，动态生成的文字重启后统一。"""
        self.config["language"] = "en" if str(code).lower().startswith("en") else "zh"
        self.config.save()
        log.info("界面语言：%s", self.config["language"])

    def set_keep_manual_on_exit(self, flag: bool) -> None:
        """判定逻辑：手动播放的歌，下车（仪表盘消失）是否自动停止。"""
        self.config["keep_manual_on_exit"] = bool(flag)
        self.config.save()
        log.info("手动播放下车处理：%s", "保持播放" if flag else "自动停止")

    def set_start_minimized(self, flag: bool) -> None:
        self.config["start_minimized"] = bool(flag)
        self.config.save()

    def _sync_autostart_state(self) -> None:
        """启动自检：注册表与配置对齐（换过目录、被清理过都会自动补回）。"""
        try:
            self.sync_autostart()
        except Exception:
            log.warning("自启动自检失败", exc_info=True)
        try:
            self.ui.refresh_autostart_hint()
        except Exception:
            pass

    # ------------------------------------------------------------------ 模板 / 标定
    def reload_template(self) -> None:
        ok = self.engine.reload_detector()
        self.ui.sync_cal_targets()
        if ok:
            log.info("检查点模板已重新加载：%s", self.engine.detector.template_path)
        else:
            missing = "、".join(self.engine.detector.missing) or "未知原因"
            log.warning("模板加载失败：%s", missing)
            messagebox.showwarning("模板未就绪", f"缺少这些模板：\n{missing}\n\n请点『一键自动标定』。")

    def _hide_and_capture(self, count: int = 1, gap: float = 0.0, on_done=None) -> None:
        """藏起自己 → 等画面露出来 → 抓帧 → 回主线程处理。"""
        self.ui.hide()

        def work() -> None:
            time.sleep(0.9)
            frames = []
            for i in range(count):
                if i and gap:
                    time.sleep(gap)
                frames.append(self.engine.capture_once())
            self.ui.root.after(0, lambda: (self.ui.show(), on_done(frames)))

        threading.Thread(target=work, name="calib-capture", daemon=True).start()

    # ---------------- 一键标定
    def auto_calibrate(self) -> None:
        s = self.engine.snapshot()
        if not s.window_found:
            messagebox.showwarning("找不到游戏窗口", "请先把《异环》开起来，并保持窗口在前台。")
            return
        if not messagebox.askokcancel(
            "一键自动标定",
            "请确认此刻**正在开车**（仪表盘、安全提示文字都在画面上）。\n\n"
            "程序会隐藏自己、截两张图（相隔 0.7 秒），按预设位置裁出四块模板，\n"
            "再用第二张图验证是否稳定。",
        ):
            return
        self._hide_and_capture(count=2, gap=0.7, on_done=self._apply_auto_calibration)

    def _apply_auto_calibration(self, frames: list) -> None:
        f1 = frames[0] if frames else None
        f2 = frames[1] if len(frames) > 1 else None
        if f1 is None:
            messagebox.showerror("截屏失败", "没有拿到游戏画面。\n可到「检测」页把截屏后端改成 GDI 再试。")
            return

        h, w = f1.shape[:2]
        cps = self.config.get("checkpoints") or []
        saved: list[str] = []
        for cp in cps:
            if not cp.get("enabled", True):
                continue
            box = preset_box(cp.get("key", ""))
            if not box:
                continue
            x, y, bw, bh = box
            x0, y0 = int(x * w), int(y * h)
            x1, y1 = int((x + bw) * w), int((y + bh) * h)
            if x1 - x0 < 8 or y1 - y0 < 8:
                continue
            crop = f1[y0:y1, x0:x1].copy()
            path = templates_dir() / str(cp.get("template") or f"{cp['key']}.png")
            if not imwrite(path, crop):
                log.warning("模板写入失败：%s", path)
                continue
            cp["roi"] = roi_from_preset(cp["key"])
            saved.append(cp["key"])

        if not saved:
            messagebox.showerror("标定失败", "没有可用的检查点区域，请检查配置。")
            return

        self.config["template_width"] = int(w)
        self.config["calibrated"] = True
        self.config.save()
        self.engine.reload_detector()
        self.ui.sync_cal_targets()

        lines = []
        weak = []
        if f2 is not None:
            res = self.engine.detector.detect(f2)
            for cp in self.engine.detector.checkpoints:
                if not cp.enabled:
                    continue
                sc = res.scores.get(cp.key, 0.0)
                ok = cp.key in res.hits
                lines.append(f"{'✓' if ok else '✗'} {cp.name}  {sc:.2f}  (阈值 {cp.threshold:.2f})")
                if sc < 0.5:
                    weak.append(cp.name)
        else:
            lines.append("（第二帧没抓到，跳过稳定性验证）")

        msg = "已按预设位置裁出模板：\n  " + "、".join(saved) + "\n\n"
        msg += "第二帧复测（同一场景隔 0.7 秒）：\n  " + "\n  ".join(lines)
        if weak:
            msg += "\n\n以下区域得分偏低：" + "、".join(weak)
            msg += "\n可能是当时不在车上、或游戏 UI 缩放与预设不一致，可在左侧单独框选重标。"
        messagebox.showinfo("自动标定完成", msg)
        log.info("自动标定完成：%s；复测：%s", saved, lines)

    # ---------------- 单独框选标定
    def start_calibration_selected(self) -> None:
        name = self.ui.cal_target.get()
        key = ""
        for cp in self.config.get("checkpoints") or []:
            if cp.get("name") == name:
                key = cp.get("key", "")
                break
        if not key:
            messagebox.showwarning("请选择目标", "先在左边下拉框里选要标定的检查点。")
            return
        self.start_calibration(key)

    def start_calibration(self, key: str) -> None:
        s = self.engine.snapshot()
        if not s.window_found:
            messagebox.showwarning("找不到游戏窗口", "请先把《异环》开起来，并保持窗口在前台。")
            return

        def done(frames: list) -> None:
            frame = frames[0] if frames else None
            if frame is None:
                messagebox.showerror("截屏失败", "没有拿到游戏画面。\n可到「检测」页把截屏后端改成 GDI 再试。")
                return
            CalibrationWindow(
                self.ui.root,
                frame,
                lambda path, roi, crop, width: self._on_cp_saved(key, path, roi, width),
            )

        self._hide_and_capture(count=1, on_done=done)

    def _on_cp_saved(self, key: str, path: Path, roi: list[float], frame_width: int = 0) -> None:
        cps = self.config.get("checkpoints") or []
        target = None
        for cp in cps:
            if cp.get("key") == key:
                target = cp
                break
        if target is None:
            messagebox.showerror("保存失败", f"配置里没有检查点 {key}")
            return
        target["template"] = path.name
        target["roi"] = [round(float(v), 5) for v in roi]
        if frame_width:
            self.config["template_width"] = int(frame_width)
        self.config["calibrated"] = True
        self.config.save()
        self.engine.reload_detector()
        self.ui.sync_cal_targets()

        score_txt = ""
        try:
            src = data_dir() / "captures" / "calibration-source.png"
            if src.exists():
                img = imread(src)
                if img is not None:
                    res = self.engine.detector.detect(img)
                    cp = self.engine.detector.get(key)
                    sc = res.scores.get(key, 0.0)
                    thr = cp.threshold if cp else 0.0
                    score_txt = f"\n\n自检：{target.get('name', key)} 得分 {sc:.3f}（阈值 {thr:.2f}）"
        except Exception:
            log.exception("模板自检失败")

        messagebox.showinfo("已保存", f"检查点「{target.get('name', key)}」模板：\n{path}{score_txt}")
        log.info("检查点 %s 模板已保存：%s", key, path)

    def preview_frame(self) -> None:
        def done(frames: list) -> None:
            frame = frames[0] if frames else None
            if frame is None:
                messagebox.showerror("截屏失败", "没拿到游戏画面。")
                return
            res = self.engine.detector.detect(frame)
            vis = self.engine.detector.annotate(frame, res)
            self.engine.save_frame(vis, "preview.png")
            backend = self.engine.source.active_backend
            PreviewWindow(self.ui.root, vis, res.best_score, self.engine.detector.threshold, backend)

        self._hide_and_capture(count=1, on_done=done)


def main() -> None:
    from .winutil import enable_dpi_awareness

    enable_dpi_awareness()
    app = App()
    app.run()
