"""播放器：pygame.mixer，支持淡入淡出、暂停续播、音量调节。"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable


class PlayerError(RuntimeError):
    pass


class MusicPlayer:
    """单线程轮询 pygame 的播放状态，对外只暴露简单的命令方法。

    回调（均在工作线程里触发，接收方需自行保证线程安全）：
      * on_track_end()  —— 一首歌自然放完
      * on_stopped()    —— 淡出结束、彻底停下
      * on_error(msg)   —— 解码/设备错误
    """

    def __init__(
        self,
        volume: float = 0.75,
        fade_in_sec: float = 0.8,
        fade_out_sec: float = 1.5,
    ) -> None:
        self.volume = max(0.0, min(1.0, float(volume)))
        self.fade_in_sec = max(0.0, float(fade_in_sec))
        self.fade_out_sec = max(0.0, float(fade_out_sec))

        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._running = False
        self._state = "stopped"          # stopped / playing / paused / fading
        self._path: Path | None = None
        self._initialized = False
        self._seek_base = 0.0            # 上次 seek 的起点（get_pos 会从 0 重新算）
        self._fade_from = 1.0            # 淡出起始音量
        self._fade_started = 0.0         # 淡出开始时刻（monotonic）
        self._fade_zeroed_at: float | None = None  # 音量已降到 0 的时刻
        self._fade_mode: str | None = None         # out_stop / out_pause / in

        self.on_track_end: Callable[[], None] | None = None
        self.on_stopped: Callable[[], None] | None = None
        self.on_error: Callable[[str], None] | None = None

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        if self._initialized:
            return
        try:
            import pygame

            pygame.mixer.pre_init(frequency=44100, size=-16, channels=2, buffer=1024)
            pygame.mixer.init()
        except Exception as exc:
            raise PlayerError(f"音频设备初始化失败：{exc}") from exc
        self._initialized = True
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="player", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._running = False
        try:
            import pygame

            if self._initialized:
                pygame.mixer.music.stop()
                pygame.mixer.quit()
        except Exception:
            pass
        self._initialized = False

    # ------------------------------------------------------------------ 内部
    def _loop(self) -> None:
        import pygame

        while self._running:
            state = self._state
            # 淡出时用更细的步长，音量曲线才不会被切成 100ms 的台阶
            time.sleep(0.03 if state == "fading" else 0.1)
            try:
                if self._state == "fading":
                    self._step_fade()
                    continue
                # 睡眠期间状态可能已经被暂停/停止改掉；而且这个 pygame 版本里
                # 暂停时 get_busy() 会返回 False，直接拿它判断「放完了」会被当成
                # 播放结束而自动切歌。所以必须以最新状态为准。
                if self._state != "playing":
                    continue
                busy = pygame.mixer.music.get_busy()
            except Exception:
                busy = False
            if not busy and self._state == "playing":
                with self._lock:
                    self._state = "stopped"
                self._fire(self.on_track_end)

    def _step_fade(self) -> None:
        """自己按曲线调音量：淡出到 0 后 stop/暂停，或从 0 淡入。

        直接用 pygame 的 fadeout 有两个问题：结尾是线性降到 0，听觉上会「咔」一下
        断掉；而且中途被打断不好接。这里用曲线收尾，淡入用 (t)^1.2。
        """
        import pygame

        mode = self._fade_mode or "out_stop"
        # 暂停/继续的过渡：比「停车淡出」短，但要听得出渐变，约 0.8～0.9 秒
        if mode == "in":
            dur = max(0.5, min(2.0, self.fade_in_sec or 0.8))
        elif mode == "out_pause":
            dur = max(0.5, min(2.0, (self.fade_out_sec or 1.5) * 0.6))
        else:
            dur = max(0.2, self.fade_out_sec)
        t = (time.monotonic() - self._fade_started) / dur

        try:
            if mode == "in":
                if t >= 1.0:
                    pygame.mixer.music.set_volume(self.volume)
                    with self._lock:
                        self._state = "playing"
                        self._fade_mode = None
                    return
                gain = max(0.0, min(1.0, t)) ** 1.2
                pygame.mixer.music.set_volume(self.volume * gain)
                return

            if t >= 1.0:
                # 先降到 0 停 60ms 再收尾：缓冲区里还有一点声音，直接停会有「咔」的一声
                if self._fade_zeroed_at is None:
                    pygame.mixer.music.set_volume(0.0)
                    self._fade_zeroed_at = time.monotonic()
                    return
                if time.monotonic() - self._fade_zeroed_at < 0.06:
                    return
                if mode == "out_pause":
                    # 暂停：保留进度，音量恢复到设定值，下次继续时从 0 淡入
                    pygame.mixer.music.pause()
                    pygame.mixer.music.set_volume(self.volume)
                    with self._lock:
                        self._state = "paused"
                        self._fade_mode = None
                    return
                pygame.mixer.music.set_volume(self.volume)
                pygame.mixer.music.stop()
                with self._lock:
                    self._state = "stopped"
                    self._path = None
                    self._fade_mode = None
                self._fire(self.on_stopped)
                return
            gain = max(0.0, (1.0 - t) ** 1.6)
            pygame.mixer.music.set_volume(self._fade_from * gain)
        except Exception:
            with self._lock:
                self._state = "stopped"
                self._fade_mode = None
            self._fire(self.on_stopped)

    @staticmethod
    def _fire(cb: Callable[[], None] | None) -> None:
        if cb is None:
            return
        try:
            cb()
        except Exception:
            pass

    def _error(self, msg: str) -> None:
        if self.on_error:
            try:
                self.on_error(msg)
            except Exception:
                pass

    # ------------------------------------------------------------------ 命令
    def play_file(self, path: Path | str, fade_in: bool = True) -> bool:
        import pygame

        path = Path(path)
        if not self._initialized or not self._running:
            return False
        if not pygame.mixer.get_init():
            # 音频设备被别处占过 / 退出过程中被 quit 过，再试一次
            try:
                pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=1024)
            except Exception as exc:
                self._error(f"音频设备初始化失败：{exc}")
                return False
        try:
            pygame.mixer.music.load(str(path))
        except Exception as exc:
            self._error(f"无法播放 {path.name}：{exc}")
            return False
        fade_ms = int(self.fade_in_sec * 1000) if fade_in else 0
        try:
            pygame.mixer.music.set_volume(self.volume)
            pygame.mixer.music.play(loops=0, start=0.0, fade_ms=fade_ms)
        except Exception as exc:
            self._error(f"播放失败 {path.name}：{exc}")
            return False
        with self._lock:
            self._path = path
            self._state = "playing"
            self._seek_base = 0.0
            self._fade_zeroed_at = None
        return True

    def fade_out_and_stop(self) -> None:
        self._fade_mode = "out_stop"
        if not self._initialized or self._state == "stopped":
            return
        with self._lock:
            self._fade_from = self.volume
            self._fade_started = time.monotonic()
            self._fade_zeroed_at = None
            self._state = "fading"

    def stop_now(self) -> None:
        import pygame

        if not self._initialized:
            return
        try:
            pygame.mixer.music.stop()
        except Exception:
            pass
        with self._lock:
            self._state = "stopped"
            self._path = None

    def fade_out_and_pause(self) -> None:
        """按下暂停：先淡出到 0 再暂停，避免「咔」的一声。"""
        import time as _t

        if not self._initialized:
            return
        with self._lock:
            if self._state not in ("playing", "fading"):
                self.pause()
                return
            self._fade_mode = "out_pause"
            self._fade_from = float(self.volume)
            self._fade_started = _t.monotonic()
            self._fade_zeroed_at = None
            self._state = "fading"

    def resume_with_fade(self) -> None:
        """继续播放：从 0 淡入到设定音量。"""
        import time as _t

        import pygame

        if not self._initialized:
            return
        try:
            pygame.mixer.music.set_volume(0.0)
            pygame.mixer.music.unpause()
            with self._lock:
                self._fade_mode = "in"
                self._fade_started = _t.monotonic()
                self._state = "fading"
        except Exception:
            pass

    def pause(self) -> None:
        import pygame

        if not self._initialized:
            return
        try:
            pygame.mixer.music.pause()
            self._state = "paused"
        except Exception:
            pass

    def resume(self) -> None:
        import pygame

        if not self._initialized:
            return
        try:
            pygame.mixer.music.unpause()
            self._state = "playing"
        except Exception:
            pass

    def set_volume(self, volume: float) -> None:
        import pygame

        self.volume = max(0.0, min(1.0, float(volume)))
        if not self._initialized:
            return
        try:
            pygame.mixer.music.set_volume(self.volume)
        except Exception:
            pass

    # ------------------------------------------------------------------ 状态
    @property
    def state(self) -> str:
        return self._state

    @property
    def is_active(self) -> bool:
        return self._state in ("playing", "paused", "fading")

    @property
    def is_playing(self) -> bool:
        """真正在出声（暂停时是 False）。界面图标要用这个，别用 is_active。"""
        return self._state in ("playing", "fading")

    @property
    def is_paused(self) -> bool:
        return self._state == "paused"

    @property
    def current_path(self) -> Path | None:
        return self._path

    def seek(self, seconds: float) -> bool:
        """跳到指定秒数（拖动进度条用）。

        SDL 的做法是重新从该位置开始 play，所以 get_pos() 会归零，
        这里用 _seek_base 记住起点，position_sec() 再加回来。
        """
        import pygame

        if not self._initialized or self._path is None:
            return False
        target = max(0.0, float(seconds))
        if not pygame.mixer.get_init():
            return False
        try:
            pygame.mixer.music.play(loops=0, start=target)
            pygame.mixer.music.set_volume(self.volume)
            with self._lock:
                self._seek_base = target
                if self._state == "paused":
                    pygame.mixer.music.pause()
                elif self._state == "stopped":
                    pygame.mixer.music.pause()
                    self._state = "paused"
            return True
        except Exception as exc:
            self._error(f"跳转失败：{exc}")
            return False

    def position_sec(self) -> float:
        try:
            import pygame

            pos = pygame.mixer.music.get_pos()
            return max(0.0, self._seek_base + pos / 1000.0)
        except Exception:
            return 0.0
