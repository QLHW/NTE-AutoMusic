"""歌词：同名 .lrc 优先，其次读取歌曲内嵌歌词（ID3 USLT / SYLT）。

支持三种格式：
  * 标准 LRC          [00:13.099]Birds are born with no shackles
  * 网易云 JSON 行     {"t":0,"c":[{"tx":"作词: "},{"tx":"黑金雨"}]}
  * 纯文本（内嵌 USLT）没有时间轴，只能整段显示
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_ENCODINGS = ("utf-8-sig", "utf-8", "gbk", "utf-16", "latin-1")


@dataclass
class LyricLine:
    time: float | None      # 秒；None 表示没有时间轴
    text: str


def _read_text(path: Path) -> str:
    for enc in _ENCODINGS:
        try:
            return path.read_text(encoding=enc)
        except (UnicodeDecodeError, LookupError):
            continue
        except OSError:
            return ""
    return ""


def _parse_lrc_text(raw: str) -> list[LyricLine]:
    lines: list[LyricLine] = []
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        # 网易云 JSON：{"t": 毫秒, "c": [{"tx": "..."}]}
        if line.startswith("{"):
            try:
                obj = json.loads(line)
                text = "".join(str(part.get("tx", "")) for part in obj.get("c") or [])
                if text.strip():
                    lines.append(LyricLine(float(obj.get("t", 0)) / 1000.0, text.strip()))
                continue
            except Exception:
                pass

        stamps = list(_TAG_RE.finditer(line))
        if not stamps:
            continue
        text = line[stamps[-1].end():].strip()
        if not text:
            continue
        for m in stamps:
            minutes, seconds, frac = m.group(1), m.group(2), m.group(3) or "0"
            ms = int(frac.ljust(3, "0")[:3])
            lines.append(LyricLine(int(minutes) * 60 + int(seconds) + ms / 1000.0, text))

    lines.sort(key=lambda x: (x.time if x.time is not None else 0.0))
    # 去掉紧挨着的重复行（有些 lrc 会重复最后一句）
    out: list[LyricLine] = []
    for item in lines:
        if out and out[-1].time == item.time and out[-1].text == item.text:
            continue
        out.append(item)
    return out


def _from_sidecar(path: Path) -> list[LyricLine]:
    for suffix in (".lrc", ".LRC", ".txt"):
        candidate = path.with_suffix(suffix)
        if candidate.exists():
            parsed = _parse_lrc_text(_read_text(candidate))
            if parsed:
                return parsed
    return []


def _from_tags(path: Path) -> list[LyricLine]:
    try:
        import mutagen

        f = mutagen.File(path)
        if f is None:
            return []
        tags = getattr(f, "tags", None)
        if tags is None:
            return []

        # 带时间轴的 SYLT
        for key in tags.keys():
            if str(key).startswith("SYLT"):
                frame = tags.get(key)
                entries = getattr(frame, "text", None)
                if entries:
                    out: list[LyricLine] = []
                    for item in entries:
                        try:
                            text, ms = item[0], item[1]
                        except Exception:
                            continue
                        out.append(LyricLine(float(ms) / 1000.0, str(text).strip()))
                    out.sort(key=lambda x: x.time if x.time is not None else 0.0)
                    if out:
                        return out

        # 纯文本 USLT（没有时间轴）
        for key in tags.keys():
            if str(key).startswith("USLT"):
                frame = tags.get(key)
                text = getattr(frame, "text", "")
                if isinstance(text, str) and text.strip():
                    parsed = _parse_lrc_text(text)
                    if parsed:
                        return parsed
                    return [LyricLine(None, ln.strip()) for ln in text.splitlines() if ln.strip()]
    except Exception:
        log.debug("读取内嵌歌词失败：%s", path, exc_info=True)
    return []


def load(path: Path) -> tuple[list[LyricLine], str]:
    """返回 (歌词行, 来源说明)。来源用于界面上提示「歌词来自 .lrc / 内嵌」。"""
    try:
        path = Path(path)
    except Exception:
        return [], ""
    sidecar = _from_sidecar(path)
    if sidecar:
        return sidecar, "同名 .lrc"
    embedded = _from_tags(path)
    if embedded:
        return embedded, "内嵌歌词"
    return [], ""
