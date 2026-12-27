# -*- coding: utf-8 -*-
"""阴阳师自动代操 —— 图形控制面板。

启动: 双击 启动.bat   或   python gui.py
"""
from __future__ import annotations

import os
import queue
import json
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

import tkinter as tk                        # noqa: E402
from tkinter import ttk, messagebox         # noqa: E402

from PIL import Image, ImageTk              # noqa: E402

from diagnostics import Probes, diagnose
from runtime import limits
from bot import Bot                         # noqa: E402

# ------------------------------------------------------------------ 外观
BG, BG2, BG3 = "#191b1f", "#22252a", "#2c3038"
FG, SUB = "#e6e8ea", "#9096a0"
BLUE, GREEN, AMBER, RED = "#4da3ff", "#3fb950", "#d29922", "#f85149"
FONT = ("Microsoft YaHei UI", 9)
FONT_B = ("Microsoft YaHei UI", 9, "bold")
FONT_T = ("Microsoft YaHei UI", 12, "bold")
FONT_S = ("Microsoft YaHei UI", 8)
FONT_MONO = ("Consolas", 9)

PREVIEW_W = 430
PREVIEW_H = 242

CONFIG_DIR = os.path.join(HERE, "configs")
TEAM_LABEL = "双开御魂副本"
CYCLE_LABEL = "大循环：刷探索28+结界突破"


def fmt_hms(sec: float) -> str:
    sec = int(max(0, sec))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def console_python() -> str:
    """找一个有控制台的解释器，用来开子窗口程序。"""
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        alt = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(alt):
            return alt
    return exe


CLIENTS = {"桌面版": "desktop", "MuMu 安卓": "mumu"}
LOGDIR = Path(HERE) / "logs"


def initial_client():
    import wincap as W
    forced = os.getenv("ONMYOJI_CLIENT", "").lower()
    if forced in CLIENTS.values():
        return forced
    try:
        last = (LOGDIR / "gui_client.txt").read_text(encoding="utf8").strip()
    except OSError:
        last = ""
    available = []
    try:
        for mode in CLIENTS.values():
            os.environ["ONMYOJI_CLIENT"] = mode
            if W.game_windows():
                available.append(mode)
    except OSError:
        available = []
    finally:
        os.environ.pop("ONMYOJI_CLIENT", None)
    if len(available) == 1:
        return available[0]
    return last if last in CLIENTS.values() else "desktop"


def build_task(config, rounds, minutes, dry_run, on_event):
    """按钮只读取一次参数，三种模式使用相同的上限和试运行开关。"""
    n, minutes = limits(rounds, minutes)
    directory = Path(HERE) / "logs"
    directory.mkdir(exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    options = dict(max_minutes=minutes, dry_run=dry_run, on_event=on_event)
    if config == "__team__":
        from run_team import Team
        return Team(max_runs=n, prefix="gui", **options), {}
    if config == "__cycle__":
        from run_cycle import Cycle
        return Cycle(log_file=directory / f"gui_cycle_{ts}.log", **options), {"max_cycles": n}
    return Bot(os.path.join(CONFIG_DIR, config), max_runs=n,
               log_file=directory / f"gui_{ts}.log", **options), {}


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.client_var = tk.StringVar()
        self.generation = 0
        self._select_client(initial_client())
        try:
            self.iconbitmap(os.path.join(HERE, "yys_icon.ico"))
        except tk.TclError:
            pass
        self.geometry("1010x790+40+40")   # 左上角，避开游戏窗口
        self.minsize(940, 740)
        self.configure(bg=BG)

        self.q: queue.Queue = queue.Queue()
        self.task = None
        self.worker = None
        self._preview_busy = False
        self._shown_frame = None
        self._tick = 0
        self.state_match = None
        self.round_started_at = 0.0
        self._last_runs = 0
        self._closing = False

        self._setup_style()
        self._build_header()
        self._build_log()      # 先占住底部，避免把右侧面板挤出去
        self._build_body()
        self._restore_settings()

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(60, self._drain)
        self.after(250, self._preview_tick)
        self.after(500, self._clock_tick)

    # -------------------------------------------------------------- 样式
    def _setup_style(self) -> None:
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(".", background=BG, foreground=FG, font=FONT)
        st.configure("TFrame", background=BG)
        st.configure("TLabel", background=BG, foreground=FG)
        st.configure("TEntry", fieldbackground=BG3, foreground=FG,
                     insertcolor=FG, bordercolor=BG3, lightcolor=BG3, darkcolor=BG3)
        st.configure("TCombobox", fieldbackground=BG3, background=BG3,
                     foreground=FG, arrowcolor=FG, bordercolor=BG3)
        st.map("TCombobox", fieldbackground=[("readonly", BG3)],
               foreground=[("readonly", FG)])
        st.configure("TCheckbutton", background=BG, foreground=FG)
        st.map("TCheckbutton", background=[("active", BG)])
        self.option_add("*TCombobox*Listbox.background", BG3)
        self.option_add("*TCombobox*Listbox.foreground", FG)

    def _btn(self, parent, text, cmd, bg=BG3, fg=FG, width=11, font=FONT_B):
        b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg,
                      activebackground=bg, activeforeground=fg,
                      relief="flat", bd=0, width=width, font=font,
                      cursor="hand2", highlightthickness=0, pady=6)

        def on_enter(_e, w=b, c=bg):
            if str(w["state"]) != "disabled":
                w.config(bg=self._lighten(c))

        def on_leave(_e, w=b, c=bg):
            if str(w["state"]) != "disabled":
                w.config(bg=c)

        b.bind("<Enter>", on_enter)
        b.bind("<Leave>", on_leave)
        return b

    @staticmethod
    def _lighten(color: str) -> str:
        try:
            r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
            r, g, b = min(255, r + 22), min(255, g + 22), min(255, b + 22)
            return f"#{r:02x}{g:02x}{b:02x}"
        except Exception:
            return color

    # -------------------------------------------------------------- 顶部
    def _build_header(self) -> None:
        h = tk.Frame(self, bg=BG2, height=58)
        h.pack(fill="x")
        h.pack_propagate(False)

        tk.Label(h, text="阴阳师 自动代操", bg=BG2, fg=FG,
                 font=FONT_T).pack(side="left", padx=(16, 10))
        tk.Label(h, text="客户端", bg=BG2, fg=SUB, font=FONT_S).pack(side="left", padx=6)
        self.client_box = ttk.Combobox(h, textvariable=self.client_var, values=list(CLIENTS),
                                       state="readonly", width=12, font=FONT)
        self.client_box.pack(side="left")
        self.client_box.bind("<<ComboboxSelected>>", self._switch_client)

        self.badge = tk.Label(h, text="  就绪  ", bg=BG3, fg=SUB, font=FONT_B)
        self.badge.pack(side="right", padx=16)
        self.win_label = tk.Label(h, text="", bg=BG2, fg=SUB, font=FONT_S)
        self.win_label.pack(side="right", padx=8)
        tk.Label(h, text="F8 暂停 / F9 停止", bg=BG2, fg="#6b7280",
                 font=FONT_S).pack(side="right", padx=(0, 6))

    # -------------------------------------------------------------- 主体
    def _build_body(self) -> None:
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=14, pady=(10, 0))

        # ---- 左：预览 + 当前识别 ----
        left = tk.Frame(body, bg=BG)
        left.pack(side="left", fill="both", expand=True)

        cap = tk.Frame(left, bg=BG2, bd=0)
        cap.pack(fill="x")
        self.canvas = tk.Canvas(cap, width=PREVIEW_W, height=PREVIEW_H,
                                bg="#0e0f11", highlightthickness=0)
        self.canvas.pack(padx=2, pady=2)

        info = tk.Frame(left, bg=BG2)
        info.pack(fill="x", pady=(6, 0))
        self.state_label = tk.Label(info, text="等待开始…", bg=BG2, fg=SUB,
                                    font=FONT_B, anchor="w")
        self.state_label.pack(fill="x", padx=8, pady=(6, 0))
        self.score_label = tk.Label(info, text="", bg=BG2, fg=SUB,
                                    font=FONT_S, anchor="w")
        self.score_label.pack(fill="x", padx=8, pady=(0, 6))

        # ---- 统计卡 ----
        cards = tk.Frame(left, bg=BG)
        cards.pack(fill="x", pady=(10, 0))
        self.stat_vars = {}
        self.stat_titles = {}
        for key, title in (("runs", "已开打"), ("runs_done", "已完成"),
                           ("clicks", "点击次数"), ("elapsed", "运行时长")):
            card = tk.Frame(cards, bg=BG2)
            card.pack(side="left", fill="both", expand=True, padx=(0, 8))
            title_lb = tk.Label(card, text=title, bg=BG2, fg=SUB, font=FONT_S)
            title_lb.pack(anchor="w", padx=10, pady=(8, 0))
            self.stat_titles[key] = title_lb
            var = tk.StringVar(value="0")
            tk.Label(card, textvariable=var, bg=BG2, fg=FG,
                     font=("Microsoft YaHei UI", 16, "bold")).pack(anchor="w",
                                                                   padx=10, pady=(0, 8))
            self.stat_vars[key] = var

        # ---- 右：控制面板 ----
        right = tk.Frame(body, bg=BG2)
        right.pack(side="right", fill="y", padx=(14, 0))

        pad = tk.Frame(right, bg=BG2)
        pad.pack(fill="both", expand=True, padx=14, pady=12)

        tk.Label(pad, text="战斗配置", bg=BG2, fg=SUB,
                 font=FONT_S).pack(anchor="w")
        self.cfg_var = tk.StringVar(value="yuhun.json")
        self.cfg_box = ttk.Combobox(pad, textvariable=self.cfg_var,
                                    state="readonly", width=26)
        self.cfg_box.pack(fill="x", pady=(2, 4))
        self.cfg_box.bind("<<ComboboxSelected>>", lambda _e: self._sync_stat_titles())
        self._reload_configs()

        # 当前画面像哪个副本（避免选错配置白跑）
        self.hint_dungeon = tk.Label(pad, text="当前画面：识别中…", bg=BG2, fg=SUB,
                                     font=FONT_S, anchor="w")
        self.hint_dungeon.pack(fill="x", pady=(0, 8))

        row = tk.Frame(pad, bg=BG2)
        row.pack(fill="x")
        tk.Label(row, text="刷几轮", bg=BG2, fg=FG).pack(side="left")
        self.runs_var = tk.StringVar(value="0")
        self.runs_box = tk.Entry(row, textvariable=self.runs_var, width=5, bg=BG3, fg=FG,
                                 insertbackground=FG, relief="flat")
        self.runs_box.pack(side="left", padx=(6, 12), ipady=2)
        tk.Label(row, text="分钟", bg=BG2, fg=FG).pack(side="left")
        self.min_var = tk.StringVar(value="0")
        self.min_box = tk.Entry(row, textvariable=self.min_var, width=5, bg=BG3, fg=FG,
                                insertbackground=FG, relief="flat")
        self.min_box.pack(side="left", padx=6, ipady=2)
        self.limit_hint = tk.Label(pad, text="0 = 不限制", bg=BG2, fg=SUB, font=FONT_S)
        self.limit_hint.pack(anchor="w", pady=(1, 6))
        self.dry_var = tk.BooleanVar(value=True)
        self.dry_box = ttk.Checkbutton(pad, text="仅识别，不点击（试运行）",
                                       variable=self.dry_var, command=self._sync_stat_titles)
        self.dry_box.pack(anchor="w", pady=(0, 8))

        self.btn_start = self._btn(pad, "▶  开始挂机", self.on_start, GREEN, "#0d1117",
                                   width=22, font=("Microsoft YaHei UI", 10, "bold"))
        self.btn_start.pack(fill="x", pady=(0, 6))
        r2 = tk.Frame(pad, bg=BG2)
        r2.pack(fill="x", pady=(0, 4))
        self.btn_pause = self._btn(r2, "⏸ 暂停", self.on_pause, AMBER, "#0d1117", width=10)
        self.btn_pause.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.btn_stop = self._btn(r2, "■ 停止", self.on_stop, RED, "#ffffff", width=10)
        self.btn_stop.pack(side="left", fill="x", expand=True, padx=(4, 0))

        self.hint = tk.Label(pad, text="", bg=BG2, fg=SUB, font=FONT_S, anchor="w")

        tk.Frame(pad, bg=BG3, height=1).pack(fill="x", pady=6)
        tk.Label(pad, text="工具", bg=BG2, fg=SUB, font=FONT_S).pack(anchor="w")
        tools = tk.Frame(pad, bg=BG2)
        tools.pack(fill="x", pady=(4, 0))
        tools.columnconfigure(0, weight=1)
        tools.columnconfigure(1, weight=1)

        self.btn_diag = self._btn(tools, "识别一次", self.on_diagnose, BG3, FG,
                                  width=9, font=FONT)
        self.btn_diag.grid(row=0, column=0, sticky="ew", padx=(0, 3), pady=2)
        b = self._btn(tools, "采集模板", self.on_template, BG3, FG, width=9, font=FONT)
        b.grid(row=0, column=1, sticky="ew", padx=(3, 0), pady=2)
        b = self._btn(tools, "日志目录",
                      lambda: self._open(os.path.join(HERE, "logs")),
                      BG3, FG, width=9, font=FONT)
        b.grid(row=1, column=0, sticky="ew", padx=(0, 3), pady=2)
        b = self._btn(tools, "截图目录",
                      lambda: self._open(os.path.join(HERE, "captures")),
                      BG3, FG, width=9, font=FONT)
        b.grid(row=1, column=1, sticky="ew", padx=(3, 0), pady=2)

        self._set_running(False)

    # -------------------------------------------------------------- 日志
    def _build_log(self) -> None:
        wrap = tk.Frame(self, bg=BG)
        wrap.pack(side="bottom", fill="x", padx=14, pady=(10, 12))
        tk.Label(wrap, text="运行日志", bg=BG, fg=SUB,
                 font=FONT_S).pack(anchor="w")
        box = tk.Frame(wrap, bg=BG2)
        box.pack(fill="x", pady=(2, 0))
        self.log = tk.Text(box, bg="#101215", fg="#cfd3d8", font=FONT_MONO,
                           relief="flat", bd=0, wrap="none", height=8,
                           insertbackground=FG, state="disabled")
        sb = tk.Scrollbar(box, command=self.log.yview, bg=BG3,
                          troughcolor=BG2, relief="flat", bd=0)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=6)
        self.log.tag_configure("ok", foreground=GREEN)
        self.log.tag_configure("warn", foreground=AMBER)
        self.log.tag_configure("err", foreground=RED)
        self.log.tag_configure("time", foreground="#5d6570")

    # -------------------------------------------------------------- 辅助
    def _reload_configs(self) -> None:
        """下拉框显示配置里的中文任务名，内部映射回文件名。"""
        self._cfg_map = {}
        try:
            files = sorted(f for f in os.listdir(CONFIG_DIR)
                           if f.endswith(".json") and not f.startswith("_")
                           and not f.startswith("team_"))   # 组队配置只通过"双开"入口用
        except Exception:
            files = []
        for f in files:
            label = f
            try:
                with open(os.path.join(CONFIG_DIR, f), encoding="utf-8") as fp:
                    label = (json.load(fp).get("name") or f).strip()
            except Exception:
                pass
            if label in self._cfg_map:
                label = f"{label} [{f}]"
            self._cfg_map[label] = f
        # 双开是"一个入口同时驱动两个窗口"，不是单个配置文件
        self._cfg_map[TEAM_LABEL] = "__team__"
        # 大循环：刷探索攒券 → 券>21 打结界突破 → 券用完继续
        self._cfg_map[CYCLE_LABEL] = "__cycle__"
        vals = [CYCLE_LABEL, TEAM_LABEL] + [
            v for v in self._cfg_map if v not in (TEAM_LABEL, CYCLE_LABEL)]
        self.cfg_box["values"] = vals
        if self.cfg_var.get() not in vals:
            pick = next((lb for lb, f in self._cfg_map.items() if f == "yuhun.json"),
                        vals[0] if vals else "")
            self.cfg_var.set(pick)
        self.probes = Probes(self._cfg_map)

    def _sync_stat_titles(self) -> None:
        """按当前模式切换统计卡的口径。"""
        if not getattr(self, "stat_titles", None):
            return
        if self._cfg_file() == "__cycle__":
            titles = (("runs", "探索轮数"), ("runs_done", "结界场数"),
                      ("clicks", "大循环次数"), ("elapsed", "运行时长"))
        else:
            titles = (("runs", "已开打"), ("runs_done", "已完成"),
                      ("clicks", "点击次数"), ("elapsed", "运行时长"))
        message = "0 = 不限制"
        if self.dry_var.get():
            message += " · 试运行按识别次数停止"
        elif self._cfg_file() == "__cycle__":
            message += " · 一轮为一次探索或一段结界"
        dry = self.dry_var.get()
        self.btn_start.config(text="▶  开始试运行（不点击）" if dry else "▶  开始挂机（会点击）",
                              bg=AMBER if dry else GREEN)
        self.limit_hint.config(text=message)
        self._tick = 0
        for key, title in titles:
            if key in self.stat_titles:
                self.stat_titles[key].config(text=title)

    def _select_client(self, mode):
        self.client = mode
        os.environ["ONMYOJI_CLIENT"] = mode
        self.client_var.set(next(k for k, v in CLIENTS.items() if v == mode))
        self.title("阴阳师 自动代操 · " + self.client_var.get())
        self.settings = LOGDIR / ("gui_settings_mumu.json" if mode == "mumu" else "gui_settings.json")

    def _switch_client(self, event=None):
        mode = CLIENTS[self.client_var.get()]
        if self.worker is not None or self._closing or mode == self.client:
            self._select_client(self.client)
            return
        self._save_settings()
        self.generation += 1
        self._select_client(mode)
        self.cfg_var.set(CYCLE_LABEL)
        self.runs_var.set("0")
        self.min_var.set("0")
        self.dry_var.set(True)
        self._restore_settings()
        self.canvas.delete("all")
        self.win_label.config(text="正在连接")
        self.hint_dungeon.config(text="正在查找" + self.client_var.get(), fg=SUB)
        self.state_label.config(text="等待开始…", fg=SUB)
        self.score_label.config(text="")
        for var in self.stat_vars.values():
            var.set("0")
        self.append_log("已切换到" + self.client_var.get())

    def _restore_settings(self):
        if self.settings.is_file():
            try:
                data = json.loads(self.settings.read_text(encoding="utf8"))
                rounds, minutes = limits(data["rounds"], data["minutes"])
                label = next((label for label, name in self._cfg_map.items()
                              if name == data["config"]), None)
                if label:
                    self.cfg_var.set(label)
                    self.runs_var.set(str(rounds))
                    self.min_var.set(f"{minutes:g}")
                    self.dry_var.set(bool(data.get("dry_run", True)))
            except (KeyError, ValueError, OSError, TypeError):
                self.append_log("忽略无法读取的上次设置", "warn")
        self._sync_stat_titles()

    def _save_settings(self):
        try:
            n, m = limits(self.runs_var.get(), self.min_var.get())
            data = dict(config=self._cfg_file(), rounds=n, minutes=m, dry_run=self.dry_var.get())
            self.settings.parent.mkdir(exist_ok=True)
            temp = self.settings.with_suffix(f".{os.getpid()}.tmp")
            temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
            temp.replace(self.settings)
            (LOGDIR / "gui_client.txt").write_text(self.client, encoding="utf8")
        except (ValueError, OSError) as exc:
            self.append_log(f"无法保存本次设置：{exc}", "warn")

    def _cfg_file(self) -> str:
        return getattr(self, "_cfg_map", {}).get(self.cfg_var.get(), self.cfg_var.get())

    def _open(self, path: str) -> None:
        os.makedirs(path, exist_ok=True)
        try:
            os.startfile(path)
        except Exception as e:
            self.append_log(f"打开目录失败: {e}", "err")

    def append_log(self, msg: str, tag: str = "") -> None:
        self.log.configure(state="normal")
        self.log.insert("end", f"{datetime.now():%H:%M:%S}  ", "time")
        self.log.insert("end", msg + "\n", tag)
        # 控制行数，防止内存膨胀
        if int(self.log.index("end-1c").split(".")[0]) > 800:
            self.log.delete("1.0", "200.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_badge(self, text: str, color: str) -> None:
        self.badge.config(text=f"  {text}  ", fg=color,
                          bg=BG3)

    def _set_running(self, running: bool) -> None:
        self.btn_start.config(state="disabled" if running else "normal",
                              bg=BG3 if running else (AMBER if self.dry_var.get() else GREEN),
                              fg=SUB if running else "#0d1117")
        self.btn_pause.config(state="normal" if running else "disabled",
                              bg=AMBER if running else BG3,
                              fg="#0d1117" if running else SUB)
        self.btn_stop.config(state="normal" if running else "disabled",
                             bg=RED if running else BG3,
                             fg="#ffffff" if running else SUB)
        self.btn_diag.config(state="disabled" if running else "normal")
        self.cfg_box.config(state="disabled" if running else "readonly")
        self.client_box.config(state="disabled" if running else "readonly")
        for control in (self.runs_box, self.min_box, self.dry_box):
            control.config(state="disabled" if running else "normal")

    # -------------------------------------------------------------- 动作
    def on_start(self):
        if self.worker is not None:
            return
        try:
            task, args = build_task(self._cfg_file(), self.runs_var.get(), self.min_var.get(),
                                    self.dry_var.get(), self._on_event)
        except Exception as exc:
            self.append_log(f"无法启动：{exc}", "err")
            return
        self._save_settings()
        self.task = task
        self.generation += 1
        self._shown_frame = None
        self.hint_dungeon.config(text="当前画面  正在获取任务画面…", fg=SUB)
        self.state_match = None
        self._last_runs = 0
        self._sync_stat_titles()
        for value in self.stat_vars.values():
            value.set("0")
        self._set_running(True)
        self._set_badge("仅识别" if task.dry_run else "运行中", AMBER if task.dry_run else GREEN)
        if task.dry_run:
            self.state_label.config(text="试运行中，不会点击游戏", fg=AMBER)
            self.score_label.config(text="停止后取消勾选「仅识别」即可挂机")
            self.append_log("试运行只检测画面。要自动操作，请先停止，再取消勾选「仅识别」。", "warn")
        self.append_log(f"开始：{self.cfg_var.get()} · {'仅识别，不点击' if task.dry_run else '真实点击'}")
        self.worker = threading.Thread(target=self._worker_main, args=(task, args), name="task")
        self.worker.start()

    def _worker_main(self, task, args):
        try:
            task.run(**args)
        except Exception:
            self._on_event("log", "运行异常：\n" + traceback.format_exc())
            task.session.stop("运行异常", "error")
        finally:
            self._on_event("done", None)

    def on_pause(self):
        if self.task and not self.task.session.stopped:
            self.task.toggle_pause()

    def _show_pause(self, paused):
        if not self.task or self.task.session.stopped:
            return
        self.btn_pause.config(text="▶ 继续" if paused else "⏸ 暂停")
        running = "仅识别" if self.task.dry_run else "运行中"
        self._set_badge("已暂停" if paused else running, AMBER if paused else GREEN)

    def on_stop(self):
        if self.task:
            self.task.stop("用户点击停止")
            self._set_badge("停止中…", AMBER)
            self.btn_pause.config(state="disabled")
            self.btn_stop.config(state="disabled")

    def on_diagnose(self):
        config = self._cfg_file()
        self.client_box.config(state="disabled")
        self.btn_diag.config(state="disabled")

        def work():
            try:
                img, lines = diagnose(config)
                self._on_event("log", "当前画面识别结果：\n" + "\n".join(lines))
                dest = Path(HERE) / "captures" / "diagnose.png"
                dest.parent.mkdir(parents=True, exist_ok=True)
                img.save(dest)
                self._on_event("log", f"截图已存 {dest}")
            except Exception as exc:
                self._on_event("log", f"诊断失败：{exc}")
            finally:
                self._on_event("diagnosed", None)
        threading.Thread(target=work, daemon=True).start()

    def on_template(self) -> None:
        if self.worker and self.worker.is_alive():
            self.append_log("先停止挂机再采集模板", "warn")
            return
        subprocess.Popen([console_python(), os.path.join(HERE, "tools", "template_tool.py")],
                         cwd=HERE)
        self.append_log("已打开模板采集窗口")

    # -------------------------------------------------------------- 事件循环
    def _on_event(self, kind: str, payload, who: str = "leader") -> None:
        """来自工作线程，只能塞队列。who 区分双开时的队长/队员。"""
        self.q.put((kind, payload, who))

    def _drain(self) -> None:
        try:
            while True:
                item = self.q.get_nowait()
                kind, payload = item[0], item[1]
                who = item[2] if len(item) > 2 else "leader"
                if kind == "log":
                    self.append_log(str(payload),
                                    "err" if ("⚠" in str(payload) or "失败" in str(payload)
                                              or "停止" in str(payload)) else
                                    ("ok" if "✔" in str(payload) else ""))
                elif kind == "stats":
                    if who == "leader":      # 卡片只显示队长的数据
                        self._apply_stats(payload)
                elif kind == "state":
                    if who != "leader":
                        continue
                    self.state_match = payload
                    if payload:
                        name, score, text = payload[0], payload[1], payload[2]
                        self.state_label.config(text=text, fg=FG)
                        self.score_label.config(text=f"模板 {name}   相似度 {score:.3f}")
                    else:
                        self.state_label.config(text="等待画面变化（战斗中/加载中）", fg=SUB)
                        self.score_label.config(text="")
                elif kind == "pause":
                    self._show_pause(payload)
                elif kind == "diagnosed":
                    if self.worker is None:
                        self.client_box.config(state="readonly")
                        self.btn_diag.config(state="normal")
                elif kind == "preview":
                    self._preview_busy = False
                    if payload[0] == self.generation:
                        self._show_preview(*payload[1:])
                elif kind == "done":
                    self._on_done()
        except queue.Empty:
            pass
        if not self._closing:
            self.after(60, self._drain)

    def _apply_stats(self, st: dict) -> None:
        self.stat_vars["runs"].set(str(st.get("runs", 0)))
        self.stat_vars["runs_done"].set(str(st.get("runs_done", 0)))
        self.stat_vars["clicks"].set(str(st.get("clicks", 0)))
        self.stat_vars["elapsed"].set(fmt_hms(st.get("elapsed", 0)))
        if st.get("runs", 0) > self._last_runs:
            self.round_started_at = time.time()
            self._last_runs = st["runs"]

    def _on_done(self):
        if self.worker and self.worker.is_alive():
            self.after(40, self._on_done)
            return
        if not self.task:
            return
        task, self.task, self.worker = self.task, None, None
        self.generation += 1
        self._shown_frame = None
        self.hint_dungeon.config(text="当前画面  正在刷新…", fg=SUB)
        self._apply_stats(task.stats())
        self.btn_pause.config(text="⏸ 暂停")
        self._set_running(False)
        self._set_badge("已停止", RED if task.session.code in ("error", "window") else SUB)
        self.state_match = None
        self.state_label.config(text="已停止", fg=SUB)
        self.score_label.config(text="")
        self.append_log(f"已停止：{task.stop_reason or task.session.reason or '任务结束'}")
        self._tick = 0

    def _clock_tick(self):
        if self.task:
            self._apply_stats(self.task.stats())
        if not self._closing:
            self.after(500, self._clock_tick)

    def _show_preview(self, config, img, hint):
        if self._cfg_file() != config:
            return
        if img is not None:
            self._draw(img)
            tag = {"__team__": " 双开", "__cycle__": " 大循环"}.get(config, "")
            self.win_label.config(text=f"{img.width}×{img.height}{tag}")
        else:
            self.canvas.delete("all")
            self.win_label.config(text="预览不可用")
        if hint:
            self.hint_dungeon.config(text=hint[0], fg={"warn": AMBER, "ok": GREEN}.get(hint[1], SUB))

    def _preview_tick(self):
        frame = self.task.last_capture if self.task else None
        if not self._preview_busy and (not self.task or
                (frame is not None and frame is not self._shown_frame)):
            self._preview_busy = True
            self._shown_frame = frame
            generation = self.generation
            config, label = self._cfg_file(), self.cfg_var.get()
            probes = self.probes

            def work():
                img = frame
                try:
                    if frame is None:
                        img, hint = probes.preview(config, label, True)
                    elif config == "__team__":
                        hint = ("双开模式 · 队长画面", "")
                    else:
                        hint = probes.frame_hint(config, label, frame)
                except Exception as exc:
                    hint = (f"当前画面：{exc}", "warn")
                self._on_event("preview", (generation, config, img, hint))
            threading.Thread(target=work, daemon=True, name="preview").start()
        if not self._closing:
            self.after(300, self._preview_tick)

    def _draw(self, img: Image.Image) -> None:
        scale = PREVIEW_W / img.width
        disp = img.resize((PREVIEW_W, max(1, int(img.height * scale))), Image.BILINEAR)
        self.photo = ImageTk.PhotoImage(disp)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)
        m = self.state_match
        if m:
            try:
                x, y, w, h = m[3].x * scale, m[3].y * scale, m[3].tpl.w * scale, m[3].tpl.h * scale
                self.canvas.create_rectangle(x, y, x + w, y + h,
                                             outline=GREEN, width=2)
            except Exception:
                pass

    def on_close(self):
        if self._closing:
            return
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno("确认退出", "任务还在运行，确定要停止并退出？"):
                return
            self.task.stop("关闭窗口")
        self._closing = True
        self._save_settings()
        self._exit_after_release()

    def _exit_after_release(self):
        if self.worker and self.worker.is_alive():
            self.after(60, self._exit_after_release)
            return
        self.destroy()


def main() -> int:
    try:
        app = App()
        app.mainloop()
        return 0
    except Exception:
        crash = os.path.join(HERE, "logs", "crash.log")
        os.makedirs(os.path.dirname(crash), exist_ok=True)
        with open(crash, "a", encoding="utf-8") as f:
            f.write(f"\n===== {datetime.now()} =====\n{traceback.format_exc()}\n")
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, f"程序启动失败，详情见:\n{crash}", "阴阳师代操", 0x10)
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
