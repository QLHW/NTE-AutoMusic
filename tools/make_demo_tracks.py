"""生成带标签的示例音频，仅用于界面截图 / 演示，不参与打包。

运行：.venv\\Scripts\\python.exe tools\\make_demo_tracks.py [目录]
"""

from __future__ import annotations

import struct
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

DEMO = [
    ("城塞都市ヴァンセルド", "井内啓二", "スライム倒して300年、知らないうちにレベルMAXになってました", 88),
    ("急駿の冒険者", "井内啓二", "ダンジョンに出会いを求めるのは間違っているだろうか", 125),
    ("The Rabbit Foot", "井内啓二", "ダンジョンに出会いを求めるのは間違っているだろうか", 165),
    ("反転攻勢", "井内啓二", "ダンジョンに出会いを求めるのは間違っているだろうか", 154),
    ("ココロエ", "井内啓二", "ダンジョンに出会いを求めるのは間違っているだろうか", 157),
    ("Night Drive", "NTE Sound Team", "Neverness to Everness OST", 201),
    ("海特洛的夜", "NTE Sound Team", "Neverness to Everness OST", 233),
    ("A Secluded Path", "塞壬唱片-MSR", "Castalia", 246),
]


def make_silence(path: Path, seconds: int) -> None:
    rate = 44100
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        frames = int(rate * seconds)
        wf.writeframes(b"\x00\x00" * frames)


def tag(path: Path, title: str, artist: str, album: str) -> None:
    from mutagen.id3 import TALB, TIT2, TPE1
    from mutagen.wave import WAVE

    try:
        audio = WAVE(str(path))
        audio.add_tags()
        audio.tags.add(TIT2(encoding=3, text=title))
        audio.tags.add(TPE1(encoding=3, text=artist))
        audio.tags.add(TALB(encoding=3, text=album))
        audio.save()
    except Exception as exc:
        print("打标签失败", path.name, exc)


def main() -> int:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "Music"
    target.mkdir(parents=True, exist_ok=True)
    for i, (title, artist, album, sec) in enumerate(DEMO, 1):
        path = target / f"{i:02d} {title}.wav"
        make_silence(path, sec)
        tag(path, title, artist, album)
        print("created", path.name, f"{sec}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
