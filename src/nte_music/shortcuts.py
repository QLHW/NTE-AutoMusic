"""窗口内快捷键：动作定义、按键归一化、显示格式化。

只做「主窗口有焦点时」生效的快捷键（全局快捷键容易和别的软件冲突，
目前只保留 Ctrl+Alt+M 那一个用来叫回窗口）。
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# action -> (显示名, 默认键位)
ACTIONS: list[tuple[str, str, str]] = [
    ("play_pause", "播放 / 暂停", "space"),
    ("prev", "上一首", "ctrl+left"),
    ("next", "下一首", "ctrl+right"),
    ("vol_up", "音量加", "ctrl+up"),
    ("vol_down", "音量减", "ctrl+down"),
    ("favorite", "收藏当前歌曲", "ctrl+l"),
    ("queue", "打开 / 关闭播放列表", "ctrl+q"),
    ("now_playing", "打开 / 关闭正在播放页", "ctrl+p"),
]

DEFAULTS: dict[str, str] = {a: d for a, _label, d in ACTIONS}
LABELS: dict[str, str] = {a: label for a, label, _d in ACTIONS}

_SPECIAL = {
    "space": "空格",
    "left": "←",
    "right": "→",
    "up": "↑",
    "down": "↓",
    "return": "回车",
    "escape": "Esc",
    "tab": "Tab",
    "backspace": "退格",
    "delete": "Del",
    "home": "Home",
    "end": "End",
    "prior": "PgUp",
    "next": "PgDn",
    "comma": ",",
    "period": ".",
    "slash": "/",
    "semicolon": ";",
    "apostrophe": "'",
    "bracketleft": "[",
    "bracketright": "]",
    "minus": "-",
    "equal": "=",
    "backslash": "\\",
    "grave": "`",
}

_MOD_ORDER = ("ctrl", "alt", "shift")


def normalize_event(event) -> str:
    """把 Tk 的按键事件变成 "ctrl+alt+space" 这种规范字符串。

    Windows 下 Tk 的 state 位和 X11 不一样：
      · Alt 只在 0x20000（AltGr/左侧 Alt 都是这个）；
      · 0x0008 是 Mod1，在 Windows 上会被 NumLock/滚动锁定之类的东西带上，
        之前把 0x0008 也当成 Alt，结果「只按空格」被识别成「alt+space」。
    """
    import sys

    state = int(getattr(event, "state", 0) or 0)
    mods = []
    if state & 0x0004:
        mods.append("ctrl")
    alt_bit = 0x20000 if sys.platform.startswith("win") else 0x0008
    if state & alt_bit:
        mods.append("alt")
    if state & 0x0001:
        mods.append("shift")

    keysym = (getattr(event, "keysym", "") or "").lower()
    if keysym in ("control_l", "control_r", "shift_l", "shift_r", "alt_l", "alt_r",
                  "super_l", "super_r", "caps_lock", "num_lock"):
        return ""          # 只有修饰键，不作为动作
    if not keysym:
        return ""
    if keysym == "space":
        key = "space"
    elif len(keysym) == 1:
        key = keysym
    else:
        key = keysym
    return "+".join(mods + [key])


def format_combo(combo: str) -> str:
    if not combo:
        return "未设置"
    parts = combo.split("+")
    out = []
    for part in parts[:-1]:
        out.append({"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift"}.get(part, part.title()))
    last = parts[-1]
    out.append(_SPECIAL.get(last, last.upper() if len(last) == 1 else last))
    return " + ".join(out)


def sanitize(mapping: dict | None) -> dict[str, str]:
    """配置里的键位表可能缺项或有多余项，统一修一遍。"""
    result = dict(DEFAULTS)
    if isinstance(mapping, dict):
        for action, combo in mapping.items():
            if action in DEFAULTS and isinstance(combo, str):
                result[action] = combo.strip().lower()
    return result


def find_conflict(mapping: dict[str, str], combo: str, skip_action: str = "") -> str | None:
    if not combo:
        return None
    for action, value in mapping.items():
        if action != skip_action and value and value == combo:
            return action
    return None

# 全局快捷键默认值（系统级，窗口没焦点也生效；容易和别的软件冲突，所以默认留空更保守）
GLOBAL_DEFAULTS: dict[str, str] = {
    "play_pause": "ctrl+alt+p",
    "prev": "ctrl+alt+left",
    "next": "ctrl+alt+right",
    "vol_up": "ctrl+alt+up",
    "vol_down": "ctrl+alt+down",
    "favorite": "ctrl+alt+l",
}


def sanitize_global(mapping: dict | None) -> dict[str, str]:
    """全局键位表：只保留合法的 action，缺的用默认值。"""
    result = dict(GLOBAL_DEFAULTS)
    if isinstance(mapping, dict):
        for action, combo in mapping.items():
            if action in GLOBAL_DEFAULTS and isinstance(combo, str):
                result[action] = combo.strip().lower()
    return result
