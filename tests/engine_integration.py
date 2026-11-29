"""引擎整体联调：假窗口上车 → 自动播放；切到空场景 → 淡出停止并推进下一首。

用静音 wav，避免测试时突然放声音。
运行：.venv\\Scripts\\python.exe tests\\engine_integration.py
"""

from __future__ import annotations

import struct
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(TESTS))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from fake_dashboard_window import GAUGE, H, TITLE, W  # noqa: E402

from nte_music.capture import FrameSource  # noqa: E402
from nte_music.config import Config  # noqa: E402
from nte_music.engine import AutoMusicEngine  # noqa: E402
from nte_music.imgio import imwrite  # noqa: E402
from nte_music.winutil import enable_dpi_awareness, find_game_window  # noqa: E402


def spawn(mode: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(TESTS / "fake_dashboard_window.py"), mode])


def wait_window(timeout: float = 8.0):
    end = time.time() + timeout
    while time.time() < end:
        win = find_game_window("", TITLE)
        if win and win.width > 100:
            return win
        time.sleep(0.2)
    return None


def make_silence(path: Path, seconds: float = 20.0) -> None:
    rate = 44100
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(struct.pack("<h", 0) * int(rate * seconds))


def wait_until(pred, timeout: float, step: float = 0.2) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


def main() -> int:
    enable_dpi_awareness()
    ok = True

    dash = spawn("dash")
    try:
        win = wait_window()
        if win is None:
            print("FAIL 没找到假窗口")
            return 1

        # 用这个窗口的画面做模板
        src = FrameSource(lambda: win, "auto", 6)
        assert src.ensure(), src.last_error
        frame = None
        for _ in range(20):
            frame = src.grab()
            if frame is not None:
                break
            time.sleep(0.1)
        src.close()
        assert frame is not None

        fh, fw = frame.shape[:2]
        x0, y0, x1, y1 = GAUGE
        crop = frame[y0:y1, x0:x1].copy()
        tmp = Path(tempfile.mkdtemp())
        tpl = tmp / "dashboard.png"
        imwrite(tpl, crop)
        margin = 0.12
        roi = [
            max(0.0, (x0 - crop.shape[1] * margin) / fw),
            max(0.0, (y0 - crop.shape[0] * margin) / fh),
            min(1.0, (crop.shape[1] * (1 + 2 * margin)) / fw),
            min(1.0, (crop.shape[0] * (1 + 2 * margin)) / fh),
        ]

        music = tmp / "music"
        music.mkdir()
        make_silence(music / "a.wav")
        make_silence(music / "b.wav")
        make_silence(music / "c.wav")

        cfg = Config(path=tmp / "config.json")
        cfg["music_dir"] = str(music)
        cfg["playlist"] = []
        cfg["checkpoints"] = [
            {
                "key": "dashboard",
                "name": "行车仪表盘",
                "template": str(tpl),
                "roi": roi,
                "threshold": 0.7,
                "weight": 1.0,
                "enabled": True,
            }
        ]
        cfg["required_weight"] = 1.0
        # 模板是从这张 fw 宽的画面里裁的，跨尺度换算要用它
        cfg["template_width"] = int(fw)
        cfg["enter_hits"] = 2
        cfg["exit_buffer_sec"] = 2.0
        cfg["capture_fps"] = 6
        cfg["fade_out_sec"] = 0.3
        cfg["fade_in_sec"] = 0.1
        cfg["volume"] = 0.05
        cfg["require_foreground"] = False

        eng = AutoMusicEngine(cfg)
        eng.set_window_override(win)
        eng.start()
        try:
            print("... 等待“上车”判定")
            got = wait_until(lambda: eng.snapshot().driving and eng.player.is_active, 20.0)
            s = eng.snapshot()
            print(f"{'PASS' if got else 'FAIL'} 检测到开车并开始播放  driving={s.driving} playing={s.playing} score={s.score:.3f}")
            ok = ok and got

            idx_before = eng.playlist.index

            print("... 关闭仪表盘，等待“下车”判定")
            dash.terminate()
            dash.wait(timeout=5)
            blank = spawn("blank")
            time.sleep(1.2)
            bwin = wait_window()
            if bwin is None:
                print("FAIL 没找到空场景窗口")
                return 1
            eng.set_window_override(bwin)

            stopped = wait_until(lambda: (not eng.snapshot().driving) and (not eng.player.is_active), 12.0)
            s2 = eng.snapshot()
            print(f"{'PASS' if stopped else 'FAIL'} 停车后淡出停止  driving={s2.driving} playing={s2.playing} score={s2.score:.3f}")
            ok = ok and stopped

            advanced = eng.playlist.index != idx_before
            print(f"{'PASS' if advanced else 'FAIL'} 下次从下一首开始  index {idx_before} -> {eng.playlist.index}")
            ok = ok and advanced
            blank.terminate()
            blank.wait(timeout=5)
        finally:
            eng.shutdown()
    finally:
        try:
            dash.terminate()
        except Exception:
            pass

    print("\n联调结果：", "通过" if ok else "失败")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
