"""配置读写：data/config.json，带默认值合并与原子写入。"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .checkpoints import default_checkpoints_config, roi_from_preset
from .paths import config_path, default_music_dir

PLAY_MODES = ("sequential", "loop_all", "loop_one", "shuffle")
PLAY_MODE_LABELS = {
    "sequential": "顺序播放",
    "loop_all": "列表循环",
    "loop_one": "单曲循环",
    "shuffle": "随机播放",
}

CAPTURE_BACKENDS = ("auto", "wgc", "dxgi", "gdi")
CAPTURE_BACKEND_LABELS = {
    "auto": "自动选择",
    "wgc": "Windows 图形捕获 (WGC)",
    "dxgi": "DXGI 桌面复制",
    "gdi": "GDI 截图（兼容最好）",
}

DEFAULTS: dict[str, Any] = {
    # --- 音乐 ---
    "language": "zh",            # 界面语言：zh / en
    "music_dir": "",              # 空 = <程序目录>/Music
    "playlist": [],               # 歌单顺序（相对 music_dir 的路径；空 = 按文件名扫描）
    "hidden": [],                 # 被用户从歌单里移除的曲目（相对路径）
    "play_mode": "loop_all",
    "volume": 0.75,
    "fade_in_sec": 0.8,
    "fade_out_sec": 1.5,
    # --- 截屏 ---
    "capture_backend": "auto",
    "capture_fps": 4,
    "work_width": 1280,           # 匹配前把画面缩到这个宽度，省 CPU
    # --- 检测 ---
    "schema": 14,                 # 配置版本，用于迁移旧配置
    "favorites": [],              # 收藏的曲目（绝对路径），右键菜单里切换
    "playlists": [],              # 自定义歌单：[{id, name, tracks: [...], created}]
    "active_playlist": "all",     # 当前歌单：all / favorites / pl_xxxx
    "autostart": True,            # 开机自启（隐藏到托盘），写入时自动注册
    "watch_game": True,           # 异环启动时自动拉起主程序（由轻量监听器完成）
    "on_reenter": "next",         # 重新上车时：next=下一首 / restart=重播这首 / resume=继续播放
    "hide_to_tray": True,         # 关闭窗口时：True=隐藏到托盘 / False=最小化到任务栏
    "on_close": "tray",           # 关闭窗口时：taskbar=最小化 / tray=隐藏到托盘 / quit=退出程序
    "keep_manual_on_exit": True,  # 手动播放的歌：下车（仪表盘消失）不自动停止
    "hotkeys": {},                # 窗口内快捷键，空表示用默认值（见 shortcuts.py）
    "checkpoints": default_checkpoints_config(),  # 多检查点（仪表盘/提示文字/音乐条/操作提示）
    "required_weight": 2.0,       # 累计命中多少权重才算“在开车”
    "hints_override": True,       # 右侧操作提示一出现就直接判定在车上（一票通过）
    "template": "dashboard.png",  # 兼容旧配置
    "template_width": 1280,       # 内置模板是从 1280 宽的画面裁的，跨分辨率要靠它换算尺度
    "calibrated": False,          # 是否已经在本机做过一次标定（内置模板不算）
    "mask": "",
    "roi": None,                  # 兼容旧配置
    "threshold": 0.62,            # 兼容旧配置（= 仪表盘检查点的阈值）
    "enter_hits": 2,              # 连续命中几帧算“上车”
    "exit_buffer_sec": 3.0,       # 仪表盘消失多久后才算“下车”
    "scale_min": 0.85,
    "scale_max": 1.15,
    "scale_steps": 7,
    # --- 游戏联动 ---
    "watch_process": "HTGame.exe",
    "game_bind_mode": "scan",     # 绑定方式：scan=扫盘 / auto=启动时自动绑定 / manual=手动选
    "game_exe": "",               # 绑定的异环启动项（完整路径），空=按进程名
    "game_scan_drive": "D:",      # 扫盘绑定时优先扫描的盘符
    "require_foreground": True,   # 只在游戏处于前台时判定
    "autostart": False,
    # --- 界面 ---
    "start_minimized": False,
}


class Config:
    """极简配置对象：dict 语义 + JSON 持久化。"""

    def __init__(self, data: dict[str, Any] | None = None, path: Path | None = None):
        self._path = path or config_path()
        self._data = self._merge(DEFAULTS, data or {})
        self._migrate()
        if not self._data.get("music_dir"):
            self._data["music_dir"] = str(default_music_dir())

    def _migrate(self) -> None:
        """兼容旧版单模板配置，并补全检查点字段。"""
        cps = self._data.get("checkpoints")
        if not isinstance(cps, list) or not cps:
            cps = default_checkpoints_config()
            old_tpl = self._data.get("template")
            old_roi = self._data.get("roi")
            old_thr = self._data.get("threshold")
            for cp in cps:
                if cp["key"] != "dashboard":
                    continue
                if old_tpl:
                    cp["template"] = old_tpl
                if old_roi:
                    cp["roi"] = old_roi
                if isinstance(old_thr, (int, float)) and abs(float(old_thr) - 0.72) > 1e-6:
                    cp["threshold"] = float(old_thr)
            self._data["checkpoints"] = cps
        else:
            for cp in cps:
                if not isinstance(cp, dict):
                    continue
                cp.setdefault("roi", roi_from_preset(str(cp.get("key", ""))))
                cp.setdefault("weight", 1.0)
                cp.setdefault("enabled", True)
                cp.setdefault("threshold", 0.6)
                cp.setdefault("name", cp.get("key", ""))

        # schema 1 → 2：第一视角没有仪表盘/安全提示，操作提示要能单独扛分
        try:
            schema = int(self._data.get("schema", 1) or 1)
        except Exception:
            schema = 1
        # schema 2 → 3：托盘在部分环境下图标不可见，默认改成启动就显示窗口
        try:
            schema = int(self._data.get("schema", 1) or 1)
        except Exception:
            schema = 1
        if schema < 2:
            for cp in self._data.get("checkpoints") or []:
                if cp.get("key") == "hints":
                    cp["weight"] = 2.0
                    cp["threshold"] = 0.55
            self._data["schema"] = 2
        if schema < 3:
            self._data["start_minimized"] = False
            self._data["schema"] = 3
        if schema < 4:
            # 提高两个最可靠信号的权重：仪表盘 2 分、操作提示 3 分
            for cp in self._data.get("checkpoints") or []:
                if cp.get("key") == "dashboard":
                    cp["weight"] = 2.0
                elif cp.get("key") == "hints":
                    cp["weight"] = 3.0
            self._data["schema"] = 4
        if schema < 5:
            # 操作提示改用边缘匹配：灰度下画面别处能到 0.6+，容易误识别
            for cp in self._data.get("checkpoints") or []:
                if cp.get("key") == "hints":
                    cp["mode"] = "edge"
                    cp["threshold"] = 0.60
            self._data["schema"] = 5
        if schema < 6:
            # 边缘匹配对 UI 缩放太敏感，改回灰度并把阈值提到 0.75
            for cp in self._data.get("checkpoints") or []:
                if cp.get("key") == "hints":
                    cp["mode"] = "gray"
                    cp["threshold"] = 0.75
            self._data["schema"] = 6
        if schema < 7:
            # 模板换成用户机器上截的前 5 行，并改用高通预处理去掉半透明背景
            for cp in self._data.get("checkpoints") or []:
                if cp.get("key") == "hints":
                    cp["template"] = "hints.png"
                    cp["mode"] = "highpass"
                    cp["threshold"] = 0.60
                    cp["roi"] = [0.83, 0.40, 0.17, 0.58]
            self._data["schema"] = 7
        if schema < 8:
            # 模板按用户实机画面重新裁（前 5 行），ROI 收紧到面板所在位置
            for cp in self._data.get("checkpoints") or []:
                if cp.get("key") == "hints":
                    cp["template"] = "hints.png"
                    cp["mode"] = "highpass"
                    cp["threshold"] = 0.70
                    cp["roi"] = [0.84, 0.40, 0.16, 0.42]
            self._data["schema"] = 8
        if schema < 9:
            # 实机样本（203 正 / 61 负）跑出来：0.35 命中 98%、误报 0%；0.70 只有 86%
            for cp in self._data.get("checkpoints") or []:
                if cp.get("key") == "hints":
                    cp["threshold"] = 0.35
            self._data["schema"] = 9
        if schema < 10:
            # 安全提示文字提到 2 分：负样本最高 0.34、阈值 0.58，单独判定也安全
            for cp in self._data.get("checkpoints") or []:
                if cp.get("key") == "safety":
                    cp["weight"] = 2.0
            self._data["schema"] = 10
        if schema < 11:
            # template_width=0 时跨分辨率会算错尺度（1920 画面只剩 5% 命中）
            if not int(self._data.get("template_width", 0) or 0):
                self._data["template_width"] = 1280
            self._data["schema"] = 11
        if schema < 12:
            # 仪表盘 2 分 → 1 分（1920 菜单页误判 14.9% → 0%）
            # 操作提示 0.35 → 0.30，并挂一套 1920 专用变体模板
            for cp in self._data.get("checkpoints") or []:
                if cp.get("key") == "dashboard":
                    cp["weight"] = 1.0
                elif cp.get("key") == "safety":
                    cp["threshold"] = 0.55
                    cp["weight"] = 2.0
                elif cp.get("key") == "hints":
                    cp["threshold"] = 0.30
                    variants = cp.setdefault("variants", [])
                    if not any(str(v.get("template")) == "hints_1920.png" for v in variants):
                        variants.append({
                            "template": "hints_1920.png",
                            "width": 1920,
                            "threshold": 0.30,
                            "mode": "highpass",
                            "roi": [0.84, 0.40, 0.16, 0.42],
                            "note": "1920px 合成",
                        })
            self._data["schema"] = 12
        if schema < 13:
            # 自启动改成「自动注册」：默认开机自启 + 游戏启动时拉起，都隐藏到托盘
            self._data.setdefault("autostart", True)
            self._data.setdefault("watch_game", True)
            self._data["schema"] = 13
        if schema < 14:
            # 「关闭窗口时」从布尔升级成三选一（多了「退出程序」）
            if not self._data.get("on_close"):
                self._data["on_close"] = "tray" if self._data.get("hide_to_tray", True) else "taskbar"
            self._data["schema"] = 14

        # 旧键保持与仪表盘检查点一致，界面滑块读的是这个值
        for cp in self._data.get("checkpoints") or []:
            if cp.get("key") == "dashboard":
                self._data["threshold"] = cp.get("threshold", 0.62)
                break
        # 清理已废弃的键
        self._data.pop("auto_start_on_launch", None)

    # ---------- 基础 ----------
    @staticmethod
    def _merge(base: dict, override: dict) -> dict:
        out = copy.deepcopy(base)
        for k, v in (override or {}).items():
            if k in out and isinstance(out[k], dict) and isinstance(v, dict):
                out[k] = Config._merge(out[k], v)
            else:
                out[k] = v
        return out

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self._data[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def as_dict(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)

    def update(self, mapping: dict[str, Any]) -> None:
        self._data.update(mapping)

    # ---------- 持久化 ----------
    def load(self) -> "Config":
        try:
            if self._path.exists():
                # utf-8-sig：兼容被记事本/PowerShell 存成带 BOM 的文件
                raw = json.loads(self._path.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict):
                    self._data = self._merge(DEFAULTS, raw)
        except Exception:
            # 配置损坏时保留默认值，不影响启动
            pass
        self._migrate()
        if not self._data.get("music_dir"):
            self._data["music_dir"] = str(default_music_dir())
        return self

    def save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._data, ensure_ascii=False, indent=2)
        # 原子写入，避免游戏中掉电/崩溃把配置写坏
        fd, tmp = tempfile.mkstemp(dir=str(self._path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp, self._path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
