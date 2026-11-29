"""截屏后端：DXGI 桌面复制 → GDI 位图 → WGC 窗口捕获，自动降级。

统一约定：grab() 返回 BGR uint8 的 ndarray，内容为**游戏客户区**，
坐标原点在客户区左上角。ROI 一律用归一化坐标保存，换后端/换分辨率
都能对上。

后端优先级说明（实测结论）：
* DXGI：独占全屏、无边框窗口都能抓，本机最可靠，默认首选；
* GDI (mss)：BitBlt，兼容性最好，独占全屏可能黑屏；
* WGC：理论上按窗口抓最干净，但部分机器上 CreateForWindow 会失败
  （本机就是），所以放最后，失败也不影响使用。
"""

from __future__ import annotations

import threading
import time
from typing import Callable

import numpy as np

from .winutil import WindowInfo

BACKEND_ORDER = ("dxgi", "gdi", "wgc")
_FALLBACK_COOLDOWN = 90.0  # 失败后 90 秒内不再尝试该后端


class CaptureError(RuntimeError):
    pass


class _BaseCapturer:
    name = "base"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._seq = 0

    def start(self) -> None:  # pragma: no cover
        raise NotImplementedError

    def stop(self) -> None:
        pass

    def grab(self) -> np.ndarray | None:
        with self._lock:
            return self._frame

    @property
    def seq(self) -> int:
        return self._seq

    def _publish(self, frame: np.ndarray) -> None:
        if frame is None or frame.size == 0:
            return
        with self._lock:
            self._frame = frame
            self._seq += 1


class DxgiCapturer(_BaseCapturer):
    """DXGI 桌面复制：抓整块显示器，再裁到窗口客户区。"""

    name = "dxgi"

    def __init__(self, rect_provider: Callable[[], WindowInfo | None], monitor_index: int = 0):
        super().__init__()
        self._rect_provider = rect_provider
        self.monitor_index = monitor_index
        self._session = None
        self._size: tuple[int, int] | None = None

    def start(self) -> None:
        from windows_capture import DxgiDuplicationSession

        candidates = [self.monitor_index] if self.monitor_index else [1, 2, 3, 4]
        last_exc: Exception | None = None
        for idx in candidates:
            try:
                session = DxgiDuplicationSession(idx)
            except Exception as exc:
                last_exc = exc
                continue

            # 会话建起来就算成功：首帧有时要等一会儿才有，
            # 不能因为第一下 acquire 返回 None 就判定这个显示器不可用。
            self._session = session
            self.monitor_index = idx
            for _ in range(8):
                try:
                    frame = session.acquire_frame(timeout_ms=120)
                except Exception:
                    frame = None
                if frame is not None:
                    img = self._to_bgr(frame)
                    self._size = (img.shape[1], img.shape[0])
                    self._publish(img)
                    break
            return
        raise CaptureError(f"DXGI 初始化失败：{last_exc}")

    @staticmethod
    def _to_bgr(frame) -> np.ndarray:
        try:
            img = frame.to_bgr()
        except Exception:
            img = frame.to_numpy()[:, :, :3]
        if img.dtype != np.uint8:
            img = np.clip(img * 255.0, 0, 255).astype(np.uint8)
        return np.ascontiguousarray(img)

    def stop(self) -> None:
        self._session = None

    def grab(self) -> np.ndarray | None:
        if self._session is None:
            return None
        try:
            frame = self._session.acquire_frame(timeout_ms=30)
        except Exception as exc:
            raise CaptureError(f"DXGI 采集失败：{exc}") from exc
        if frame is None:
            return super().grab()

        img = self._to_bgr(frame)
        H, W = img.shape[:2]

        win = self._rect_provider()
        if win is not None:
            x, y, w, h = win.x, win.y, win.width, win.height
            x0, y0 = max(0, x), max(0, y)
            x1, y1 = min(W, x + w), min(H, y + h)
            if x1 - x0 > 16 and y1 - y0 > 16:
                img = np.ascontiguousarray(img[y0:y1, x0:x1])

        self._publish(img)
        return img


class GdiCapturer(_BaseCapturer):
    """BitBlt 抓窗口区域，兼容性最好，但独占全屏可能黑屏。"""

    name = "gdi"

    def __init__(self, rect_provider: Callable[[], WindowInfo | None]):
        super().__init__()
        self._rect_provider = rect_provider
        self._sct = None

    def start(self) -> None:
        try:
            from mss import MSS as _MSS  # mss>=10
        except Exception:  # pragma: no cover - 老版本
            from mss import mss as _MSS

        self._sct = _MSS()

    def stop(self) -> None:
        try:
            if self._sct is not None:
                self._sct.close()
        except Exception:
            pass
        self._sct = None

    def grab(self) -> np.ndarray | None:
        if self._sct is None:
            return None
        win = self._rect_provider()
        if win is None:
            return super().grab()
        x, y, w, h = win.x, win.y, win.width, win.height
        bbox = {"left": int(x), "top": int(y), "width": int(w), "height": int(h)}
        try:
            shot = self._sct.grab(bbox)
        except Exception:
            return super().grab()

        arr = np.asarray(shot)
        # 防御：某些环境返回的缓冲区带行填充 / 尺寸不符，这里强制裁到窗口大小
        if arr.ndim != 3 or arr.shape[0] < h or arr.shape[1] < w:
            return super().grab()
        img = np.ascontiguousarray(arr[:h, :w, :3])
        self._publish(img)
        return img


class WgcCapturer(_BaseCapturer):
    """Windows Graphics Capture：按窗口抓，窗口被遮挡也能出图（部分机器不可用）。"""

    name = "wgc"

    def __init__(self, hwnd: int, fps: int = 4):
        super().__init__()
        self.hwnd = int(hwnd)
        self._cap = None
        self._ctl = None
        self._min_interval = max(50, int(1000 / max(1, fps)))

    def start(self) -> None:
        from windows_capture import WindowsCapture

        cap = WindowsCapture(
            window_hwnd=self.hwnd,
            cursor_capture=False,
            draw_border=False,
            minimum_update_interval=self._min_interval,
        )

        @cap.event
        def on_frame_arrived(frame, capture_control):  # noqa: ANN001
            try:
                buf = frame.frame_buffer
                if buf is None or buf.ndim != 3:
                    return
                self._publish(np.ascontiguousarray(buf[:, :, :3]))
            except Exception:
                pass

        @cap.event
        def on_closed():  # noqa: ANN001
            pass

        self._cap = cap
        self._ctl = cap.start_free_threaded()

    def stop(self) -> None:
        try:
            if self._ctl is not None:
                self._ctl.stop()
        except Exception:
            pass
        self._ctl = None
        self._cap = None


class FrameSource:
    """带自动降级的取帧器。"""

    def __init__(
        self,
        get_window: Callable[[], WindowInfo | None],
        backend: str = "auto",
        fps: int = 4,
        monitor_index: int = 0,
    ):
        self._get_window = get_window
        self.preferred = backend
        self.fps = fps
        self.monitor_index = monitor_index
        self._cap: _BaseCapturer | None = None
        self._hwnd: int | None = None
        self._lock = threading.Lock()
        self.active_backend: str = ""
        self.last_error: str = ""
        self._failed: dict[str, float] = {}
        self._last_good: str = ""
        self._next_retry = 0.0
        # windows_capture 的 DXGI 会话是“不可跨线程”的对象：只能在创建它的
        # 线程里使用/释放。这里记住属主线程，跨线程调用时延迟回收。
        self._owner_tid: int | None = None
        self._pending_close: list[_BaseCapturer] = []

    # ---------- 生命周期
    def ensure(self) -> bool:
        """确保采集器跟当前窗口匹配；窗口变了就重建。返回是否可用。"""
        self._drain_pending()
        win = self._get_window()
        if win is None:
            self.close()
            return False

        with self._lock:
            if self._cap is not None and self._hwnd == win.hwnd:
                return True

        now = time.time()
        if now < self._next_retry:
            return False

        self.close()
        order = self._candidate_order()
        last_err = ""
        for name in order:
            try:
                cap = self._build(name, win)
                if cap is None:
                    continue
                cap.start()
                deadline = time.time() + 2.0
                ok = False
                while time.time() < deadline:
                    if cap.grab() is not None:
                        ok = True
                        break
                    time.sleep(0.05)
                if not ok:
                    cap.stop()
                    last_err = f"{name}: 2 秒内没有拿到画面"
                    self._failed[name] = now
                    continue
                with self._lock:
                    self._cap = cap
                    self._hwnd = win.hwnd
                    self.active_backend = name
                    self._last_good = name
                    self._owner_tid = threading.get_ident()
                self.last_error = ""
                return True
            except Exception as exc:
                last_err = f"{name}: {exc}"
                self._failed[name] = now
        self.last_error = last_err or "所有截屏后端都不可用"
        self._next_retry = now + 3.0
        return False

    def _candidate_order(self) -> list[str]:
        if self.preferred != "auto":
            return [self.preferred]
        now = time.time()
        usable = [b for b in BACKEND_ORDER if now - self._failed.get(b, 0.0) > _FALLBACK_COOLDOWN]
        if not usable:  # 全挂了就全部重试一次
            self._failed.clear()
            usable = list(BACKEND_ORDER)
        if self._last_good in usable:
            usable.remove(self._last_good)
            usable.insert(0, self._last_good)
        return usable

    def _build(self, name: str, win: WindowInfo) -> _BaseCapturer | None:
        if name == "dxgi":
            return DxgiCapturer(self._get_window, self.monitor_index)
        if name == "gdi":
            return GdiCapturer(self._get_window)
        if name == "wgc":
            return WgcCapturer(win.hwnd, self.fps)
        return None

    def grab(self) -> np.ndarray | None:
        self._drain_pending()
        cap = self._cap
        if cap is None:
            return None
        try:
            return cap.grab()
        except Exception as exc:
            self.last_error = str(exc)
            if cap.name:
                self._failed[cap.name] = time.time()
            self.close()
            return None

    @property
    def seq(self) -> int:
        return self._cap.seq if self._cap is not None else 0

    def _dispose(self, cap: _BaseCapturer) -> None:
        try:
            cap.stop()
        except Exception:
            pass

    def _drain_pending(self) -> None:
        if not self._pending_close:
            return
        if self._owner_tid is not None and threading.get_ident() != self._owner_tid:
            return
        pending, self._pending_close = self._pending_close, []
        for cap in pending:
            self._dispose(cap)

    def close(self) -> None:
        self._drain_pending()
        with self._lock:
            cap, self._cap = self._cap, None
            self._hwnd = None
        if cap is None:
            return
        if self._owner_tid is not None and threading.get_ident() != self._owner_tid:
            # 交给属主线程回收，避免跨线程析构 DXGI 会话
            self._pending_close.append(cap)
            return
        self._dispose(cap)

    # ---------- 诊断
    def probe(self) -> dict:
        win = self._get_window()
        if win is None:
            return {"ok": False, "error": "没找到游戏窗口"}
        info: dict = {"window": win.title, "hwnd": win.hwnd, "size": [win.width, win.height]}
        ok = self.ensure()
        info["ok"] = ok
        info["backend"] = self.active_backend
        info["error"] = self.last_error
        if ok:
            frame = self.grab()
            if frame is not None:
                info["frame_size"] = [int(frame.shape[1]), int(frame.shape[0])]
                info["mean"] = float(frame.mean())
        return info
