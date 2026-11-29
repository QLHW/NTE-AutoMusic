"""程序路径解析（便携模式：所有数据都放在 exe 旁边）。"""

from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    """是否以 PyInstaller 打包后的 exe 运行。"""
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """程序根目录：打包后 = exe 所在目录；源码运行 = 项目根目录。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def _ensure(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


def data_dir() -> Path:
    return _ensure(app_root() / "data")


def logs_dir() -> Path:
    return _ensure(data_dir() / "logs")


def config_path() -> Path:
    return data_dir() / "config.json"


def state_path() -> Path:
    return data_dir() / "state.json"


def show_request_path() -> Path:
    """用户再次双击 exe 时写的“请把窗口显示出来”标记。"""
    return data_dir() / "show.request"


def captures_dir() -> Path:
    """标定截图、诊断帧的存放目录。"""
    return _ensure(data_dir() / "captures")


def default_music_dir() -> Path:
    return _ensure(app_root() / "Music")


def templates_dir() -> Path:
    """用户模板目录（可编辑、可替换）。"""
    return _ensure(data_dir() / "templates")


def bundled_dir() -> Path:
    """随程序分发的只读资源目录。"""
    if is_frozen():
        base = getattr(sys, "_MEIPASS", None)
        if base:
            return Path(base)
    return app_root()


def bundled_templates_dir() -> Path:
    return bundled_dir() / "assets" / "templates"


def resolve_template(name: str) -> Path:
    """模板优先取用户目录，其次取内置目录；都没有时返回用户路径（标定会写到这里）。"""
    if not name:
        return Path()
    p = Path(name)
    if p.is_absolute():
        return p
    user = templates_dir() / p
    if user.exists():
        return user
    bundled = bundled_templates_dir() / p
    if bundled.exists():
        return bundled
    return user
