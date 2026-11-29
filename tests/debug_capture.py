"""临时诊断：看看三个截屏后端各自能不能用、尺寸对不对。"""

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import numpy as np  # noqa: E402

from fake_dashboard_window import TITLE  # noqa: E402
from nte_music.winutil import enable_dpi_awareness, find_game_window  # noqa: E402

enable_dpi_awareness()
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

win = None
for _ in range(40):
    win = find_game_window("", TITLE)
    if win is not None:
        break
    time.sleep(0.2)

print("window:", win)
if win is None:
    raise SystemExit(1)

print("\n--- WGC ---")
try:
    from nte_music.capture import WgcCapturer

    c = WgcCapturer(win.hwnd, 4)
    c.start()
    t0 = time.time()
    frame = None
    while time.time() - t0 < 3:
        frame = c.grab()
        if frame is not None:
            break
        time.sleep(0.1)
    print("wgc frame:", None if frame is None else (frame.shape, float(frame.mean())))
    c.stop()
except Exception as exc:
    print("wgc error:", type(exc).__name__, exc)

print("\n--- DXGI ---")
try:
    from nte_music.capture import DxgiCapturer

    d = DxgiCapturer(lambda: win, 0)
    d.start()
    frame = None
    t0 = time.time()
    while time.time() - t0 < 3:
        frame = d.grab()
        if frame is not None:
            break
        time.sleep(0.1)
    print("dxgi frame:", None if frame is None else (frame.shape, float(frame.mean())))
    d.stop()
except Exception as exc:
    print("dxgi error:", type(exc).__name__, exc)

print("\n--- GDI (mss) ---")
try:
    import mss

    with mss.mss() as sct:
        bbox = {"left": win.x, "top": win.y, "width": win.width, "height": win.height}
        shot = sct.grab(bbox)
        arr = np.asarray(shot)
        print("bbox:", bbox, "shot.size:", shot.size, "array:", arr.shape)
        print("monitors:", sct.monitors)
except Exception as exc:
    print("mss error:", type(exc).__name__, exc)

print("\n--- screen metrics ---")
import ctypes

user32 = ctypes.windll.user32
print("GetSystemMetrics 0/1:", user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
try:
    print("dpi:", ctypes.windll.shcore.GetDpiForWindow(win.hwnd))
except Exception as exc:
    print("dpi err", exc)
