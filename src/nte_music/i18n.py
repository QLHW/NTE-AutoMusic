"""界面多语言：中文 / English。

做法很轻：先用中文把界面搭出来，再按「文本 → 译文」的表把控件文字换掉。
好处是不用把 2000 多行 UI 代码里的每一条字符串都改成 t() 调用，
坏处是表里没有的长段说明文字仍然保持中文（后续可逐条补）。

用法：
    from .i18n import set_language, apply_to_tree
    set_language("en")
    apply_to_tree(root)      # 递归替换所有静态文本
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

LANGUAGES = {"zh": "中文", "en": "English"}
_current = "zh"


def current() -> str:
    return _current


def set_language(code: str) -> None:
    global _current
    _current = code if code in LANGUAGES else "zh"


def is_en() -> bool:
    return _current == "en"


# 文本 → 英文。键必须与代码里的中文字面量完全一致（含空格、标点）。
EN: dict[str, str] = {
    # ---- 导航 / 顶栏 ----
    "行车检测": "Detection",
    "训练": "Training",
    "快捷键": "Hotkeys",
    "设置": "Settings",
    "运行日志": "Logs",
    "异环 · 车载音乐": "NTE · Car Music",
    "开车自动播放": "Plays while you drive",
    "初始化…": "Starting…",
    "隐藏到托盘": "Hide to tray",
    "我的音乐": "My Music",
    "工具": "Tools",

    # ---- 侧边栏 / 歌单 ----
    "全部歌曲": "All Songs",
    "我的收藏": "Favorites",
    "创建的歌单": "Playlists",
    "未命名歌单": "Untitled playlist",
    "＋ 新建歌单": "+ New playlist",
    "打开": "Open",
    "重命名…": "Rename…",
    "删除歌单": "Delete playlist",
    "新建歌单": "New playlist",
    "歌单名字：": "Playlist name:",
    "添加歌曲": "Add songs",
    "加入歌单": "Add to playlist",
    "取消": "Cancel",
    "全选": "Select all",
    "标题": "Title",
    "歌手": "Artist",
    "专辑": "Album",
    "时长": "Duration",
    "状态": "Status",
    "已在歌单": "Already added",
    "移除": "Remove",
    "恢复隐藏": "Restore hidden",
    "＋ 添加歌曲": "+ Add songs",
    "打开文件夹": "Open folder",
    "刷新": "Refresh",
    "共 0 首": "0 songs",
    "▶ 播放选中": "▶ Play selected",
    "↑ 上移": "↑ Up",
    "↓ 下移": "↓ Down",
    "⇈ 置顶": "⇈ Top",
    "重命名歌单": "Rename playlist",
    "新的名字：": "New name:",

    # ---- 设置：通用 ----
    "音乐文件夹": "Music folder",
    "浏览...": "Browse...",
    "应用": "Apply",
    "开机自动启动（自动注册，启动后隐藏到托盘）": "Start with Windows (auto-registered, hidden to tray)",
    "启动《异环》时自动启动本程序（同样隐藏到托盘）":
        "Launch this app when the game starts (hidden to tray)",
    "手动启动时也最小化到托盘": "Also minimize to tray on manual start",
    "判定逻辑：手动播放的歌，下车时不自动停止":
        "Rule: keep manually started music playing when leaving the car",
    "关闭窗口时": "When closing the window",
    "最小化到任务栏": "Minimize to taskbar",
    "隐藏到托盘": "Hide to tray",
    "关闭软件": "Quit the app",
    "托盘自检": "Tray self-check",
    "重新上车时": "When getting back in",
    "播放下一首": "Play next track",
    "重播上次这首（从头）": "Replay the last track (from start)",
    "继续播放上次进度": "Resume the last position",
    "淡入淡出": "Fade",
    "淡入（秒）": "Fade in (s)",
    "淡出（秒）": "Fade out (s)",
    "保存音效设置": "Save audio settings",

    # ---- 设置：异环启动绑定 ----
    "异环启动绑定": "Game launch binding",
    "① 自动扫盘": "① Auto scan",
    "② 启动时自动绑定": "② Bind on launch",
    "③ 手动选择启动项": "③ Pick manually",
    "扫描该盘": "Scan this drive",
    "识别正在运行的异环": "Detect running game",
    "解除绑定": "Unbind",
    "启动项路径": "Launch path",
    "浏览…": "Browse…",
    "绑定这个": "Bind this",

    # ---- 快捷键页 ----
    "动作": "Action",
    "快捷键": "Shortcut",
    "更改": "Change",
    "清除": "Clear",
    "恢复全部默认": "Restore defaults",
    "请按键…": "Press keys…",

    # ---- 检测页 ----
    "判定参数": "Detection parameters",
    "仪表盘匹配阈值": "Dashboard threshold",
    "停车缓冲（秒）": "Park buffer (s)",
    "上车确认帧数": "Enter confirm frames",
    "截屏频率（帧/秒）": "Capture FPS",
    "截屏后端": "Capture backend",
    "保存并应用": "Save and apply",
    "判定权重": "Checkpoint weights",
    "仪表盘": "Dashboard",
    "安全提示": "Safety text",
    "音乐条": "Music bar",
    "操作提示": "HUD prompts",
    "所需分": "Required score",
    "匹配阈值": "Threshold",
    "保存判定设置": "Save detection settings",
    "🎯 一键自动标定（推荐）": "🎯 One-click auto calibration (recommended)",
    "框选标定…": "Box calibration…",
    "重新载入模板": "Reload templates",
    "截一张看看": "Grab a frame",

    # ---- 训练页 ----
    "① 采集": "① Capture",
    "秒": "s",
    "● 录「在车上」": "● Record \"in car\"",
    "● 录「不在车上」": "● Record \"out of car\"",
    "刷新统计": "Refresh stats",
    "查看样本": "View samples",
    "打开样本文件夹": "Open sample folder",
    "清空样本": "Clear samples",
    "② 评估": "② Evaluate",
    "评估全部样本": "Evaluate all samples",
    "全部分辨率": "All resolutions",
    "应用推荐阈值": "Apply recommended",
    "③ 合成模板": "③ Synthesize template",
    "替换主模板": "Replace main template",
    "追加为变体": "Append as variant",

    # ---- 播放条 / 队列 ----
    "列表循环": "Loop list",
    "单曲循环": "Loop one",
    "顺序播放": "Sequential",
    "随机播放": "Shuffle",
    "未在播放": "Nothing playing",
    "把歌丢进 Music 文件夹即可": "Drop music into the Music folder",
    "播放列表": "Queue",
    "回到当前": "Jump to current",
    "播放 / 暂停": "Play / Pause",
    "上一首": "Previous",
    "下一首": "Next",

    # ---- 正在播放页 ----
    "正在播放": "Now playing",
    "歌词来源：": "Lyrics: ",
    "还没有歌词": "No lyrics",

    # ---- 托盘菜单 ----
    "打开控制面板": "Open panel",
    "重新识别模板": "Reload templates",
    "退出": "Quit",
    # ---- 快捷键补充 ----
    "音量加": "Volume up",
    "音量减": "Volume down",
    "收藏当前歌曲": "Favorite track",
    "打开 / 关闭播放列表": "Toggle queue",
    "打开 / 关闭正在播放页": "Toggle now-playing",
    "全局快捷键（窗口没有焦点时也生效）": "Global shortcuts (work without focus)",
    "恢复全局默认": "Restore global defaults",
    "热键被占用": "Hotkey occupied",
    "未设置": "Not set",
}


def tr(text: str) -> str:
    """取译名；表里没有就返回原文。"""
    if _current != "en":
        return text
    return EN.get(text, text)


def apply_to_tree(widget) -> None:
    """递归把界面上的静态中文换成英文（或换回中文）。"""
    try:
        children = widget.winfo_children()
    except Exception:
        return
    for child in children:
        for opt in ("text",):
            try:
                cur = child.cget(opt)
            except Exception:
                continue
            if not isinstance(cur, str) or not cur:
                continue
            if _current == "en":
                new = EN.get(cur, cur)
            else:
                new = _ZH_BACK.get(cur, cur)
            if new != cur:
                try:
                    child.configure(text=new)
                except Exception:
                    pass
        apply_to_tree(child)


def _build_reverse() -> dict[str, str]:
    seen: dict[str, str] = {}
    for zh, en in EN.items():
        seen.setdefault(en, zh)
    return seen


_ZH_BACK = _build_reverse()


def translate_menus(menu) -> None:
    """托盘/右键原生菜单（Windows 下由 tkinter 之外的代码创建，暂不处理）。"""
    return
