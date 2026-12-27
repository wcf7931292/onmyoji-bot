# -*- coding: utf-8 -*-
"""可视化模板采集工具：截取当前游戏画面，框选一块 UI 存成模板。

用法:
    python tools/template_tool.py                 # 图形界面
    python tools/template_tool.py --box 1042,556,1190,692 --name btn_challenge
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from PIL import Image  # noqa: E402
import wincap as W  # noqa: E402
import vision as V  # noqa: E402

TPL_DIR = os.path.join(HERE, "templates")


def ensure_dir() -> None:
    os.makedirs(TPL_DIR, exist_ok=True)


def save_template(img: Image.Image, box, name: str) -> str:
    ensure_dir()
    import re
    if not re.fullmatch(r"(?:digits/)?[A-Za-z0-9_]+", name):
        raise ValueError("模板名只能含英文、数字和下划线，可使用 digits/ 子目录")
    os.makedirs(os.path.join(TPL_DIR, "digits"), exist_ok=True)
    crop = img.crop(box)
    path = os.path.join(TPL_DIR, f"{name}.png")
    crop.save(path)
    roi = [box[0], box[1], box[2] - box[0], box[3] - box[1]]
    print(f"已保存 {path}  尺寸={crop.size}")
    print("配置片段（粘贴进 configs/*.json 的 templates 里）:")
    print(json.dumps({"name": name, "path": f"templates/{name}.png",
                      "threshold": 0.85, "roi": roi}, ensure_ascii=False))
    return path


class Tool:
    def __init__(self) -> None:
        import tkinter as tk
        from PIL import ImageTk
        self.tk = tk
        self.ImageTk = ImageTk
        self.img: Image.Image | None = None
        self.scale = 1.0
        self.start = None
        self.rect_id = None
        self.box = None

        self.root = tk.Tk()
        self.root.title("阴阳师模板采集器")
        self.root.configure(bg="#1e1e1e")
        self.root.attributes("-topmost", True)

        bar = tk.Frame(self.root, bg="#1e1e1e")
        bar.pack(fill="x", padx=6, pady=4)
        tk.Label(bar, text="模板名:", bg="#1e1e1e", fg="#ddd").pack(side="left")
        self.name_var = tk.StringVar(value="new_template")
        tk.Entry(bar, textvariable=self.name_var, width=22,
                 bg="#2b2b2b", fg="#eee", insertbackground="#eee").pack(side="left", padx=4)
        tk.Button(bar, text="重新截图", command=self.reload).pack(side="left", padx=4)
        tk.Button(bar, text="保存选区", command=self.save).pack(side="left", padx=4)
        tk.Button(bar, text="退出", command=self.root.destroy).pack(side="right", padx=4)

        self.canvas = tk.Canvas(self.root, bg="#000", cursor="crosshair",
                                highlightthickness=0)
        self.canvas.pack(padx=6, pady=4)
        self.status = tk.Label(self.root, text="在画面上拖拽框选要识别的 UI（如按钮/文字）",
                               bg="#1e1e1e", fg="#8f8", anchor="w")
        self.status.pack(fill="x", padx=6, pady=(0, 6))

        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.reload()

    # ------------------------------------------------------------ 事件
    def reload(self) -> None:
        try:
            win, img = W.grab_game_client()
        except Exception as e:
            self.status.config(text=f"截图失败：{e}  先启动游戏再点「重新截图」")
            return
        self.img = img
        max_w, max_h = 1500, 820
        self.scale = min(1.0, max_w / img.width, max_h / img.height)
        disp = img.resize((int(img.width * self.scale), int(img.height * self.scale)),
                          Image.LANCZOS)
        self.photo = self.ImageTk.PhotoImage(disp)
        self.canvas.config(width=disp.width, height=disp.height)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)
        self.rect_id = None
        self.box = None
        self.status.config(text=f"客户区 {img.width}x{img.height}  "
                                f"显示缩放 {self.scale:.2f}  —  拖拽框选")

    def _to_img(self, x: int, y: int) -> tuple[int, int]:
        return int(round(x / self.scale)), int(round(y / self.scale))

    def on_press(self, e) -> None:
        self.start = (e.x, e.y)
        if self.rect_id:
            self.canvas.delete(self.rect_id)
        self.rect_id = self.canvas.create_rectangle(e.x, e.y, e.x, e.y,
                                                    outline="#ff3b3b", width=2)

    def on_drag(self, e) -> None:
        if self.start and self.rect_id:
            self.canvas.coords(self.rect_id, self.start[0], self.start[1], e.x, e.y)

    def on_release(self, e) -> None:
        if not self.start:
            return
        x0, y0 = self._to_img(min(self.start[0], e.x), min(self.start[1], e.y))
        x1, y1 = self._to_img(max(self.start[0], e.x), max(self.start[1], e.y))
        if x1 - x0 < 4 or y1 - y0 < 4:
            self.status.config(text="选区太小，重新拖拽")
            return
        self.box = (x0, y0, x1, y1)
        self.status.config(text=f"选区 {self.box}  尺寸 {x1 - x0}x{y1 - y0}  "
                                f"—  填好模板名后点「保存选区」")

    def save(self) -> None:
        if not self.img or not self.box:
            self.status.config(text="先拖拽框选一块区域")
            return
        name = self.name_var.get().strip() or "new_template"
        path = save_template(self.img, self.box, name)
        # 立即回测一次
        m = V.Matcher(TPL_DIR)
        m.load("t", f"{name}.png", threshold=0.5)
        g = V.to_gray(self.img)
        sub = self.img.crop(self.box)
        s = m.score_only(sub, "t", gray=V.to_gray(sub))
        self.status.config(text=f"已保存 {os.path.basename(path)}   自检分数 {s:.3f}  "
                                f"→ 控制台已打印 JSON 片段")

    def run(self) -> None:
        self.root.mainloop()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--box", help="x0,y0,x1,y1 命令行裁剪")
    ap.add_argument("--name", default="new_template")
    ap.add_argument("--selftest", action="store_true", help="只验证窗口能构建")
    a = ap.parse_args()

    if a.box:
        box = tuple(int(v) for v in a.box.split(","))
        if len(box) != 4:
            print("--box 需要 4 个数字")
            return 2
        _, img = W.grab_game_client()
        save_template(img, box, a.name)
        return 0

    tool = Tool()
    if a.selftest:
        tool.root.update()
        print("selftest ok: 窗口构建成功")
        tool.root.destroy()
        return 0
    tool.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
