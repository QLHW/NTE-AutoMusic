"""自启动：写 HKCU\\...\\Run，无需管理员权限。

两个独立入口：
  * NTE-AutoMusic        —— 开机后直接启动主程序（隐藏到托盘）
  * NTE-AutoMusic-Watch  —— 开机后只启动一个轻量监听器，等《异环》启动再拉起主程序

每次程序启动都会 sync() 一次：开关状态和注册表不一致时自动修正，
换过安装目录也能自愈，不需要用户手动去「绑定」什么。
"""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

log = logging.getLogger(__name__)

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_MAIN = "NTE-AutoMusic"
VALUE_WATCH = "NTE-AutoMusic-Watch"
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008


def _startup_dir() -> Path | None:
    """兜底方案：开始菜单的「启动」文件夹（注册表被拦时用）。"""
    import os

    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def _cmd_path(kind: str) -> Path | None:
    folder = _startup_dir()
    if folder is None:
        return None
    name = "NTE-AutoMusic-watch.cmd" if kind == "watch" else "NTE-AutoMusic.cmd"
    return folder / name


def _write_cmd(kind: str, command: str) -> bool:
    path = _cmd_path(kind)
    if path is None:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "@echo off\r\n"
            "rem 由 NTE-AutoMusic 自动生成，删除即可取消自启动\r\n"
            f"start \"\" /b {command}\r\n",
            encoding="gbk",
            errors="replace",
        )
        return True
    except Exception:
        return False


def _remove_cmd(kind: str) -> None:
    path = _cmd_path(kind)
    try:
        if path is not None:
            path.unlink(missing_ok=True)
    except Exception:
        pass


def _launch_parts(extra: str = "") -> list[str]:
    """返回启动本程序的命令行各段（不含额外的开关参数）。"""
    if getattr(sys, "frozen", False):
        parts = [str(sys.executable)]
    else:
        root = Path(__file__).resolve().parents[2]
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        exe = pythonw if pythonw.exists() else Path(sys.executable)
        parts = [str(exe), str(root / "run.py")]
    if extra:
        parts.append(extra)
    return parts


def _quote(parts: list[str]) -> str:
    return " ".join(f'"{p}"' if " " in p else p for p in parts)


def command_for(kind: str) -> str:
    """kind: "main" 开机直接启动主程序；"watch" 只启动监听器。"""
    return _quote(_launch_parts("--watch" if kind == "watch" else "--tray"))


# ---------------------------------------------------------------- 注册表读写
def _read(name: str) -> str | None:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, name)
            return str(value) if value else None
    except OSError:
        return None
    except Exception:
        return None


def _write(name: str, command: str) -> bool:
    try:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, command)
        return True
    except Exception as exc:
        log.warning("写启动项失败：%s（%s）", name, exc)
        return False


def _remove(name: str) -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
        return True
    except FileNotFoundError:
        return True
    except Exception:
        return False


def is_enabled(kind: str = "main") -> bool:
    name = VALUE_WATCH if kind == "watch" else VALUE_MAIN
    if _read(name):
        return True
    if kind == "watch" and task_installed():
        return True
    path = _cmd_path(kind)
    return bool(path is not None and path.exists())


def set_enabled(kind: str, flag: bool) -> bool:
    name = VALUE_WATCH if kind == "watch" else VALUE_MAIN
    if not flag:
        _remove(name)
        _remove_cmd(kind)
        return True
    if _write(name, command_for(kind)):
        _remove_cmd(kind)
        return True
    # 注册表被拦（组策略 / 沙箱）时退回启动文件夹
    ok = _write_cmd(kind, command_for(kind))
    if ok:
        log.info("注册表不可写，已改用启动文件夹方式：%s", kind)
    return ok


def sync(main: bool, watch: bool) -> dict[str, str]:
    """把自启动方式对齐到当前开关；路径变化会自动修正。"""
    status: dict[str, str] = {}
    for kind, want in (("main", main), ("watch", watch)):
        name = VALUE_WATCH if kind == "watch" else VALUE_MAIN
        current = _read(name)
        cmd_file = _cmd_path(kind)
        has_cmd = bool(cmd_file is not None and cmd_file.exists())
        desired = command_for(kind)

        if not want:
            if current is not None:
                _remove(name)
            if has_cmd:
                _remove_cmd(kind)
            status[kind] = "已关闭"
            continue

        if current == desired or (current is None and has_cmd and _cmd_matches(cmd_file, desired)):
            status[kind] = "已启用"
            continue

        if _write(name, desired):
            if has_cmd:
                _remove_cmd(kind)
            log.info("已更新启动项 %s", name)
            status[kind] = "已启用"
        elif _write_cmd(kind, desired):
            log.info("注册表不可写，改用启动文件夹：%s", kind)
            status[kind] = "已启用（启动文件夹）"
        else:
            status[kind] = "写入失败"
    return status


def _cmd_matches(path: Path, desired: str) -> bool:
    try:
        text = path.read_text(encoding="gbk", errors="replace")
        return desired in text
    except Exception:
        return False


# ---------------------------------------------------------------- 进程相关
def main_running(exe_name: str = "") -> bool:
    """主程序是否已经在跑。

    不能用单实例互斥量来「探测」——探测本身会短暂持有互斥量，正好被刚拉起的
    主程序看到，它会以为自己重复启动而立刻退出。所以改成看进程命令行：
    同名进程里排除掉监听器（带 --watch 的那个）。
    """
    try:
        import psutil

        parts = _launch_parts()
        target = (exe_name or Path(parts[0]).name).lower()
        script = Path(parts[1]).name.lower() if len(parts) > 1 else ""
        for proc in psutil.process_iter(["name", "cmdline"]):
            name = (proc.info.get("name") or "").lower()
            if name != target:
                continue
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if script and script not in cmd:
                continue
            if "--watch" in cmd:
                continue
            return True
    except Exception:
        pass
    return False


def spawn_main(extra: str = "--tray") -> bool:
    """由监听器拉起主程序（无控制台窗口、脱离父进程）。"""
    parts = _launch_parts(extra)
    try:
        subprocess.Popen(
            parts,
            creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS,
            close_fds=True,
            cwd=str(Path(parts[0]).parent),
        )
        return True
    except Exception:
        log.warning("拉起主程序失败", exc_info=True)
        return False

def task_installed(name: str = "NTE-AutoMusic") -> bool:
    """计划任务是否已注册（我们用 HIGHEST 任务代替注册表启动项）。"""
    try:
        flags = CREATE_NO_WINDOW
    except NameError:
        flags = 0
    try:
        result = subprocess.run(["schtasks", "/Query", "/TN", name],
                                capture_output=True, creationflags=flags)
        return result.returncode == 0
    except Exception:
        return False


def watch_running() -> bool:
    """监听器（带 --watch 的进程）是否在跑。"""
    try:
        import psutil

        parts = _launch_parts()
        target = Path(parts[0]).name.lower()
        script = Path(parts[1]).name.lower() if len(parts) > 1 else ""
        for proc in psutil.process_iter(["name", "cmdline"]):
            name = (proc.info.get("name") or "").lower()
            if name != target:
                continue
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if script and script not in cmd:
                continue
            if "--watch" in cmd:
                return True
    except Exception:
        pass
    return False


def spawn_watch() -> bool:
    """拉起监听器（无控制台、脱离父进程）。"""
    parts = _launch_parts("--watch")
    try:
        subprocess.Popen(
            parts,
            creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS,
            close_fds=True,
            cwd=str(Path(parts[0]).parent),
        )
        return True
    except Exception:
        log.warning("拉起监听器失败", exc_info=True)
        return False
