"""GUI 冒烟测试：后台跑 6 秒，检查有没有异常。

顺带跑一遍「训练页合成模板」的调用链（之前这里因为把配置 dict 当对象用崩过）。
"""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from nte_music.app import App  # noqa: E402
from nte_music.imgio import imwrite  # noqa: E402


_BACKUP: dict = {}


def _synth_check(app) -> None:
    from nte_music.paths import config_path, templates_dir

    cfg_file = config_path()
    _BACKUP["file"] = cfg_file
    _BACKUP["cfg"] = cfg_file.read_bytes() if cfg_file.exists() else None
    tpl_dir = templates_dir()
    _BACKUP["dir"] = tpl_dir
    _BACKUP["tpl"] = {p.name for p in tpl_dir.glob("hints*.png")}

    tmp = Path(tempfile.mkdtemp())
    for i in range(6):
        img = np.random.default_rng(i).integers(0, 70, (720, 1280, 3), dtype=np.uint8)
        x0, y0 = int(0.898 * 1280), int(0.489 * 720)
        for r in range(5):
            cv2.putText(img, f"ROW{r}", (x0 + 6, y0 + 22 + r * 27),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (235, 235, 235), 1)
        imwrite(tmp / f"s{i}.jpg", img)

    real_store = app.training_store
    app.training_store = type("FakeStore", (), {
        "root": tmp,
        "list": lambda self, label=None: sorted(tmp.glob("*.jpg")),
        "counts": lambda self: {"in_car": 6, "out_car": 0},
        "save_frame": lambda self, f, l: None,
        "clear": lambda self: None,
    })()
    real_preview = app.ui.show_template_preview
    app.ui.show_template_preview = lambda img, name, cb: cb()

    # 合成完会弹「已替换」提示框，自动化里必须屏蔽，否则 mainloop 被模态框卡住
    import nte_music.ui as ui_mod

    real_showinfo = ui_mod.messagebox.showinfo
    real_showerror = ui_mod.messagebox.showerror
    ui_mod.messagebox.showinfo = lambda *a, **k: None
    ui_mod.messagebox.showerror = lambda *a, **k: None
    try:
        app.synthesize_template("hints", append=False)
        app.synthesize_template("hints", append=True)
        print("synth check ok")
    finally:
        ui_mod.messagebox.showinfo = real_showinfo
        ui_mod.messagebox.showerror = real_showerror
        app.ui.show_template_preview = real_preview
        app.training_store = real_store


def _restore() -> None:
    """把测试期间写出的配置/模板还原（要等 Tk 退出后再做，否则会被 config.save 覆盖）。"""
    try:
        tpl_dir = _BACKUP.get("dir")
        before = _BACKUP.get("tpl") or set()
        if tpl_dir is not None:
            for p in tpl_dir.glob("hints*.png"):
                if p.name not in before:
                    p.unlink(missing_ok=True)
        cfg_file = _BACKUP.get("file")
        backup = _BACKUP.get("cfg")
        if cfg_file is not None:
            if backup is not None:
                cfg_file.write_bytes(backup)
            else:
                cfg_file.unlink(missing_ok=True)
    except Exception:
        pass


def _tray_check(app) -> None:
    """托盘自检不能抛异常（曾经因为忘了定义 tray 变量而报 NameError）。"""
    ok, detail = app.check_tray()
    assert isinstance(ok, bool), f"check_tray 应返回 bool，实际 {type(ok)}"
    assert isinstance(detail, str) and detail, "check_tray 应返回说明文字"
    assert "权限" in detail, f"说明里应包含权限信息：{detail[:80]}"
    print(f"tray check ok（visible={ok}）")

    # 走一遍界面按钮的回调（弹窗已在文件头被 mock，不会卡住）
    try:
        app.ui._on_tray_check()
        print("tray dialog ok")
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(f"托盘自检按钮回调抛异常：{exc}") from exc


def main() -> int:
    app = App()
    app.config["start_minimized"] = False
    try:
        _synth_check(app)
        _tray_check(app)
    finally:
        app.ui.root.after(4000, app.quit_app)
        app.run()
    _restore()
    print("ui smoke done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

