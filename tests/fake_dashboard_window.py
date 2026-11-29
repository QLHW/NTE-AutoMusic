"""自测用假游戏窗口：画一个像样的“车速仪表盘”。

用法：
    python fake_dashboard_window.py dash    # 带仪表盘
    python fake_dashboard_window.py blank   # 干净的场景（模拟下车）
"""

import sys
import tkinter as tk

TITLE = "NTE AutoMusic Selftest"
W, H = 960, 600
GAUGE = (600, 330, 930, 580)  # 仪表盘外框


def draw_scene(canvas: tk.Canvas) -> None:
    # 背景：模拟游戏画面（有噪声的颜色块，避免模板匹配靠纯色蒙对）
    for i in range(0, W, 60):
        for j in range(0, H, 60):
            shade = 20 + ((i * 7 + j * 13) % 40)
            canvas.create_rectangle(i, j, i + 60, j + 60, fill=f"#{shade:02x}{shade + 8:02x}{shade + 16:02x}", width=0)
    canvas.create_rectangle(0, 0, W, 60, fill="#0d1017", width=0)


def draw_dashboard(canvas: tk.Canvas) -> None:
    x0, y0, x1, y1 = GAUGE
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    r = min(x1 - x0, y1 - y0) / 2 - 8

    canvas.create_oval(x0, y0, x1, y1, fill="#0b1220", outline="#5ac8ff", width=4, tags="gauge")
    canvas.create_oval(cx - r * 0.86, cy - r * 0.86, cx + r * 0.86, cy + r * 0.86, outline="#22304a", width=2, tags="gauge")

    # 刻度
    import math

    for i in range(0, 11):
        ang = math.radians(210 + i * 24)
        sx, sy = cx + math.cos(ang) * r * 0.7, cy + math.sin(ang) * r * 0.7
        ex, ey = cx + math.cos(ang) * r * 0.84, cy + math.sin(ang) * r * 0.84
        canvas.create_line(sx, sy, ex, ey, fill="#7fd8ff", width=3, tags="gauge")

    # 指针
    ang = math.radians(210 + 6.5 * 24)
    canvas.create_line(cx, cy, cx + math.cos(ang) * r * 0.62, cy + math.sin(ang) * r * 0.62,
                       fill="#ff6b6b", width=5, tags="gauge")
    canvas.create_oval(cx - 6, cy - 6, cx + 6, cy + 6, fill="#ff6b6b", outline="", tags="gauge")

    # 数字时速
    canvas.create_text(cx, cy + r * 0.55, text="88", fill="#ffffff", font=("Consolas", 34, "bold"), tags="gauge")
    canvas.create_text(cx, cy + r * 0.78, text="km/h", fill="#7fd8ff", font=("Consolas", 12), tags="gauge")


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "dash"
    root = tk.Tk()
    root.title(TITLE)
    root.geometry(f"{W}x{H}+60+60")
    root.resizable(False, False)
    canvas = tk.Canvas(root, width=W, height=H, highlightthickness=0, bg="#05070c")
    canvas.pack()
    draw_scene(canvas)
    if mode == "dash":
        draw_dashboard(canvas)
    root.attributes("-topmost", True)
    root.after(200, lambda: root.focus_force())
    root.mainloop()


if __name__ == "__main__":
    main()
