"""生成程序图标 assets/app.ico / app.png。

优先用 assets/icon_source.png（软件图标原图）；没有就退回手绘的音符图标。
运行：.venv\\Scripts\\python.exe tools\\make_icon.py
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def rounded_mask(size: int, radius_ratio: float = 0.12):
    from PIL import Image, ImageDraw

    mask = Image.new("L", (size * 4, size * 4), 0)
    d = ImageDraw.Draw(mask)
    r = int(size * 4 * radius_ratio)
    d.rounded_rectangle([0, 0, size * 4 - 1, size * 4 - 1], radius=r, fill=255)
    return mask.resize((size, size), Image.LANCZOS)


def from_source(path: Path):
    from PIL import Image, ImageFilter

    img = Image.open(path).convert("RGBA")
    w, h = img.size
    side = min(w, h)
    img = img.crop(((w - side) // 2, (h - side) // 2, (w - side) // 2 + side, (h - side) // 2 + side))

    def at(size: int):
        out = img.resize((size, size), Image.LANCZOS)
        if size <= 64:
            out = out.filter(ImageFilter.UnsharpMask(radius=1.2, percent=110, threshold=2))
        out.putalpha(rounded_mask(size))
        return out

    return at(256), at


def hand_drawn(size: int = 256):
    from PIL import Image, ImageDraw

    s = size
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, s - 2, s - 2), fill=(236, 65, 65, 255))
    k = s / 64.0
    d.ellipse((18 * k, 38 * k, 32 * k, 50 * k), fill=(255, 255, 255, 255))
    d.rectangle((30 * k, 18 * k, 34 * k, 44 * k), fill=(255, 255, 255, 255))
    d.polygon([(34 * k, 18 * k), (46 * k, 22 * k), (46 * k, 29 * k), (34 * k, 25 * k)],
              fill=(255, 255, 255, 255))
    return img


def main() -> None:
    out_ico = ROOT / "assets" / "app.ico"
    out_png = ROOT / "assets" / "app.png"
    out_ico.parent.mkdir(parents=True, exist_ok=True)

    source = ROOT / "assets" / "icon_source.png"
    if source.exists():
        base, at = from_source(source)
        images = [at(w) for w, _ in SIZES]
        base.save(out_ico, format="ICO", sizes=SIZES, append_images=images[1:])
        base.save(out_png, format="PNG")
        print(f"icon <- {source.name} -> {out_ico}")
    else:
        base = hand_drawn(256)
        base.save(out_ico, format="ICO", sizes=SIZES)
        base.save(out_png, format="PNG")
        print(f"icon (hand drawn) -> {out_ico}")


if __name__ == "__main__":
    main()
