"""系统托盘：直接用 Win32 的 Shell_NotifyIcon 实现。

之前用 pystray，它把「加图标」放在一个异步 setup 线程里，`icon.visible` 只表示
「调用过」，并不代表图标真的进了任务栏；而且图标要先转成临时 .ico 再 LoadImage，
受限环境里任何一步失败都会得到一个不可见的空图标。

这里自己来：
  * HICON 直接从 assets/app.ico 用 LoadImageW 载入，载入失败立刻能发现；
  * Shell_NotifyIconW 的返回值逐个检查；
  * 右键菜单用原生 popup menu，点哪项直接回调。
"""

from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes

log = logging.getLogger(__name__)

WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_COMMAND = 0x0111
WM_DESTROY = 0x0002
WM_NULL = 0x0000

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIM_SETVERSION = 0x00000004

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010

NIIF_INFO = 0x00000001

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SM_CXSMICON = 49
SM_CYSMICON = 50

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
MF_GRAYED = 0x00000001
TPM_RIGHTBUTTON = 0x0002
TPM_BOTTOMALIGN = 0x0020
TPM_LEFTALIGN = 0x0000

ID_OPEN = 1001
ID_PLAY = 1002
ID_PREV = 1003
ID_NEXT = 1004
ID_RELOAD = 1005
ID_QUIT = 1006

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_shell32 = ctypes.WinDLL("shell32", use_last_error=True)

_user32.CreateWindowExW.restype = wintypes.HWND
_user32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                    wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                    wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
_user32.LoadImageW.restype = wintypes.HANDLE
_user32.LoadImageW.argtypes = (wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                               ctypes.c_int, ctypes.c_int, wintypes.UINT)
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_shell32.Shell_NotifyIconW.restype = wintypes.BOOL
_shell32.Shell_NotifyIconW.argtypes = (wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
# 菜单句柄在 64 位下必须声明返回类型，否则会被截断成 int
_user32.CreatePopupMenu.restype = wintypes.HMENU
_user32.AppendMenuW.argtypes = (wintypes.HMENU, wintypes.UINT, wintypes.UINT, wintypes.LPCWSTR)
_user32.DestroyMenu.argtypes = (wintypes.HMENU,)
_user32.TrackPopupMenu.argtypes = (wintypes.HMENU, wintypes.UINT, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.LPVOID)
_user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
_user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
_user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_user32.RegisterWindowMessageW.restype = wintypes.UINT
_user32.RegisterClassW.argtypes = (ctypes.POINTER(WNDCLASSW),)
_user32.GetSystemMetrics.restype = ctypes.c_int


class TrayIcon:
    """Win32 托盘图标（替代 pystray）。"""

    def __init__(self, app) -> None:
        self.app = app
        self.failed = False
        self._hwnd = None
        self._hicon = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._wndproc_ref = None
        self._taskbar_created = 0
        self._nid = None
        self.last_error = 0
        self.last_stage = ""

    # ---------------------------------------------------------------- 对外接口
    @property
    def visible(self) -> bool:
        return bool(self._hwnd) and not self.failed

    def start(self) -> None:
        self.failed = False
        self.last_error = 0
        self.last_stage = "启动"
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)
        self._thread.start()
        if not self._ready.wait(3.0):
            self.failed = True
            self.last_stage = self.last_stage or "等待就绪超时"
            log.warning("托盘图标 3 秒内没有就绪")
        elif self.visible:
            log.info("托盘图标已显示")
        else:
            log.warning("托盘图标启动失败：%s（错误码 %s）", self.last_stage, self.last_error)

    def stop(self) -> None:
        try:
            if self._hwnd:
                _user32.PostMessageW(self._hwnd, WM_DESTROY, 0, 0)
        except Exception:
            pass

    def refresh(self) -> None:
        """菜单项文字是动态的，这里不需要预先刷新（每次右键都会重建）。"""

    def notify(self, message: str, title: str = "NTE-AutoMusic") -> None:
        try:
            if not self._nid:
                return
            nid = self._nid
            nid.uFlags = NIF_INFO
            nid.szInfo = message[:255]
            nid.szInfoTitle = title[:63]
            nid.dwInfoFlags = NIIF_INFO
            _shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        except Exception:
            log.debug("托盘气泡发送失败", exc_info=True)

    # ---------------------------------------------------------------- 内部
    def _icon_path(self):
        from . import render

        return render.window_icon_path()

    def _run(self) -> None:
        try:
            hinst = _kernel32.GetModuleHandleW(None)
            class_name = f"NTE-AutoMusicTray{id(self)}"

            self._wndproc_ref = WNDPROC(self._wndproc)
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = class_name
            atom = _user32.RegisterClassW(ctypes.byref(wc))
            if not atom:
                err = ctypes.get_last_error()
                # 已经注册过也算成功
                if err not in (0, 1410):
                    raise OSError(f"RegisterClassW 失败：{err}")

            self._hwnd = _user32.CreateWindowExW(
                0, class_name, "NTE-AutoMusic", 0, 0, 0, 0, 0,
                None, None, hinst, None,
            )
            if not self._hwnd:
                raise OSError(f"CreateWindowExW 失败：{ctypes.get_last_error()}")

            self._taskbar_created = _user32.RegisterWindowMessageW("TaskbarCreated")

            if not self._add_icon():
                raise OSError("Shell_NotifyIcon(NIM_ADD) 返回失败")

            self._ready.set()
            msg = wintypes.MSG()
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            self.failed = True
            self.last_stage = f"异常：{exc}"
            log.warning("托盘初始化失败：%s", exc)
            self._ready.set()
        finally:
            self._remove_icon()

    def _add_icon(self) -> bool:
        path = self._icon_path()
        if path is None:
            log.warning("找不到 assets/app.ico，托盘图标无法显示")
            return False
        cx = _user32.GetSystemMetrics(SM_CXSMICON) or 16
        cy = _user32.GetSystemMetrics(SM_CYSMICON) or 16
        hicon = _user32.LoadImageW(None, str(path), IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
        if not hicon:
            self.last_error = ctypes.get_last_error()
            self.last_stage = "LoadImageW 载入 app.ico 失败"
            log.warning("LoadImageW 载入托盘图标失败：%s（err=%s）", path, self.last_error)
            return False
        self._hicon = hicon

        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = hicon
        nid.szTip = "NTE-AutoMusic · 开车自动放歌"
        ok = bool(_shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        if not ok:
            self.last_error = ctypes.get_last_error()
            self.last_stage = "Shell_NotifyIcon(NIM_ADD) 被系统拒绝"
            log.warning("Shell_NotifyIcon(NIM_ADD) 失败：%s", self.last_error)
            return False
        nid.uVersion = 4          # NOTIFYICON_VERSION_4
        _shell32.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(nid))
        self._nid = nid
        log.info("托盘图标已加入任务栏（图标 %dx%d）", cx, cy)
        return True

    def _remove_icon(self) -> None:
        try:
            if self._nid is not None:
                _shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
                self._nid = None
        except Exception:
            pass

    # ---------------------------------------------------------------- 消息处理
    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                action = lparam & 0xFFFF
                if action == WM_LBUTTONUP:
                    self._call(self.app.show_window)
                elif action == WM_RBUTTONUP:
                    self._show_menu(hwnd)
                return 0
            if msg == WM_COMMAND:
                self._on_command(wparam & 0xFFFF)
                return 0
            if msg == WM_DESTROY:
                _user32.PostQuitMessage(0)
                return 0
            if self._taskbar_created and msg == self._taskbar_created:
                # 资源管理器重启后图标会丢，重新加一次
                self._add_icon()
                return 0
        except Exception:
            log.debug("托盘消息处理异常", exc_info=True)
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _call(self, fn) -> None:
        """把动作丢回 Tk 线程执行。"""
        try:
            self.app.ui.root.after(0, fn)
        except Exception:
            try:
                fn()
            except Exception:
                log.debug("托盘动作失败", exc_info=True)

    def _show_menu(self, hwnd) -> None:
        menu = _user32.CreatePopupMenu()
        try:
            track = getattr(self.app, "tray_track_text", "")
            status = getattr(self.app, "tray_status_text", "")
            _user32.AppendMenuW(menu, MF_STRING, ID_OPEN, "打开控制面板")
            _user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            _user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, f"♪ {track}" if track else "未在播放")
            _user32.AppendMenuW(menu, MF_STRING, ID_PLAY, "播放 / 暂停")
            _user32.AppendMenuW(menu, MF_STRING, ID_PREV, "上一首")
            _user32.AppendMenuW(menu, MF_STRING, ID_NEXT, "下一首")
            _user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            _user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, status or "")
            _user32.AppendMenuW(menu, MF_STRING, ID_RELOAD, "重新识别模板")
            _user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            _user32.AppendMenuW(menu, MF_STRING, ID_QUIT, "退出")

            pt = wintypes.POINT()
            _user32.GetCursorPos(ctypes.byref(pt))
            _user32.SetForegroundWindow(hwnd)
            _user32.TrackPopupMenu(
                menu,
                TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON,
                pt.x, pt.y, 0, hwnd, None,
            )
            _user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            _user32.DestroyMenu(menu)

    def _on_command(self, cmd: int) -> None:
        if cmd == ID_OPEN:
            self._call(self.app.show_window)
        elif cmd == ID_PLAY:
            self._call(self.app.toggle_play)
        elif cmd == ID_PREV:
            self._call(self.app.prev_track)
        elif cmd == ID_NEXT:
            self._call(self.app.next_track)
        elif cmd == ID_RELOAD:
            self._call(self.app.reload_template)
        elif cmd == ID_QUIT:
            self._call(self.app.quit_app)
