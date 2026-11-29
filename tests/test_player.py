"""播放器行为测试：暂停不能被误判成「放完了」。

对应 bug：某些 pygame 版本里暂停后 `get_busy()` 返回 False，
主循环会把它当成播放结束而去切下一首。
运行：.venv\\Scripts\\python.exe tests\\test_player.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from nte_music.player import MusicPlayer  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))


def pick_track() -> Path | None:
    for folder in (ROOT / "Music", Path(r"D:\CloudMusic\music")):
        if not folder.exists():
            continue
        for suffix in ("*.mp3", "*.flac", "*.ogg", "*.wav"):
            for p in sorted(folder.glob(suffix)):
                return p
    return None


def main() -> int:
    track = pick_track()
    if track is None:
        print("跳过：找不到测试音频")
        return 0

    ended = {"n": 0}
    player = MusicPlayer(volume=0.4, fade_in_sec=0.0, fade_out_sec=0.6)
    player.on_track_end = lambda: ended.__setitem__("n", ended["n"] + 1)
    player.start()
    try:
        check("开始播放", player.play_file(track), track.name)
        time.sleep(0.6)
        check("状态为 playing", player.state == "playing", player.state)

        player.pause()
        time.sleep(1.4)                      # 比主循环间隔长得多
        check("暂停后状态仍是 paused", player.state == "paused", player.state)
        check("暂停期间没有触发「播完」", ended["n"] == 0, f"触发 {ended['n']} 次")

        pos_before = player.position_sec()
        time.sleep(0.5)
        check("暂停时进度不动", abs(player.position_sec() - pos_before) < 0.3,
              f"{pos_before:.2f}s -> {player.position_sec():.2f}s")

        player.resume()
        time.sleep(0.5)
        check("恢复后状态 playing", player.state == "playing", player.state)

        player.seek(5.0)
        time.sleep(0.5)
        check("跳转生效", 4.0 <= player.position_sec() <= 7.0, f"{player.position_sec():.2f}s")

        player.fade_out_and_stop()
        deadline = time.time() + 3.0
        while player.state != "stopped" and time.time() < deadline:
            time.sleep(0.1)
        check("淡出后停止", player.state == "stopped", player.state)
        check("淡出不算「播完」", ended["n"] == 0, f"触发 {ended['n']} 次")
    finally:
        player.shutdown()

    fails = [r for r in RESULTS if not r[1]]
    print("\n" + "=" * 52)
    print(f"合计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(fails)}，失败 {len(fails)}")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
