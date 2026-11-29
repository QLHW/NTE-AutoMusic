"""把界面里那些「用 Canvas 画的圆/三角」换成抗锯齿图片。

Tk 的 Canvas 不做抗锯齿，圆形和小三角在 100% 缩放下看着就是一圈毛边。
这里的做法是：用 PIL 在 4 倍尺寸上画，再用 LANCZOS 缩回去——边缘自然平滑，
而且图片会缓存，不会每次重绘都重新生成。
"""

from __future__ import annotations

import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageTk

log = logging.getLogger(__name__)

_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
)

_cache: dict[tuple, ImageTk.PhotoImage] = {}


def _font(size: int) -> ImageFont.FreeTypeFont:
    for path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _render(draw_fn, size: tuple[int, int], scale: int = 4) -> Image.Image:
    w, h = size
    big = Image.new("RGBA", (w * scale, h * scale), (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(big), scale)
    return big.resize((w, h), Image.LANCZOS)


def photo(key: tuple, draw_fn, size: tuple[int, int], scale: int = 4) -> ImageTk.PhotoImage:
    """按 key 缓存一张抗锯齿图片（必须已有 Tk root）。"""
    cached = _cache.get(key)
    if cached is not None:
        return cached
    img = _render(draw_fn, size, scale)
    tk_img = ImageTk.PhotoImage(img)
    _cache[key] = tk_img
    return tk_img


# ---------------------------------------------------------------- 具体图形
def logo(size: int, color: str, glyph: str = "") -> ImageTk.PhotoImage:
    """圆角方块 + 白色八分音符（音符用形状画，避免字体缺字形变成方块）。"""
    def draw(d: ImageDraw.ImageDraw, s: int) -> None:
        w = size * s
        d.rounded_rectangle([0, 0, w - 1, w - 1], radius=int(w * 0.30), fill=color)
        # 符头
        d.ellipse([w * 0.28, w * 0.58, w * 0.46, w * 0.73], fill="#ffffff")
        # 符干
        d.rectangle([w * 0.435, w * 0.27, w * 0.487, w * 0.66], fill="#ffffff")
        # 符尾
        d.polygon([(w * 0.477, w * 0.27), (w * 0.66, w * 0.35),
                   (w * 0.66, w * 0.47), (w * 0.477, w * 0.39)], fill="#ffffff")

    return photo(("logo", size, color, glyph), draw, (size, size))


def transport(kind: str, size: int, color: str) -> ImageTk.PhotoImage:
    def draw(d: ImageDraw.ImageDraw, s: int) -> None:
        w = size * s
        if kind == "prev":
            d.rectangle([w * 0.17, w * 0.28, w * 0.27, w * 0.72], fill=color)
            d.polygon([(w * 0.80, w * 0.28), (w * 0.80, w * 0.72), (w * 0.34, w * 0.50)], fill=color)
        else:
            d.rectangle([w * 0.73, w * 0.28, w * 0.83, w * 0.72], fill=color)
            d.polygon([(w * 0.20, w * 0.28), (w * 0.20, w * 0.72), (w * 0.66, w * 0.50)], fill=color)

    return photo(("transport", kind, size, color), draw, (size, size))


def play_button(size: int, playing: bool, accent: str, accent_dark: str,
                hover: bool = False) -> ImageTk.PhotoImage:
    def draw(d: ImageDraw.ImageDraw, s: int) -> None:
        w = size * s
        d.ellipse([0, 0, w - 1, w - 1], fill=accent_dark if hover else accent)
        if playing:
            r = int(w * 0.022)
            d.rounded_rectangle([w * 0.355, w * 0.325, w * 0.435, w * 0.675], radius=r, fill="#ffffff")
            d.rounded_rectangle([w * 0.565, w * 0.325, w * 0.645, w * 0.675], radius=r, fill="#ffffff")
        else:
            d.polygon([(w * 0.405, w * 0.305), (w * 0.405, w * 0.695), (w * 0.725, w * 0.50)],
                      fill="#ffffff")

    return photo(("play", size, playing, accent, accent_dark, hover), draw, (size, size))


def disc(size: int, playing: bool, accent: str, bg: str = "#ffffff") -> ImageTk.PhotoImage:
    def draw(d: ImageDraw.ImageDraw, s: int) -> None:
        w = size * s
        d.ellipse([0, 0, w - 1, w - 1], fill="#242424")
        d.ellipse([w * 0.09, w * 0.09, w * 0.91, w * 0.91], fill="#1b1b1b")
        # 唱片反光
        d.arc([w * 0.14, w * 0.14, w * 0.86, w * 0.86], start=200, end=260,
              fill="#3a3a3a", width=max(1, int(w * 0.05)))
        d.ellipse([w * 0.33, w * 0.33, w * 0.67, w * 0.67], fill=accent if playing else "#7d7d7d")
        d.ellipse([w * 0.445, w * 0.445, w * 0.555, w * 0.555], fill=bg)

    return photo(("disc", size, playing, accent, bg), draw, (size, size))


def volume(size: tuple[int, int], level: float, muted_color: str, normal_color: str) -> ImageTk.PhotoImage:
    w, h = size
    color = muted_color if level <= 0.001 else normal_color
    muted = level <= 0.001

    def draw(d: ImageDraw.ImageDraw, s: int) -> None:
        W, H = w * s, h * s
        d.polygon([(W * 0.10, H * 0.36), (W * 0.26, H * 0.36), (W * 0.50, H * 0.16),
                   (W * 0.50, H * 0.84), (W * 0.26, H * 0.64), (W * 0.10, H * 0.64)],
                  fill=color)
        lw = max(1, int(W * 0.09))
        if muted:
            d.line([(W * 0.62, H * 0.34), (W * 0.90, H * 0.66)], fill=color, width=lw)
            d.line([(W * 0.90, H * 0.34), (W * 0.62, H * 0.66)], fill=color, width=lw)
        else:
            d.arc([W * 0.48, H * 0.24, W * 0.84, H * 0.76], start=-58, end=58,
                  fill=color, width=lw)

    return photo(("volume", w, h, round(level, 3), muted_color, normal_color), draw, (w, h))


def dot(size: int, color: str) -> ImageTk.PhotoImage:
    def draw(d: ImageDraw.ImageDraw, s: int) -> None:
        w = size * s
        d.ellipse([0, 0, w - 1, w - 1], fill=color)

    return photo(("dot", size, color), draw, (size, size))


def thumb(size: int, color: str, ring: str = "#ffffff") -> ImageTk.PhotoImage:
    def draw(d: ImageDraw.ImageDraw, s: int) -> None:
        w = size * s
        d.ellipse([0, 0, w - 1, w - 1], fill=ring)
        inset = max(1, int(w * 0.14))
        d.ellipse([inset, inset, w - 1 - inset, w - 1 - inset], fill=color)

    return photo(("thumb", size, color, ring), draw, (size, size))


def app_logo(size: int = 28) -> ImageTk.PhotoImage:
    """顶栏 logo：直接用程序图标 assets/app.png（找不到才退回手绘音符）。"""
    key = ("applogo", size)
    cached = _cache.get(key)
    if cached is not None:
        return cached

    path = None
    try:
        from .paths import app_root, bundled_dir

        for base in (bundled_dir(), app_root()):
            for rel in ("assets/app.png", "app.png"):
                p = base / rel
                if p.exists():
                    path = p
                    break
            if path is not None:
                break
    except Exception:
        path = None

    if path is None:
        return logo(size, "#ec4141")

    big = size * 4
    img = Image.open(path).convert("RGBA").resize((big, big), Image.LANCZOS)
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, big - 1, big - 1], radius=int(big * 0.22), fill=255
    )
    img.putalpha(mask)
    tk_img = ImageTk.PhotoImage(img.resize((size, size), Image.LANCZOS))
    _cache[key] = tk_img
    return tk_img


def cover_image(path, size: int, fallback_accent: str, bg: str = "#ffffff") -> ImageTk.PhotoImage:
    """圆形专辑封面：中心裁方 + 圆形遮罩 + 一圈浅色描边。读不到就退回黑胶盘。"""
    try:
        key = ("cover", str(path), size)
    except Exception:
        return disc(size, False, fallback_accent, bg)
    cached = _cache.get(key)
    if cached is not None:
        return cached

    try:
        src = Image.open(path).convert("RGB")
        w, h = src.size
        side = min(w, h)
        src = src.crop(((w - side) // 2, (h - side) // 2, (w - side) // 2 + side, (h - side) // 2 + side))
        big = size * 4
        src = src.resize((big, big), Image.LANCZOS).convert("RGBA")
        img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        mask = Image.new("L", (big, big), 0)
        ImageDraw.Draw(mask).ellipse([0, 0, big - 1, big - 1], fill=255)
        img.paste(src, (0, 0), mask)
        # 外圈描边
        ring = ImageDraw.Draw(img)
        lw = max(1, int(big * 0.03))
        ring.ellipse([0, 0, big - 1, big - 1], outline=(255, 255, 255, 210), width=lw)
        tk_img = ImageTk.PhotoImage(img.resize((size, size), Image.LANCZOS))
    except Exception:
        return disc(size, False, fallback_accent, bg)

    _cache[key] = tk_img
    return tk_img


def heart(size: int, filled: bool, color: str, outline: str) -> ImageTk.PhotoImage:
    """心形图标：已收藏实心红，未收藏空心灰。

    先画一个纯白的心形遮罩，再按需要取「实心」或「边缘」——空心版如果直接画
    两个圆环加三角，接缝会很脏，用遮罩相减得到的轮廓才干净。
    """
    def draw(d: ImageDraw.ImageDraw, s: int) -> None:  # 占位，实际不用
        pass

    key = ("heart2", size, filled, color, outline)
    cached = _cache.get(key)
    if cached is not None:
        return cached

    big = size * 4
    mask = Image.new("L", (big, big), 0)
    dm = ImageDraw.Draw(mask)
    r = big * 0.245
    cx1, cx2 = big * 0.305, big * 0.695
    cy = big * 0.335
    dm.ellipse([cx1 - r, cy - r, cx1 + r, cy + r], fill=255)
    dm.ellipse([cx2 - r, cy - r, cx2 + r, cy + r], fill=255)
    dm.polygon([(big * 0.075, cy + r * 0.15), (big * 0.925, cy + r * 0.15), (big * 0.5, big * 0.955)],
               fill=255)

    ink = color if filled else outline
    if filled:
        layer = mask
    else:
        from PIL import ImageChops, ImageFilter

        inner = mask.filter(ImageFilter.MinFilter(max(3, int(big * 0.16) | 1)))
        layer = ImageChops.subtract(mask, inner)

    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    img.paste(Image.new("RGBA", (big, big), ink), (0, 0), layer)
    tk_img = ImageTk.PhotoImage(img.resize((size, size), Image.LANCZOS))
    _cache[key] = tk_img
    return tk_img


def window_icon_path() -> Path | None:
    from .paths import bundled_dir

    for name in ("app.ico", "assets/app.ico"):
        p = bundled_dir() / name
        if p.exists():
            return p
    return None
