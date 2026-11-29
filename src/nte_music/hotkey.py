"""全局快捷键：用 RegisterHotKey 注册系统级热键（窗口没焦点也生效）。

每个动作一个 id；注册失败的（被别的软件占用）会被记下来，界面上标红。
"""

from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes

log = logging.getLogger(__name__)

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_KEYS = {
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "home": 0x24, "end": 0x23, "prior": 0x21, "next": 0x22,
    "insert": 0x2D, "delete": 0x2E, "space": 0x20, "return": 0x0D,
    "tab": 0x09, "escape": 0x1B, "backspace": 0x08,
    "comma": 0xBC, "period": 0xBE, "slash": 0xBF, "semicolon": 0xBA,
    "apostrophe": 0xDE, "bracketleft": 0xDB, "bracketright": 0xDD,
    "minus": 0xBD, "equal": 0xBB, "backslash": 0xDC, "grave": 0xC0,
}


def _vk_for(key: str) -> int | None:
    key = key.lower()
    if key in _KEYS:
        return _KEYS[key]
    if len(key) == 1 and ("a" <= key <= "z" or "0" <= key <= "9"):
        return ord(key.upper())
    if key.startswith("f") and key[1:].isdigit():
        n = int(key[1:])
        if 1 <= n <= 24:
            return 0x70 + n - 1
    return None


def combo_to_mods_vk(combo: str) -> tuple[int, int] | None:
    """'ctrl+alt+p' -> (MOD_*, VK)；无法解析返回 None。"""
    if not combo:
        return None
    parts = [p for p in combo.lower().split("+") if p]
    if not parts:
        return None
    mods = 0
    key = parts[-1]
    for p in parts[:-1]:
        if p == "ctrl":
            mods |= MOD_CONTROL
        elif p == "alt":
            mods |= MOD_ALT
        elif p == "shift":
            mods |= MOD_SHIFT
        elif p in ("win", "super"):
            mods |= MOD_WIN
    vk = _vk_for(key)
    if vk is None:
        return None
    return mods, vk


class GlobalHotkeys:
    """管理一组系统级热键；用独立线程收 WM_HOTKEY。"""

    def __init__(self, dispatch, on_change=None) -> None:
        self._dispatch = dispatch          # callback(action: str)
        self._on_change = on_change        # 注册结果变化时回调（用于界面刷新标红）
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._reg_done = threading.Event()
        self._lock = threading.Lock()
        # action -> (combo, ok)
        self._registered: dict[str, tuple[str, bool]] = {}
        self._pending: dict[str, str] = {}
        self._stopping = False

    # ---------------------------------------------------------------- 生命周期
    def start(self, mapping: dict[str, str]) -> None:
        with self._lock:
            self._pending = dict(mapping)
        self._thread = threading.Thread(target=self._run, name="gkeys", daemon=True)
        self._thread.start()
        self._ready.wait(1.5)
        self._reg_done.wait(1.5)   # 等注册结果，界面才能标出「被占用」

    def stop(self) -> None:
        try:
            if self._thread_id:
                ctypes.WinDLL("user32", use_last_error=True).PostThreadMessageW(
                    self._thread_id, WM_QUIT, 0, 0)
        except Exception:
            pass

    def status(self) -> dict[str, bool]:
        with self._lock:
            return {a: ok for a, (_c, ok) in self._registered.items()}

    def combos(self) -> dict[str, str]:
        with self._lock:
            return {a: c for a, (c, _ok) in self._registered.items()}

    # ---------------------------------------------------------------- 内部
    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._thread_id = kernel32.GetCurrentThreadId()
        self._ready.set()

        with self._lock:
            pending = dict(self._pending)
        self._reregister(user32, pending)

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                action = self._action_of(int(msg.wParam))
                if action:
                    try:
                        self._dispatch(action)
                    except Exception:
                        log.debug("全局热键回调失败", exc_info=True)
            elif msg.message == 0x0400 + 1:      # 自定义：重新注册
                with self._lock:
                    pending = dict(self._pending)
                self._reregister(user32, pending)
        # 退出前注销
        for idx in range(1, 33):
            try:
                user32.UnregisterHotKey(None, idx)
            except Exception:
                pass

    def _reregister(self, user32, mapping: dict[str, str]) -> None:
        for idx in range(1, 33):
            try:
                user32.UnregisterHotKey(None, idx)
            except Exception:
                pass
        result: dict[str, tuple[str, bool]] = {}
        idx = 1
        for action, combo in mapping.items():
            parsed = combo_to_mods_vk(combo)
            if parsed is None:
                continue
            mods, vk = parsed
            ok = bool(user32.RegisterHotKey(None, idx, mods | MOD_NOREPEAT, vk))
            result[action] = (combo, ok)
            if ok:
                self._id_map = getattr(self, "_id_map", {})
                self._id_map[idx] = action
            else:
                log.warning("全局热键注册失败（被占用）：%s = %s", action, combo)
            idx += 1
        with self._lock:
            self._registered = result
        self._reg_done.set()
        if self._on_change:
            try:
                self._on_change()
            except Exception:
                pass

    def _action_of(self, idx: int) -> str | None:
        return getattr(self, "_id_map", {}).get(idx)

    def reregister(self, mapping: dict[str, str]) -> None:
        with self._lock:
            self._pending = dict(mapping)
        try:
            if self._thread_id:
                ctypes.WinDLL("user32", use_last_error=True).PostThreadMessageW(
                    self._thread_id, 0x0400 + 1, 0, 0)
        except Exception:
            pass
