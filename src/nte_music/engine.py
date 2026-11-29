"""核心引擎：截屏 → 识别 → 状态机 → 播放控制。"""

from __future__ import annotations

import collections
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .capture import FrameSource
from .checkpoints import MultiDetector, MultiResult
from .config import Config
from .detector import MatchResult
from .paths import captures_dir
from .player import MusicPlayer, PlayerError
from .playlist import Playlist, pretty_name
from .winutil import WindowInfo, find_game_window, is_foreground, process_running

log = logging.getLogger(__name__)


@dataclass
class EngineStatus:
    game_running: bool = False
    window_found: bool = False
    window_title: str = ""
    backend: str = ""
    driving: bool = False
    frozen: bool = False            # 游戏不在前台，暂停判定
    score: float = 0.0
    threshold: float = 0.72
    enter_progress: int = 0
    exit_countdown: float = 0.0
    frames: int = 0
    fps: float = 0.0
    detect_ms: float = 0.0
    error: str = ""
    template_ok: bool = False
    template_name: str = ""
    track: str = ""
    playing: bool = False           # 真正在出声（暂停时为 False）
    paused: bool = False            # 暂停中（曲目还在）
    last_score_ts: float = 0.0
    scores: list[float] = field(default_factory=list)
    checkpoints: dict[str, float] = field(default_factory=dict)
    hit_keys: list[str] = field(default_factory=list)
    hit_weight: float = 0.0
    required_weight: float = 2.0
    music_on: bool = False


class AutoMusicEngine:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.playlist = Playlist(mode=config.get("play_mode", "loop_all"))
        self.player = MusicPlayer(
            volume=config.get("volume", 0.75),
            fade_in_sec=config.get("fade_in_sec", 0.8),
            fade_out_sec=config.get("fade_out_sec", 1.5),
        )
        self._player_error = ""

        self.detector = self._make_detector()
        self.source = FrameSource(self._window, config.get("capture_backend", "auto"), int(config.get("capture_fps", 4)))

        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._running = False
        self._status = EngineStatus(threshold=self.detector.threshold)
        self._sync_template_status()
        self._score_hist: collections.deque[float] = collections.deque(maxlen=60)

        # 状态机
        self._driving = False
        self._auto_started = False   # 当前播放是「上车自动」拉起的，还是用户手动点的
        self._enter_hits = 0
        self._last_hit_ts = 0.0
        self._pending_advance = False
        self._closing = False
        self._switch_pending = False   # 切歌单后等当前这首放完再进新歌单
        self._resume_index: int | None = None   # 上次下车时放到第几首
        self._resume_pos: float = 0.0           # 上次下车时的播放位置（秒）
        self._last_window: WindowInfo | None = None
        self._window_cache_ts = 0.0
        self._override: WindowInfo | None = None

        # 标定/预览要“立即抓一帧”，但抓帧必须在引擎线程里做
        # （DXGI 会话对象不能跨线程使用），所以用事件把活派给引擎线程。
        self._capture_req = threading.Event()
        self._capture_res: np.ndarray | None = None

        self.player.on_track_end = self._on_track_end
        self.player.on_stopped = self._on_player_stopped
        self.player.on_error = self._on_player_error

        self._load_playlist()

    # ------------------------------------------------------------------ 构造
    def _make_detector(self) -> MultiDetector:
        c = self.config
        return MultiDetector(
            c.get("checkpoints") or [],
            required_weight=float(c.get("required_weight", 2.0)),
            work_width=int(c.get("work_width", 1280)),
            template_width=int(c.get("template_width", 0) or 0),
            hints_override=bool(c.get("hints_override", True)),
        )

    def _window(self) -> WindowInfo | None:
        if self._override is not None:
            return self._override
        now = time.time()
        if self._last_window is not None and now - self._window_cache_ts < 2.0:
            return self._last_window
        win = find_game_window(self.config.get("watch_process", "HTGame.exe"))
        self._last_window = win
        self._window_cache_ts = now
        return win

    def set_window_override(self, win: WindowInfo | None) -> None:
        """测试用：强制指定目标窗口。"""
        self._override = win
        self.invalidate_window_cache()

    def invalidate_window_cache(self) -> None:
        self._last_window = None
        self._window_cache_ts = 0.0

    def _sync_template_status(self) -> None:
        det = self.detector
        enabled = [c for c in det.checkpoints if c.enabled]
        ready = [c for c in enabled if c.ready]
        self._status.template_ok = det.ready
        self._status.threshold = det.threshold
        self._status.template_name = (
            f"{len(ready)}/{len(enabled)} 已载入" if enabled else "未标定"
        )
        self._status.error = ("缺少检查点模板：" + "、".join(det.missing)) if det.missing else ""

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        if self._running:
            return
        try:
            self.player.start()
        except PlayerError as exc:
            self._player_error = str(exc)
            log.error("播放器启动失败：%s", exc)
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="engine", daemon=True)
        self._thread.start()
        log.info("引擎已启动")

    def stop(self) -> None:
        self._closing = True      # 先置位：避免 Player 线程把「停止」当成「放完了」再切歌
        self._running = False
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        self._thread = None
        try:
            self.player.stop_now()
        except Exception:
            pass
        self.source.close()
        log.info("引擎已停止")

    def shutdown(self) -> None:
        self.stop()
        self.player.shutdown()

    # ------------------------------------------------------------------ 配置热更新
    def reload_detector(self) -> bool:
        self.detector = self._make_detector()
        with self._lock:
            self._sync_template_status()
        return self.detector.ready

    def reload_playlist(self, keep_index: bool = True) -> None:
        old_index = self.playlist.index
        self._load_playlist()
        if keep_index:
            self.playlist.set_index(old_index)

    # ------------------------------------------------------------------ 歌单集合
    @property
    def active_playlist(self) -> str:
        return str(self.config.get("active_playlist") or "all")

    def playlist_entries(self) -> list[dict]:
        return list(self.config.get("playlists") or [])

    def _favorite_tracks(self) -> list[Path]:
        out: list[Path] = []
        for raw in self.config.get("favorites") or []:
            p = Path(raw)
            if p.is_file():
                out.append(p)
        return out

    def _custom_entry(self, pid: str) -> dict | None:
        for entry in self.playlist_entries():
            if str(entry.get("id")) == pid:
                return entry
        return None

    def _custom_tracks(self, pid: str) -> list[Path]:
        entry = self._custom_entry(pid)
        if not entry:
            return []
        return [Path(p) for p in entry.get("tracks") or [] if Path(p).is_file()]

    def _load_playlist(self) -> None:
        """按当前选中的歌单载入曲目：全部歌曲 / 收藏 / 自定义。"""
        key = self.active_playlist
        if key == "favorites":
            with self._lock:
                self.playlist.root = None
                self.playlist.load_explicit(self._favorite_tracks(), keep_index=True)
            log.info("歌单「收藏」载入 %d 首", len(self.playlist.tracks))
            return
        if key.startswith("pl_"):
            entry = self._custom_entry(key)
            with self._lock:
                self.playlist.root = None
                self.playlist.load_explicit(self._custom_tracks(key), keep_index=True)
            log.info("歌单「%s」载入 %d 首", entry.get("name") if entry else key,
                     len(self.playlist.tracks))
            return

        folder = self.config.get("music_dir", "")
        if not folder:
            return
        with self._lock:
            self.playlist.reload(
                Path(folder),
                self.config.get("playlist") or None,
                self.config.get("hidden") or None,
            )
        self.config["playlist"] = self.playlist.order_snapshot()
        log.info("歌单载入 %d 首（%s）", len(self.playlist.tracks), folder)

    def switch_playlist(self, key: str) -> None:
        """切换当前歌单。

        如果此刻正在放别的歌单里的歌：那首完整放完，再按当前播放方式进入新歌单
        （随机就从新歌单里随机挑一首，其它模式从第一首开始）。
        """
        was_playing = self.player.is_active
        self.config["active_playlist"] = key
        self.config.save()
        self.reload_playlist(keep_index=False)
        with self._lock:
            self.playlist.index = 0
        self._switch_pending = bool(was_playing)
        if self._switch_pending:
            log.info("已切到歌单「%s」，当前这首放完后生效", key)

    def persist_playlist_order(self) -> None:
        key = self.active_playlist
        if key == "favorites":
            self.config["favorites"] = [str(p) for p in self.playlist.tracks]
        elif key.startswith("pl_"):
            entry = self._custom_entry(key)
            if entry is not None:
                entry["tracks"] = [str(p) for p in self.playlist.tracks]
        else:
            self.config["playlist"] = self.playlist.order_snapshot()
        self.config.save()

    def hide_tracks(self, indices: list[int]) -> None:
        """把选中的歌从当前歌单里移除（不删文件）。"""
        key = self.active_playlist
        if key == "favorites":
            drop = {str(self.playlist.tracks[i]) for i in indices if 0 <= i < len(self.playlist.tracks)}
            self.config["favorites"] = [p for p in (self.config.get("favorites") or []) if p not in drop]
            self.config.save()
            self.reload_playlist()
            return
        if key.startswith("pl_"):
            entry = self._custom_entry(key)
            if entry is not None:
                drop = {str(self.playlist.tracks[i]) for i in indices if 0 <= i < len(self.playlist.tracks)}
                entry["tracks"] = [p for p in (entry.get("tracks") or []) if p not in drop]
                self.config.save()
                self.reload_playlist()
            return

        with self._lock:
            hidden = set(self.config.get("hidden") or [])
            root = self.playlist.root
            for i in indices:
                if root is None or not (0 <= i < len(self.playlist.tracks)):
                    continue
                try:
                    hidden.add(str(self.playlist.tracks[i].relative_to(root)))
                except ValueError:
                    continue
            self.config["hidden"] = sorted(hidden)
        self.config.save()
        self.reload_playlist()

    def restore_hidden_tracks(self) -> None:
        self.config["hidden"] = []
        self.config.save()
        self.reload_playlist()

    # ------------------------------------------------------------------ 手动控制（UI 线程调用）
    def toggle_play_pause(self) -> None:
        if self._driving:
            self._auto_started = True      # 车上手动播放/切歌，仍算本次行车会话
        st = self.player.state
        if st in ("playing", "fading"):
            self.player.fade_out_and_pause()     # 渐隐后暂停
        elif st == "paused":
            self.player.resume_with_fade()       # 渐显继续
        else:
            self._play_current()

    def next_track(self, manual: bool = True) -> None:
        if manual and self._driving:
            self._auto_started = True      # 行车中手动切歌，仍随下车停止
        with self._lock:
            nxt = self.playlist.advance(natural_end=False, keep_index_on_single_loop=False)
            self.config["playlist"] = self.playlist.order_snapshot()
        if nxt is not None:
            self.player.play_file(nxt)
        else:
            self.player.stop_now()

    def prev_track(self) -> None:
        if self._driving:
            self._auto_started = True
        with self._lock:
            prev = self.playlist.previous()
        if prev is not None:
            self.player.play_file(prev)

    def seek(self, seconds: float) -> bool:
        """拖动进度条后跳转（秒）。"""
        return self.player.seek(seconds)

    def play_index(self, i: int) -> None:
        self._switch_pending = False      # 用户手动点歌，取消「放完再切」的待办
        if self._driving:
            self._auto_started = True      # 行车中手动点歌，仍随下车停止
        with self._lock:
            self.playlist.set_index(i)
            track = self.playlist.current()
        if track is not None:
            self.player.play_file(track)

    def set_mode(self, mode: str) -> None:
        with self._lock:
            self.playlist.set_mode(mode)
        self.config["play_mode"] = mode
        self.config.save()

    def set_volume(self, volume: float) -> None:
        self.player.set_volume(volume)
        self.config["volume"] = round(float(volume), 3)

    def set_on_reenter(self, mode: str) -> None:
        if mode not in ("next", "restart", "resume"):
            mode = "next"
        self.config["on_reenter"] = mode
        self.config.save()

    # ------------------------------------------------------------------ 播放动作
    def _play_current(self) -> None:
        with self._lock:
            track = self.playlist.current()
        if track is None:
            return
        if not track.exists():
            log.warning("歌曲文件不存在：%s", track)
            return
        log.info("播放：%s", pretty_name(track))
        self.player.play_file(track)

    def _on_track_end(self) -> None:
        if self._closing:
            return
        with self._lock:
            if self._switch_pending:
                # 歌单是在放歌途中切的：这首放完，按播放方式进入新歌单
                self._switch_pending = False
                nxt = self.playlist.start_from_beginning()
                if nxt is None:
                    log.info("切歌单后新歌单是空的，停止播放")
                    return
                log.info("切歌单后从新歌单播放：%s", pretty_name(nxt))
            else:
                nxt = self.playlist.advance(natural_end=True, keep_index_on_single_loop=True)
        if nxt is None:
            log.info("顺序播放结束")
            return
        log.info("下一首：%s", pretty_name(nxt))
        self.player.play_file(nxt)

    def _on_player_stopped(self) -> None:
        if self._pending_advance:
            self._pending_advance = False
            mode = str(self.config.get("on_reenter", "next"))
            if mode == "next":
                with self._lock:
                    self.playlist.advance(natural_end=False, keep_index_on_single_loop=True)
                log.info("停车淡出完成，下次从《%s》开始", self.playlist.label())
            else:
                log.info("停车淡出完成，下次%s《%s》",
                         "重播" if mode == "restart" else "继续",
                         self.playlist.label())

    def _on_player_error(self, msg: str) -> None:
        self._player_error = msg
        log.error(msg)

    # ------------------------------------------------------------------ 主循环
    def _loop(self) -> None:
        proc = self.config.get("watch_process", "HTGame.exe")
        try:
            while self._running:
                t0 = time.perf_counter()
                try:
                    self._tick(proc)
                except Exception as exc:  # 任何单帧异常都不能把引擎打死
                    log.exception("检测循环异常")
                    with self._lock:
                        self._status.error = str(exc)
                    time.sleep(0.5)

                fps = max(1.0, float(self.config.get("capture_fps", 4)))
                elapsed = time.perf_counter() - t0
                time.sleep(max(0.01, 1.0 / fps - elapsed))
        finally:
            # 必须在引擎线程里释放采集器（DXGI 会话不能跨线程析构）
            self.source.close()

    def _sync_player(self) -> None:
        """每个 tick 都同步播放状态。

        以前这段逻辑只写在「成功截到画面」的分支里，导致游戏没开、切到后台、
        或者截屏失败时，播放条的图标和曲名都不更新——点了暂停图标也不变。
        """
        with self._lock:
            s = self._status
            s.playing = self.player.is_playing
            s.paused = self.player.is_paused
            cur = self.playlist.current()
            s.track = pretty_name(cur) if cur else ""

    def _tick(self, proc_name: str) -> None:
        if self._capture_req.is_set():
            self._serve_capture_request()
            return

        now = time.time()
        self._sync_player()
        win = self._window()
        running = win is not None or process_running(proc_name)

        if win is None:
            if self._driving:
                self._set_driving(False, reason="窗口消失")
            with self._lock:
                s = self._status
                s.game_running = running
                s.window_found = False
                s.frozen = False
                s.driving = False
                s.error = "" if running else "游戏未运行"
            self.source.close()
            return

        if self.config.get("require_foreground", True) and not is_foreground(win.hwnd):
            # 切出游戏：冻结判定，不打断正在放的音乐
            with self._lock:
                s = self._status
                s.game_running = True
                s.window_found = True
                s.window_title = win.title
                s.frozen = True
                s.backend = self.source.active_backend
            return

        if not self.source.ensure():
            with self._lock:
                s = self._status
                s.game_running = True
                s.window_found = True
                s.window_title = win.title
                s.frozen = False
                s.error = self.source.last_error or "截屏不可用"
            return

        frame = self.source.grab()
        if frame is None:
            return

        t1 = time.perf_counter()
        result: MultiResult = self.detector.detect(frame)
        detect_ms = (time.perf_counter() - t1) * 1000.0

        self._apply_state_machine(result.hit, now)

        self._score_hist.append(result.best_score)
        with self._lock:
            s = self._status
            s.game_running = True
            s.window_found = True
            s.window_title = win.title
            s.backend = self.source.active_backend
            s.frozen = False
            s.score = round(result.best_score, 4)
            s.threshold = self.detector.threshold
            s.detect_ms = round(detect_ms, 1)
            s.last_score_ts = now
            s.driving = self._driving
            s.enter_progress = self._enter_hits
            s.exit_countdown = (
                max(0.0, self.config.get("exit_buffer_sec", 3.0) - (now - self._last_hit_ts)) if self._driving else 0.0
            )
            s.frames = self.detector.frames
            enabled = [c for c in self.detector.checkpoints if c.enabled]
            ready = [c for c in enabled if c.ready]
            s.template_ok = self.detector.ready
            s.template_name = f"{len(ready)}/{len(enabled)} 已载入" if enabled else "未标定"
            s.error = self._player_error or (
                ("缺少检查点模板：" + "、".join(self.detector.missing)) if self.detector.missing else ""
            )
            s.scores = list(self._score_hist)
            s.checkpoints = dict(result.scores)
            s.hit_keys = list(result.hits)
            s.hit_weight = result.total_weight
            s.required_weight = self.detector.required_weight
            s.music_on = result.music_on

    def _apply_state_machine(self, hit: bool, now: float) -> None:
        buffer = float(self.config.get("exit_buffer_sec", 3.0))
        need = max(1, int(self.config.get("enter_hits", 2)))

        if not self._driving:
            if hit:
                self._enter_hits += 1
                self._last_hit_ts = now
                if self._enter_hits >= need:
                    self._set_driving(True, reason="检测到仪表盘")
            else:
                self._enter_hits = 0
            return

        if hit:
            self._last_hit_ts = now
            return
        if now - self._last_hit_ts >= buffer:
            self._set_driving(False, reason=f"仪表盘消失 {buffer:.1f}s")

    def _set_driving(self, driving: bool, reason: str = "") -> None:
        if driving == self._driving:
            return
        self._driving = driving
        self._enter_hits = 0
        if driving:
            log.info("上车（%s）→ 开始播放", reason)
            mode = str(self.config.get("on_reenter", "next"))
            if (mode in ("restart", "resume") and self.player.state == "stopped"
                    and self._resume_index is not None):
                # 重播/续播上一次那首
                with self._lock:
                    if 0 <= self._resume_index < len(self.playlist.tracks):
                        self.playlist.set_index(self._resume_index)
                self._play_current()
                if mode == "resume" and self._resume_pos > 1.0:
                    self.player.seek(self._resume_pos)
                    log.info("从 %.0f 秒继续", self._resume_pos)
                self._resume_index = None
                self._resume_pos = 0.0
            elif self.player.state == "paused":
                self.player.resume_with_fade()
            elif self.player.state == "stopped":
                self._play_current()
            self._pending_advance = False
            self._auto_started = True          # 这一轮是「上车自动播放」拉起的
        else:
            manual_only = bool(self.config.get("keep_manual_on_exit", True))
            if manual_only and not self._auto_started and self.player.is_active:
                # 这首是用户自己点开听的，不是「上车自动播放」拉起来的：
                # 下车（仪表盘消失）不应该把它掐掉。
                log.info("下车（%s）→ 当前是手动播放，保持播放", reason)
                return
            log.info("下车（%s）→ 淡出停止", reason)
            with self._lock:
                self._resume_index = self.playlist.index
                self._resume_pos = self.player.position_sec()
            if self.player.is_active:
                self._pending_advance = True
                self.player.fade_out_and_stop()
            self._auto_started = False         # 本次行车会话结束，下一次重新判定

    # ------------------------------------------------------------------ 查询
    def snapshot(self) -> EngineStatus:
        with self._lock:
            s = self._status
            return EngineStatus(
                game_running=s.game_running,
                window_found=s.window_found,
                window_title=s.window_title,
                backend=s.backend,
                driving=s.driving,
                frozen=s.frozen,
                score=s.score,
                threshold=s.threshold,
                enter_progress=s.enter_progress,
                exit_countdown=round(s.exit_countdown, 2),
                frames=s.frames,
                fps=float(self.config.get("capture_fps", 4)),
                detect_ms=s.detect_ms,
                error=s.error,
                template_ok=s.template_ok,
                template_name=s.template_name,
                track=s.track,
                playing=s.playing,
                paused=s.paused,
                last_score_ts=s.last_score_ts,
                scores=list(s.scores),
                checkpoints=dict(s.checkpoints),
                hit_keys=list(s.hit_keys),
                hit_weight=s.hit_weight,
                required_weight=s.required_weight,
                music_on=s.music_on,
            )

    def capture_once(self, timeout: float = 3.0) -> np.ndarray | None:
        """给标定/预览界面用：请引擎线程立刻抓一帧（不检查前台）。"""
        if not self._running:
            return None
        self._capture_res = None
        self._capture_req.set()
        end = time.time() + timeout
        while time.time() < end and self._capture_req.is_set():
            time.sleep(0.03)
        if self._capture_req.is_set():
            self._capture_req.clear()
            return None
        return self._capture_res

    def _serve_capture_request(self) -> None:
        res = None
        try:
            win = self._window()
            if win is not None and self.source.ensure():
                res = self.source.grab()
        finally:
            self._capture_res = res
            self._capture_req.clear()

    def save_frame(self, frame: np.ndarray, name: str = "diagnostic.png") -> Path:
        from .imgio import imwrite

        out = captures_dir() / name
        imwrite(out, frame)
        return out
