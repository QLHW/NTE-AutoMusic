"""给界面截图（文档用）。自己置顶窗口，再用自己的截屏后端抓。"""

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import psutil  # noqa: E402

from nte_music.app import App  # noqa: E402
from nte_music.capture import FrameSource  # noqa: E402
from nte_music.imgio import imwrite  # noqa: E402
from nte_music.winutil import enable_dpi_awareness, find_game_window  # noqa: E402

OUT_DIR = ROOT / "docs"


def main() -> int:
    enable_dpi_awareness()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    app = App()
    app.config["start_minimized"] = False
    root = app.ui.root
    root.attributes("-topmost", True)
    root.geometry("1120x820+120+20")
    root.deiconify()

    def grab(name: str) -> None:
        root.update_idletasks()
        time.sleep(0.35)
        proc = psutil.Process().name()
        win = find_game_window(proc, "车载音乐")
        if win is None:
            print("没找到自己的窗口")
            return
        src = FrameSource(lambda: win, "auto", 4)
        if not src.ensure():
            print("截屏失败：", src.last_error)
            return
        frame = None
        for _ in range(30):
            frame = src.grab()
            if frame is not None:
                break
            time.sleep(0.1)
        if frame is not None:
            imwrite(OUT_DIR / name, frame)
            print("saved", OUT_DIR / name, frame.shape)
        src.close()

    def step0() -> None:
        # 先开播，等它真的出声了再截图（否则抓到的是点击瞬间的空状态）
        app.ui.show_page("playlist")
        app.toggle_play()
        root.after(600, wait_playing)

    def wait_playing() -> None:
        if app.engine.player.state == "playing" or time.time() - started > 3.0:
            step1()
        else:
            root.after(200, wait_playing)

    def step1() -> None:
        app.ui.show_page("playlist")
        grab("ui-preview.png")
        root.after(300, step2)

    def step2() -> None:
        app.ui.show_page("detect")
        grab("ui-detect.png")
        root.after(300, step3)

    def step3() -> None:
        app.ui.show_page("settings")
        grab("ui-settings.png")
        root.after(300, step4)

    def step4() -> None:
        app.ui.show_page("train")
        grab("ui-train.png")
        root.after(300, step5)

    def step5() -> None:
        app.ui.show_page("keys")
        grab("ui-keys.png")
        root.after(300, app.quit_app)

    started = time.time()
    root.after(1200, step0)
    app.run()
    # 截图已完成：直接结束进程，避免残留的音频/托盘句柄让管道一直挂着
    import os

    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
