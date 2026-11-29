"""全局热键：托盘图标找不到时的兜底入口。

Ctrl+Alt+M 任何时候都能把主窗口叫出来——即使托盘图标被系统折叠/隐藏，
甚至 pystray 完全失效，也还有一条确定的恢复路径。
"""

from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes

log = logging.getLogger(__name__)

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
VK_M = 0x4D


class GlobalHotkey:
    def __init__(self, callback) -> None:
        self._callback = callback
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ok = False

    @property
    def registered(self) -> bool:
        return self._ok

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="hotkey", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self._thread_id = kernel32.GetCurrentThreadId()
            ok = user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_M)
            if not ok:
                log.warning("注册全局热键 Ctrl+Alt+M 失败（可能被其他程序占用）")
                return
            self._ok = True
            log.info("全局热键已注册：Ctrl+Alt+M 显示主窗口")
            msg = wintypes.MSG()
            try:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == WM_HOTKEY:
                        try:
                            self._callback()
                        except Exception:
                            log.debug("热键回调失败", exc_info=True)
            finally:
                user32.UnregisterHotKey(None, 1)
                self._ok = False
        except Exception:
            log.warning("热键线程异常退出", exc_info=True)

    def stop(self) -> None:
        try:
            if self._thread_id:
                ctypes.WinDLL("user32", use_last_error=True).PostThreadMessageW(
                    self._thread_id, WM_QUIT, 0, 0)
        except Exception:
            pass
