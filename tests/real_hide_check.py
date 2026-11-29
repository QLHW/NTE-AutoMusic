"""实机验证「关闭窗口时」的两种行为（不用模拟窗口，直接用打包好的 exe）。

做法：
  1. 改 dist 里的配置，分别设成「隐藏到托盘 / 最小化到任务栏」
  2. 启动真正的 NTE-AutoMusic.exe
  3. 通过 Win32 给主窗口发 WM_CLOSE（等价于用户点 ✕）
  4. 用 IsWindowVisible / IsIconic 读真实状态，断言结果

运行：.venv\\Scripts\\python.exe tests\\real_hide_check.py
"""

from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "dist" / "NTE-AutoMusic" / "NTE-AutoMusic.exe"
CFG = ROOT / "dist" / "NTE-AutoMusic" / "data" / "config.json"
TITLE_KEY = "车载音乐"

user32 = ctypes.WinDLL("user32", use_last_error=True)
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))


def find_window() -> int | None:
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if TITLE_KEY in buf.value:
                found.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else None


def set_cfg(hide_to_tray: bool) -> None:
    CFG.parent.mkdir(parents=True, exist_ok=True)
    cfg = {}
    if CFG.exists():
        try:
            cfg = json.loads(CFG.read_text(encoding="utf-8-sig"))
        except Exception:
            cfg = {}
    cfg["hide_to_tray"] = hide_to_tray
    CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def run_case(hide_to_tray: bool) -> None:
    label = "隐藏到托盘" if hide_to_tray else "最小化到任务栏"
    set_cfg(hide_to_tray)
    proc = subprocess.Popen([str(EXE)], cwd=str(EXE.parent))
    try:
        hwnd = None
        for _ in range(40):
            time.sleep(0.5)
            hwnd = find_window()
            if hwnd:
                break
        check(f"[{label}] 主窗口出现", hwnd is not None)
        if not hwnd:
            return
        time.sleep(2.0)                       # 等托盘线程就绪
        check(f"[{label}] 隐藏前窗口可见", bool(user32.IsWindowVisible(hwnd)))
        user32.PostMessageW(hwnd, 0x0010, 0, 0)   # WM_CLOSE
        time.sleep(2.5)
        visible = bool(user32.IsWindowVisible(hwnd))
        iconic = bool(user32.IsIconic(hwnd))
        if hide_to_tray:
            check(f"[{label}] 窗口已收起（不在任务栏）", not visible, f"visible={visible}")
            check(f"[{label}] 不是最小化", not iconic, f"iconic={iconic}")
        else:
            check(f"[{label}] 窗口仍可见（最小化到任务栏）", visible, f"visible={visible}")
            check(f"[{label}] 处于最小化状态", iconic, f"iconic={iconic}")
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            proc.kill()
        time.sleep(1.0)


def main() -> int:
    if not EXE.exists():
        print(f"找不到 exe：{EXE}")
        return 1
    print(f"实测目标：{EXE}")
    run_case(True)
    run_case(False)
    fails = [r for r in RESULTS if not r[1]]
    print("\n" + "=" * 52)
    print(f"合计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(fails)}，失败 {len(fails)}")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
