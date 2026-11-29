"""端到端自测：假窗口 → 截屏 → 模板 → 检测 → 状态机 → 歌单 → 播放器。

运行：
    .venv\\Scripts\\python.exe tests\\selftest.py
"""

from __future__ import annotations

import math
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
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from fake_dashboard_window import GAUGE, H, TITLE, W  # noqa: E402

from nte_music.capture import FrameSource  # noqa: E402
from nte_music.config import Config  # noqa: E402
from nte_music.detector import DashboardDetector  # noqa: E402
from nte_music.engine import AutoMusicEngine  # noqa: E402
from nte_music.imgio import imwrite  # noqa: E402
from nte_music.playlist import Playlist  # noqa: E402
from nte_music.winutil import enable_dpi_awareness, find_game_window  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
STATE: dict = {}


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))


def spawn_window(mode: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(TESTS / "fake_dashboard_window.py"), mode])


def wait_window(timeout: float = 6.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        win = find_game_window("", TITLE)
        if win is not None and win.width > 100:
            return win
        time.sleep(0.2)
    return None


def grab_from(win, backend="auto", fps=4, timeout=4.0):
    src = FrameSource(lambda: win, backend, fps)
    if not src.ensure():
        return src, None
    deadline = time.time() + timeout
    frame = None
    while time.time() < deadline:
        frame = src.grab()
        if frame is not None and frame.mean() > 1.0:
            break
        time.sleep(0.15)
    return src, frame


def test_capture_and_detect() -> None:
    print("\n--- 1. 截屏 + 仪表盘识别 ---")
    proc = spawn_window("dash")
    try:
        win = wait_window()
        check("找到自测窗口", win is not None, f"{win.title if win else 'none'}")
        if win is None:
            return
        check("客户区尺寸符合预期", (win.width, win.height) == (W, H), f"{win.width}x{win.height}")

        src, frame = grab_from(win)
        try:
            check("截到画面", frame is not None and frame.mean() > 1.0,
                  f"backend={src.active_backend} shape={None if frame is None else frame.shape} err={src.last_error}")
            if frame is None:
                return
            check("画面尺寸等于客户区", frame.shape[:2] == (H, W), f"{frame.shape[:2]}")

            fh, fw = frame.shape[:2]
            x0, y0, x1, y1 = GAUGE
            sx, sy = fw / W, fh / H
            crop = frame[int(y0 * sy):int(y1 * sy), int(x0 * sx):int(x1 * sx)].copy()
            check("模板裁剪非空", crop.size > 0, f"{crop.shape}")

            tmp = Path(tempfile.mkdtemp())
            tpl_path = tmp / "dashboard.png"
            check("模板写入成功", imwrite(tpl_path, crop), str(tpl_path))

            margin = 0.12
            roi = [
                max(0.0, (x0 * sx - crop.shape[1] * margin) / fw),
                max(0.0, (y0 * sy - crop.shape[0] * margin) / fh),
                min(1.0, (crop.shape[1] * (1 + 2 * margin)) / fw),
                min(1.0, (crop.shape[0] * (1 + 2 * margin)) / fh),
            ]
            det = DashboardDetector(str(tpl_path), None, roi, threshold=0.70,
                                    scale_min=0.95, scale_max=1.05, scale_steps=3, work_width=1280,
                                    template_width=fw)
            check("模板可载入", det.load(), det.load_error)

            t0 = time.perf_counter()
            res = det.detect(frame)
            cost = (time.perf_counter() - t0) * 1000
            check("开车帧命中", res.ok and res.score >= 0.80, f"score={res.score:.3f} {cost:.1f}ms")
            STATE["det"] = det
        finally:
            src.close()
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    print("\n--- 2. 空场景不误判 ---")
    proc = spawn_window("blank")
    try:
        win = wait_window()
        if win is None:
            check("找到空场景窗口", False)
            return
        src, frame = grab_from(win)
        try:
            if frame is None:
                check("空场景截到画面", False)
                return
            det = STATE.get("det")
            if det is None:
                check("复用检测器", False)
                return
            res2 = det.detect(frame)
            check("空场景未命中", not res2.ok, f"score={res2.score:.3f}")
        finally:
            src.close()
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_state_machine() -> None:
    print("\n--- 3. 上车/停车状态机 ---")
    cfg = Config()
    cfg["enter_hits"] = 2
    cfg["exit_buffer_sec"] = 3.0
    eng = AutoMusicEngine(cfg)

    t = 1000.0
    eng._apply_state_machine(True, t)
    check("单帧不判定上车", not eng._driving)
    eng._apply_state_machine(True, t + 0.25)
    check("连续 2 帧判定上车", eng._driving)

    eng._apply_state_machine(False, t + 0.50)
    eng._apply_state_machine(False, t + 2.50)
    check("缓冲期内保持开车状态", eng._driving, f"last_hit={eng._last_hit_ts}")

    # last_hit = t+0.25，缓冲 3 秒 → 3.25 之后才算停车
    eng._apply_state_machine(False, t + 3.10)
    check("缓冲未到期不误判停车", eng._driving)
    eng._apply_state_machine(False, t + 3.30)
    check("超过 3 秒缓冲后判定停车", not eng._driving)

    # 掉帧抖动不应频繁切歌
    eng._apply_state_machine(True, t + 3.30)
    eng._apply_state_machine(True, t + 3.55)
    eng._apply_state_machine(False, t + 3.70)
    eng._apply_state_machine(True, t + 3.95)
    check("闪断不退出开车状态", eng._driving)


def test_playlist() -> None:
    print("\n--- 4. 歌单与四种模式 ---")
    tmp = Path(tempfile.mkdtemp())
    for i in range(1, 6):
        (tmp / f"0{i} track.mp3").write_bytes(b"\x00")
    (tmp / "not-audio.txt").write_text("x")

    pl = Playlist("loop_all")
    pl.reload(tmp)
    check("扫描到 5 首（忽略非音频）", len(pl.tracks) == 5, f"{[p.name for p in pl.tracks]}")

    pl.set_mode("sequential")
    pl.set_index(0)
    ok = True
    for _ in range(4):
        ok = ok and pl.advance(natural_end=True) is not None
    check("顺序播放走到最后一首", ok and pl.index == 4)
    check("顺序播放放完返回 None", pl.advance(natural_end=True) is None)

    pl.set_mode("loop_all")
    pl.set_index(4)
    check("列表循环回到第一首", pl.advance(natural_end=True) is not None and pl.index == 0)

    pl.set_mode("loop_one")
    pl.set_index(2)
    before = pl.index
    now = pl.advance(natural_end=True, keep_index_on_single_loop=True)
    check("单曲循环原地重放", pl.index == before and now is not None)

    pl.set_mode("shuffle")
    pl.set_index(0)
    seen = set()
    for _ in range(5):
        pl.advance(natural_end=True)
        seen.add(pl.index)
    check("随机播放一轮内不重复", len(seen) == 5, f"seens={len(seen)}")

    print("\n--- 5. 隐藏曲目 ---")
    pl2 = Playlist("loop_all")
    hid = [str(pl.tracks[1].relative_to(tmp))]
    pl2.reload(tmp, hidden=hid)
    check("隐藏后少一首", len(pl2.tracks) == 4)


def _make_wav(path: Path, seconds: float = 0.6) -> None:
    rate = 44100
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * t / rate))) for t in range(int(rate * seconds))
        )
        wf.writeframes(frames)


def test_player() -> None:
    print("\n--- 6. 播放器 ---")
    from nte_music.player import MusicPlayer, PlayerError

    tmp = Path(tempfile.mkdtemp())
    wav = tmp / "tone.wav"
    _make_wav(wav, 0.8)

    player = MusicPlayer(volume=0.5, fade_in_sec=0.1, fade_out_sec=0.2)
    try:
        player.start()
    except PlayerError as exc:
        check("音频设备可用", False, str(exc))
        return
    try:
        ended = {"n": 0}
        player.on_track_end = lambda: ended.__setitem__("n", ended["n"] + 1)
        ok = player.play_file(wav)
        check("开始播放", ok and player.is_active)
        time.sleep(0.35)
        check("播放中保持活跃", player.is_active)
        player.fade_out_and_stop()
        time.sleep(0.6)
        check("淡出后停止", player.state == "stopped")
        player.play_file(wav)
        time.sleep(1.1)
        check("播完触发结束回调", ended["n"] >= 1, f"ends={ended['n']}")
    finally:
        player.shutdown()


def main() -> int:
    enable_dpi_awareness()
    print("NTE-AutoMusic 自测开始")
    test_capture_and_detect()
    test_state_machine()
    test_playlist()
    test_player()

    fails = [r for r in RESULTS if not r[1]]
    print("\n" + "=" * 52)
    print(f"合计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(fails)}，失败 {len(fails)}")
    for name, _ok, detail in fails:
        print(f"  X {name} {detail}")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
