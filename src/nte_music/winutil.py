"""Windows 相关工具：查找游戏窗口、前台判断、进程状态、DPI 感知。"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import sys
import subprocess
from dataclasses import dataclass
from typing import Iterable

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetClientRect.restype = wintypes.BOOL
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.ClientToScreen.restype = wintypes.BOOL
user32.GetForegroundWindow.restype = wintypes.HWND
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
user32.GetAncestor.restype = wintypes.HWND

GA_ROOT = 2


def enable_dpi_awareness() -> None:
    """必须在创建任何窗口/读坐标之前调用，否则截图坐标会被 DPI 虚拟化。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    pid: int
    x: int
    y: int
    width: int
    height: int

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.x + self.width, self.y + self.height)


def _window_title(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _client_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    r = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(r)):
        return None
    width, height = r.right - r.left, r.bottom - r.top
    if width <= 0 or height <= 0:
        return None
    pt = wintypes.POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        return None
    return (pt.x, pt.y, width, height)


def iter_windows() -> Iterable[WindowInfo]:
    """枚举所有可见、有标题、有客户区面积的顶层窗口。"""
    result: list[WindowInfo] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            title = _window_title(hwnd)
            if not title:
                return True
            rect = _client_rect(hwnd)
            if rect is None:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            result.append(WindowInfo(hwnd, title, int(pid.value), *rect))
        except Exception:
            pass
        return True

    user32.EnumWindows(_cb, 0)
    return result


def _process_name(pid: int) -> str:
    try:
        import psutil

        return psutil.Process(pid).name()
    except Exception:
        return ""


def find_game_window(process_name: str = "HTGame.exe", title_contains: str | None = None) -> WindowInfo | None:
    """按进程名（优先）或标题关键字找游戏窗口，取面积最大的那个。"""
    target = (process_name or "").strip().lower()
    candidates: list[WindowInfo] = []
    for win in iter_windows():
        if title_contains and title_contains.lower() not in win.title.lower():
            continue
        if target:
            if _process_name(win.pid).lower() != target:
                continue
        candidates.append(win)
    if not candidates:
        return None
    candidates.sort(key=lambda w: w.width * w.height, reverse=True)
    return candidates[0]


def process_names() -> set[str]:
    """用 Win32 快照枚举进程名（小写）。

    psutil 在受限环境里可能只看到一部分进程（同会话/同权限），
    而 TH32CS_SNAPPROCESS 快照基本不会被拦。
    """
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    names: set[str] = set()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return names
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            names.add(entry.szExeFile.lower())
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return names


def process_running(process_name: str = "HTGame.exe") -> bool:
    """判断进程是否在跑：优先 Win32 快照，失败再退回 psutil。"""
    if not process_name:
        return False
    target = process_name.strip().lower()
    try:
        if target in process_names():
            return True
    except Exception:
        pass
    try:
        import psutil

        for proc in psutil.process_iter(["name"]):
            try:
                if (proc.info.get("name") or "").lower() == target:
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except Exception:
        pass
    return False


def is_foreground(hwnd: int) -> bool:
    fg = user32.GetForegroundWindow()
    if not fg:
        return False
    if fg == hwnd:
        return True
    try:
        return user32.GetAncestor(fg, GA_ROOT) == hwnd
    except Exception:
        return False


def foreground_hwnd() -> int:
    return int(user32.GetForegroundWindow() or 0)


def window_title(hwnd: int) -> str:
    return _window_title(hwnd)


def primary_monitor_size() -> tuple[int, int]:
    """用 GetSystemMetrics 拿物理主屏尺寸。"""
    try:
        return (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
    except Exception:
        return (1920, 1080)


def open_folder(path: str | os.PathLike) -> tuple[bool, str]:
    """用系统默认方式打开文件夹。

    只尝试 ShellExecute（os.startfile）。**不要**去 spawn 一个新的
    explorer.exe：在受限环境（沙箱/无交互桌面）里它会以 0xc0000142
    崩溃并弹“应用程序无法正常启动”，比打不开还糟糕。
    失败时由调用方兜底（复制路径 / 提示用户）。
    """
    target = str(path)
    try:
        os.startfile(target)  # noqa: S606
        return True, ""
    except Exception as exc:
        return False, f"startfile: {exc}"

# --------------------------------------------------------------------------- 权限等级
_MEDIUM, _HIGH, _SYSTEM = 0x1000, 0x2000, 0x3000


def _integrity_of_pid(pid: int) -> int | None:
    """取进程的完整性级别（0x1000=中，0x2000=高，0x3000=系统）。"""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    a32 = ctypes.WinDLL("advapi32", use_last_error=True)
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.OpenProcess.restype = wintypes.HANDLE
    a32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    a32.OpenProcessToken.restype = wintypes.BOOL
    a32.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    a32.GetTokenInformation.restype = wintypes.BOOL
    a32.GetSidSubAuthorityCount.argtypes = (ctypes.c_void_p,)
    a32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    a32.GetSidSubAuthority.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    a32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

    class TOKEN_MANDATORY_LABEL(ctypes.Structure):
        _fields_ = [("Label", SID_AND_ATTRIBUTES)]

    hproc = k32.OpenProcess(0x1000, False, pid)          # QUERY_LIMITED_INFORMATION
    if not hproc:
        return None
    try:
        tok = wintypes.HANDLE()
        if not a32.OpenProcessToken(hproc, 0x0008, ctypes.byref(tok)):
            return None
        try:
            buf = ctypes.create_string_buffer(256)
            size = wintypes.DWORD()
            if not a32.GetTokenInformation(tok, 25, buf, 256, ctypes.byref(size)):
                return None
            label = ctypes.cast(buf, ctypes.POINTER(TOKEN_MANDATORY_LABEL)).contents
            count = a32.GetSidSubAuthorityCount(label.Label.Sid).contents.value
            ria = a32.GetSidSubAuthority(label.Label.Sid, count - 1).contents.value
            return int(ria)
        finally:
            k32.CloseHandle(tok)
    finally:
        k32.CloseHandle(hproc)


def integrity_level() -> int | None:
    return _integrity_of_pid(os.getpid())


def shell_integrity_level() -> int | None:
    """资源管理器（托盘的所有者）的完整性级别。

    不能靠进程快照找 explorer——有些系统镜像里它不出现在 TH32CS_SNAPPROCESS 里，
    甚至 tasklist 也看不到。这里通过 shell 的桌面窗口反查 PID。
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetShellWindow.restype = wintypes.HWND
    user32.FindWindowW.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))

    candidates = [user32.GetShellWindow(), user32.FindWindowW("Shell_TrayWnd", None)]
    for hwnd in candidates:
        if not hwnd:
            continue
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            level = _integrity_of_pid(int(pid.value))
            if level is not None:
                return level
    return None


def uac_elevates_without_prompt() -> bool:
    """管理员账户下会不会「静默提权」（UAC 设为从不通知）。"""
    try:
        import winreg

        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                             r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System")
        try:
            value, _ = winreg.QueryValueEx(key, "ConsentPromptBehaviorAdmin")
            return int(value) == 0
        finally:
            winreg.CloseKey(key)
    except Exception:
        return False


def tray_needs_elevation() -> tuple[bool, int | None, int | None]:
    """托盘要不要提权：返回 (是否不匹配, 本进程等级, shell 等级)。"""
    mine = integrity_level()
    shell = shell_integrity_level()
    if mine is None or shell is None:
        return (False, mine, shell)
    return (mine < shell, mine, shell)


def relaunch_elevated(extra_args: list[str]) -> bool:
    """用管理员权限重新启动自己（UAC 静默时无感）。"""
    import ctypes
    import sys

    def quote(s: str) -> str:
        return f'"{s}"' if " " in s else s

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteW.restype = wintypes.HINSTANCE
    shell32.ShellExecuteW.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                      wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int)
    if getattr(sys, "frozen", False):
        exe = sys.executable
        params = " ".join(quote(a) for a in extra_args)
    else:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        exe = sys.executable
        params = " ".join(quote(a) for a in [os.path.join(root, "run.py")] + extra_args)
    rc = shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
    return int(rc) > 32

def relaunch_elevated_async(extra_args: list[str], timeout: float = 8.0) -> bool:
    """在后台线程里请求提权，最多等 timeout 秒。

    ShellExecuteW("runas") 在某些环境下不返回（被策略拦住），直接调用会把
    启动流程卡死——所以放到守护线程里等，超时就放弃，程序照常以当前权限启动。
    """
    import threading

    if not sys.platform.startswith("win"):
        return False
    result = {"ok": False}

    def work() -> None:
        try:
            result["ok"] = relaunch_elevated(extra_args)
        except Exception:
            result["ok"] = False

    thread = threading.Thread(target=work, name="elevate", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        return False
    return bool(result["ok"])
