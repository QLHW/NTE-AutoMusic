"""读取音频标签（标题/歌手/专辑/时长），带磁盘缓存。

界面要像音乐播放器那样显示曲目信息，但歌单里存的只是路径。
这里用 mutagen 读 ID3 / Vorbis / FLAC 标签，读不到的用文件名兜底，
结果按 (路径, 大小, mtime) 缓存到 data/trackinfo.json，第二次启动秒开。
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from .paths import data_dir
from .playlist import pretty_name

log = logging.getLogger(__name__)

CACHE_FILE = "trackinfo.json"


def _fix_mojibake(text: str) -> str:
    """还原被当成 Latin-1 读进来的 GBK 标签。

    老一点的 mp3 里 ID3 标签常是 GBK，mutagen 按 latin-1 解出来就是
    “ÎªÐÂÉúÕñ³á¶øÉÏ” 这种乱码。这里检测到“拉丁扩展字符占比很高”时
    按 gbk 重新解一遍。
    """
    if not text:
        return text
    latin = sum(1 for ch in text if "\u0080" <= ch <= "\u00ff")
    if latin < 2 or latin * 3 < len(text):
        return text
    try:
        fixed = text.encode("latin-1", errors="ignore").decode("gbk", errors="ignore").strip()
    except Exception:
        return text
    if not fixed or "\ufffd" in fixed:
        return text
    return fixed


@dataclass
class TrackInfo:
    title: str = ""
    artist: str = ""
    album: str = ""
    duration: float = 0.0

    @property
    def display_title(self) -> str:
        return self.title or "未知歌曲"

    @property
    def display_artist(self) -> str:
        return self.artist or "未知歌手"

    @property
    def duration_text(self) -> str:
        if self.duration <= 0:
            return "--:--"
        m, s = divmod(int(self.duration), 60)
        return f"{m:02d}:{s:02d}"


def _fmt_seconds(sec: float) -> str:
    m, s = divmod(int(max(0.0, sec)), 60)
    return f"{m:02d}:{s:02d}"


def format_time(sec: float) -> str:
    return _fmt_seconds(sec)


def _cover_dir() -> Path:
    d = data_dir() / "covers"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save_cover(data: bytes, suffix: str) -> Path | None:
    """按内容哈希落盘，同一张图只存一次。"""
    import hashlib

    digest = hashlib.sha1(data).hexdigest()[:16]
    out = _cover_dir() / f"{digest}{suffix}"
    if out.exists() and out.stat().st_size > 0:
        return out
    try:
        out.write_bytes(data)
        return out
    except Exception:
        return None


def _extract_cover(path: Path) -> Path | None:
    """从 mp3/flac/m4a/ogg 里挖出内嵌封面。"""
    try:
        import mutagen

        f = mutagen.File(path)
        if f is None:
            return None
        tags = getattr(f, "tags", None)
        data: bytes | None = None
        mime = ""

        # ID3（mp3）：APIC 帧
        if tags is not None and hasattr(tags, "getall"):
            apics = tags.getall("APIC")
            if apics:
                data, mime = bytes(apics[0].data), getattr(apics[0], "mime", "")

        # FLAC：pictures
        if data is None and getattr(f, "pictures", None):
            pic = f.pictures[0]
            data, mime = bytes(pic.data), getattr(pic, "mime", "")

        # MP4/M4A：covr
        if data is None and tags is not None:
            try:
                covr = tags.get("covr")
                if covr:
                    data, mime = bytes(covr[0]), "image/jpeg"
            except Exception:
                pass

        # Ogg：base64 的 FLAC picture block
        if data is None and tags is not None:
            try:
                import base64

                from mutagen.flac import Picture

                raw = tags.get("metadata_block_picture")
                if raw:
                    pic = Picture(base64.b64decode(raw[0]))
                    data, mime = bytes(pic.data), getattr(pic, "mime", "")
            except Exception:
                pass

        if not data or len(data) < 128:
            return None
        suffix = ".png" if "png" in (mime or "").lower() or data[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg"
        return _save_cover(data, suffix)
    except Exception:
        log.debug("读取封面失败：%s", path, exc_info=True)
        return None


class TrackInfoCache:
    """线程安全、带磁盘缓存的标签读取器。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache: dict[str, dict] = {}
        self._path = data_dir() / CACHE_FILE
        self._dirty = False
        self._cover_lock = threading.RLock()
        self._cover_cache: dict[str, Path | None] = {}
        self._load()

    # ------------------------------------------------------------------ 封面
    def cover(self, path: Path) -> Path | None:
        """取歌曲内嵌的封面，解出来存到 data/covers 并返回文件路径；没有则 None。"""
        key = f"{path}|{self._signature(path)}"
        with self._cover_lock:
            cached = self._cover_cache.get(key)
        if cached is not None:
            return cached
        out = _extract_cover(Path(path))
        if out is not None:
            # 只缓存成功结果：失败可能只是文件一时被占用，下次还要能重试
            with self._cover_lock:
                self._cover_cache[key] = out
        return out

    # ------------------------------------------------------------------ 磁盘
    def _load(self) -> None:
        try:
            if self._path.exists():
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._cache = raw
        except Exception:
            self._cache = {}

    def save(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            try:
                self._path.write_text(json.dumps(self._cache, ensure_ascii=False), encoding="utf-8")
                self._dirty = False
            except Exception:
                log.debug("曲目缓存写入失败", exc_info=True)

    # ------------------------------------------------------------------ 读取
    def _key(self, path: Path) -> str:
        return str(path)

    def _signature(self, path: Path) -> str:
        try:
            st = path.stat()
            return f"{st.st_size}:{int(st.st_mtime)}"
        except OSError:
            return "0:0"

    def get(self, path: Path) -> TrackInfo:
        key = self._key(path)
        sig = self._signature(path)
        with self._lock:
            hit = self._cache.get(key)
        if hit and hit.get("sig") == sig:
            return TrackInfo(
                title=hit.get("title", ""),
                artist=hit.get("artist", ""),
                album=hit.get("album", ""),
                duration=float(hit.get("dur", 0.0)),
            )

        info = self.read(path)
        with self._lock:
            self._cache[key] = {
                "sig": sig,
                "title": info.title,
                "artist": info.artist,
                "album": info.album,
                "dur": round(info.duration, 2),
            }
            self._dirty = True
        return info

    @staticmethod
    def read(path: Path) -> TrackInfo:
        """真正去读标签；失败就退回文件名。"""
        info = TrackInfo(title=pretty_name(path))
        try:
            from mutagen import File as MutagenFile
        except Exception:
            return info

        try:
            audio = MutagenFile(str(path))
        except Exception:
            audio = None

        if audio is None:
            return info

        try:
            tags = getattr(audio, "tags", None) or {}

            def pick(*keys: str) -> str:
                for key in keys:
                    try:
                        value = tags.get(key)
                    except Exception:
                        value = None
                    if not value:
                        continue
                    if isinstance(value, list):
                        value = value[0] if value else ""
                    text = str(value).strip()
                    if text:
                        return text
                return ""

            # ID3（mp3/wav）用帧名，Vorbis（flac/ogg）用小写键
            info.title = _fix_mojibake(pick("TIT2", "title", "TITLE")) or info.title
            info.artist = _fix_mojibake(pick("TPE1", "artist", "ARTIST"))
            info.album = _fix_mojibake(pick("TALB", "album", "ALBUM"))
            length = getattr(getattr(audio, "info", None), "length", 0.0)
            info.duration = float(length or 0.0)
        except Exception:
            log.debug("读标签失败：%s", path, exc_info=True)
        return info

    def prime(self, paths: list[Path], progress=None) -> None:
        """后台预热：把整张歌单的标签读一遍。"""
        for i, p in enumerate(paths):
            self.get(p)
            if progress and i % 20 == 0:
                progress(i, len(paths))
        self.save()
