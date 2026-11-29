"""入口：python -m nte_music 或打包后的 exe。"""

from __future__ import annotations

import argparse
import ctypes
import logging
import sys
from pathlib import Path

_instance_handle = None
ERROR_ALREADY_EXISTS = 183
MUTEX_NAME = "Local\\NTE-AutoMusic-SingleInstance"


def _elevation_marker_path():
    from .paths import data_dir

    return data_dir() / "elevation.json"


def _read_marker() -> dict:
    import json

    try:
        path = _elevation_marker_path()
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        pass
    return {}


def _write_marker(state: str, detail: str = "") -> None:
    import json

    try:
        path = _elevation_marker_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"state": state, "detail": detail}, ensure_ascii=False),
                        encoding="utf-8")
    except Exception:
        pass


def _maybe_relaunch_elevated() -> bool:
    """必要时静默提权重启一次。返回 True 表示「已经交给新实例了，本进程退出」。

    只在系统「UAC 从不通知」（ConsentPromptBehaviorAdmin=0）时尝试，
    这样不会弹 UAC 框；每台机器只尝试一次，结果记进 elevation.json。
    """
    try:
        from . import winutil

        marker = _read_marker()
        if marker.get("state") in ("done", "unsupported", "not_needed"):
            return False

        needs, mine, shell = winutil.tray_needs_elevation()
        if not needs:
            _write_marker("not_needed")
            return False
        if not winutil.uac_elevates_without_prompt():
            _write_marker("unsupported", "系统会在提权时弹框，改为手动按钮")
            _log_line(f"权限 0x{mine:x} < 资源管理器 0x{shell:x}，但 UAC 会弹框，不自动提权")
            return False

        ok = winutil.relaunch_elevated_async(
            sys.argv[1:] + ["--elevated-ok"], timeout=10.0
        )
        if ok:
            _write_marker("done", "已静默提权")
            _log_line(f"权限 0x{mine:x} < 资源管理器 0x{shell:x}，已静默提权重启")
            return True
        _write_marker("unsupported", "提权请求失败或超时")
        _log_line("提权请求失败或超时，按当前权限继续运行")
        return False
    except Exception:
        return False


def _acquire_single_instance() -> bool:
    """命名互斥量保证同时只有一个实例。

    注意要用 HANDLE 作为返回类型：默认 c_int 会把 64 位句柄截断，
    虽然靠「不关闭句柄」也能维持互斥量，但判断容易出岔子。
    """
    global _instance_handle
    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CreateMutexW.argtypes = (wintypes.LPCVOID, wintypes.BOOL, wintypes.LPCWSTR)
        handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        err = ctypes.get_last_error()
        if not handle:
            return _fallback_process_check()
        _instance_handle = handle          # 一直持有，进程结束才释放
        return err != ERROR_ALREADY_EXISTS
    except Exception:
        return _fallback_process_check()


def _fallback_process_check() -> bool:
    """互斥量用不了（极少见）时的保底：数一数还有没有别的自己在跑。"""
    try:
        import psutil

        me = _own_pid()
        frozen = bool(getattr(sys, "frozen", False))
        target = Path(sys.executable).name.lower()
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            if proc.info.get("pid") == me:
                continue
            name = (proc.info.get("name") or "").lower()
            if not frozen:
                if name not in ("python.exe", "pythonw.exe"):
                    continue
                cmd = " ".join(proc.info.get("cmdline") or []).lower()
                if "run.py" not in cmd or "--watch" in cmd:
                    continue
            elif name != target:
                continue
            return False
        return True
    except Exception:
        return True      # 查不出来就放行，总比误杀正常启动好


def _own_pid() -> int:
    import os

    return os.getpid()


def _log_line(message: str) -> None:
    """往单独的小日志写一行。

    不能直接写主日志：主程序正开着 RotatingFileHandler，文件被独占，
    第二个实例追加会失败。窗口模式下 print 又看不到，所以单独记一份。
    """
    try:
        from .paths import logs_dir

        path = logs_dir() / "instance.log"
        with path.open("a", encoding="utf-8") as f:
            import time as _t

            f.write(f"{_t.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except Exception:
        pass


def _fix_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def clear_network_mark() -> bool:
    """清掉 Windows 打在 exe 上的「来自网络」标记（Zone.Identifier）。

    没有数字签名的 exe 只要带这个标记，SmartScreen 每次启动都会拦一次。
    用户在提示框点过「仍要运行」之后程序已经跑起来了，顺手把标记删掉，
    以后就不会再弹。返回 True 表示这次确实清掉了东西。
    """
    if not getattr(sys, "frozen", False):
        return False
    try:
        exe = str(Path(sys.executable).resolve())
        stream = exe + ":Zone.Identifier"
        if ctypes.windll.kernel32.DeleteFileW(stream):
            logging.getLogger(__name__).info(
                "已清除 SmartScreen 的“来自网络”标记，下次启动不会再被拦"
            )
            return True
    except Exception:
        pass
    return False


def _watch_mode() -> int:
    """轻量监听：等《异环》启动后再拉起主程序（自身常驻，内存很小）。

    开机时由启动项调用，所以不需要用户「手动绑定」游戏。
    """
    import time

    from . import autostart
    from .winutil import find_game_window, process_running

    if not _acquire_named_mutex("Local\\NTE-AutoMusic-Watch"):
        return 0

    try:
        from .app import setup_logging

        setup_logging()
    except Exception:
        pass

    try:
        from .config import Config

        cfg = Config().load()
        target = str(cfg.get("watch_process") or "HTGame.exe")
        bound = str(cfg.get("game_exe") or "")
        enabled = bool(cfg.get("watch_game", True))
    except Exception:
        target, bound, enabled = "HTGame.exe", "", True

    if not enabled:
        return 0

    if bound:
        logging.getLogger(__name__).info("监听模式启动，等待绑定的启动项 %s", bound)
    else:
        logging.getLogger(__name__).info("监听模式启动，等待 %s（未绑定启动项）", target)

    last_spawn = 0.0
    spawn_gap = 20.0     # 两次拉起的间隔，避免用户刚关掉又被弹出来
    armed = True         # 本次游戏会话是否还允许自动拉起（用户关掉后就不再打扰）
    while True:
        try:
            # 只认「游戏本体」：HTGame.exe 进程，或绑定的就是游戏本体时的进程；
            # **不能**把启动器（NTEGame.exe / NTELauncher.exe）算进来——启动器会常驻，
            # 会导致游戏关掉后仍不断拉起程序。
            names = ["HTGame.exe"]
            if bound and Path(bound).name.lower() == "htgame.exe":
                names.append(target)
            running = any(process_running(n) for n in names)
            if not running and bound:
                running = _bound_exe_running(bound) and Path(bound).name.lower() == "htgame.exe"
            if not running:
                # 兜底：标题里带「异环」但**不是**启动器的窗口
                win = find_game_window("HTGame.exe")
                if win is not None and "启动器" not in (win.title or ""):
                    running = True

            if not running:
                # 游戏退出了：重置，下次异环启动时重新响应
                armed = True
                last_spawn = 0.0
            elif autostart.main_running():
                # 主程序已经在跑（不管是自动拉起还是用户手动开的）：
                # 本次游戏会话就算处理过了，用户之后关掉也不再自动弹出
                armed = False
            elif armed:
                now = time.time()
                if now - last_spawn >= spawn_gap:
                    if autostart.spawn_main("--tray"):
                        last_spawn = now
                        armed = False
                        logging.getLogger(__name__).info(
                            "检测到游戏本体，已拉起主程序（本次游戏会话只拉一次）")
                        time.sleep(6)
        except Exception:
            pass
        time.sleep(4)


def _bound_exe_running(path: str) -> bool:
    """绑定的启动项是否在运行（按完整路径比对）。"""
    try:
        import psutil

        want = str(path).lower()
        for proc in psutil.process_iter(["exe"]):
            exe = (proc.info.get("exe") or "").lower()
            if exe and exe == want:
                return True
    except Exception:
        pass
    return False


def _acquire_named_mutex(name: str) -> bool:
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, name)
        globals().setdefault("_extra_handles", []).append(handle)
        return ctypes.get_last_error() != ERROR_ALREADY_EXISTS
    except Exception:
        return True


def main(argv: list[str] | None = None) -> int:
    _fix_console_encoding()
    parser = argparse.ArgumentParser(prog="NTE-AutoMusic", description="异环开车自动放歌")
    parser.add_argument("--version", action="store_true", help="打印版本号")
    parser.add_argument("--probe", action="store_true", help="命令行自检：窗口/截屏后端/模板")
    parser.add_argument("--no-tray", action="store_true", help="不创建托盘图标")
    parser.add_argument("--smoke", type=float, default=0.0, help="界面冒烟测试：N 秒后自动退出")
    parser.add_argument("--tray", action="store_true", help="启动后直接隐藏到托盘")
    parser.add_argument("--watch", action="store_true", help="只做监听：异环启动时再拉起主程序")
    parser.add_argument("--elevated-ok", action="store_true", help="内部用：已经提权过，别再重启")
    args = parser.parse_args(argv)

    from . import __version__

    if args.version:
        print(f"NTE-AutoMusic {__version__}")
        return 0

    if args.watch:
        return _watch_mode()

    if args.probe:
        return _probe()

    # 注意：这里**不做**任何自动提权。
    # 实测：对未签名的 exe 调用 ShellExecuteW("runas") 会先弹出
    # 「打开文件 - 安全警告」，用户必须手动确认，反而成了「每次启动都要点一下」。
    # 托盘因此不可用时自动退回「最小化到任务栏」，需要托盘的人可以在设置里手动
    # 「以管理员身份重启」一次（那一次确认是用户主动触发的）。
    if not args.no_tray and not args.elevated_ok:
        try:
            from . import winutil

            needs, mine, shell = winutil.tray_needs_elevation()
            if needs:
                _log_line(
                    f"权限 0x{mine:x} 低于资源管理器 0x{shell:x}，托盘图标将不可用（不自动提权）"
                )
        except Exception:
            pass

    from .paths import show_request_path

    if not _acquire_single_instance():
        # 已经有一个在跑了：让它把窗口显示出来，然后自己退出
        try:
            show_request_path().write_text("1", encoding="utf-8")
        except Exception:
            pass
        _log_line("已有一个实例在运行，已请求它显示窗口，本次启动退出")
        print("已有一个实例在运行，已请求它显示窗口。")
        return 0
    try:
        show_request_path().unlink(missing_ok=True)
    except Exception:
        pass

    from .app import App

    app = App()
    if args.tray:
        app.force_tray = True
    clear_network_mark()
    if args.smoke > 0:
        app.ui.root.after(int(args.smoke * 1000), app.quit_app)
    app.run()
    return 0


def _probe() -> int:
    from .app import setup_logging
    from .checkpoints import MultiDetector
    from .config import Config
    from .winutil import enable_dpi_awareness, find_game_window, process_running

    setup_logging()
    enable_dpi_awareness()
    cfg = Config().load()

    print("=== 环境自检 ===")
    print(f"监听进程 : {cfg.get('watch_process')}")
    print(f"进程状态 : {'运行中' if process_running(cfg.get('watch_process')) else '未运行'}")
    win = find_game_window(cfg.get("watch_process"))
    if win:
        print(f"游戏窗口 : {win.title!r} hwnd={win.hwnd} 客户区={win.width}x{win.height} @({win.x},{win.y})")
    else:
        print("游戏窗口 : 未找到")

    det = MultiDetector(
        cfg.get("checkpoints") or [],
        required_weight=float(cfg.get("required_weight", 2.0)),
        work_width=int(cfg.get("work_width", 1280)),
        template_width=int(cfg.get("template_width", 0) or 0),
    )
    print(f"检查点   : 需要 {det.required_weight:.1f} 分")
    for cp in det.checkpoints:
        mark = "已载入" if cp.ready else f"缺失（{cp.error}）"
        print(f"  - {cp.name:<8} {mark}  threshold={cp.threshold}")

    if win:
        from .capture import FrameSource

        src = FrameSource(lambda: win, cfg.get("capture_backend", "auto"), int(cfg.get("capture_fps", 4)))
        info = src.probe()
        print(f"截屏后端 : {info.get('backend') or info.get('error')}")
        if info.get("frame_size"):
            frame = src.grab()
            if frame is not None and det.ready:
                res = det.detect(frame)
                print(f"识别结果 : 权重 {res.total_weight:.1f}/{det.required_weight:.1f} -> {'命中' if res.hit else '未命中'}")
                for key, sc in res.scores.items():
                    print(f"  {key:<10} {sc:.3f}")
        src.close()
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
