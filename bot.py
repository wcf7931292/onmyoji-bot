# -*- coding: utf-8 -*-
"""规则驱动的自动化引擎。

配置结构（JSON）::

    {
      "name": "御魂-业原火",
      "templates": [
        {"name": "btn_challenge", "path": "templates/btn_challenge.png",
         "threshold": 0.80, "roi": [1000, 520, 282, 202]}
      ],
      "rules": [
        {"when": "btn_challenge", "action": "click", "log": "点击挑战",
         "min_gap": 3.0, "count_as": "run"},
        {"when": "txt_continue", "action": "click", "log": "点击屏幕继续",
         "min_gap": 2.0, "delay": 0.8}
      ],
      "stall": {"seconds": 45, "action": "wait"},
      "max_runs": 0
    }
"""
from __future__ import annotations

import json
import os
import random
from pathlib import Path
from contextlib import nullcontext
import sys
import time
from dataclasses import dataclass
from datetime import datetime

import numpy as np
from PIL import Image

from actions import Target, send
from runtime import Session, Interrupted, limits, save_history
from progress import Rounds
from ticket_ocr3 import TicketReaderV3, consensus
import vision as V
from courtyard import GameMatcher
from navigation import marker
import wincap as W

ACTIONS = ("click", "click_fixed", "key", "stop", "none", "grid", "drag")


def log(msg: str) -> None:
    """控制台输出（pythonw 下没有 stdout，静默跳过）。"""
    try:
        if sys.stdout is None:
            return
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    except Exception:
        pass


@dataclass
class Rule:
    when: str
    action: str = "click"
    log_text: str = ""
    min_gap: float = 1.5
    delay: float = 0.0
    threshold: float | None = None
    expect_change: bool = True
    change_timeout: float = 6.0
    count_as: str | None = None
    point: tuple[int, ...] | None = None
    area: tuple[int, int, int, int] | None = None
    key: int | None = None
    max_fail: int = 4
    # grid 动作：九宫格逐格点选（结界突破这类「点格子选对手」的界面）
    grid: tuple[int, int, int, int] | None = None
    cols: int = 3
    rows: int = 3
    grid_index: int = 0
    skip: dict | None = None
    refresh_area: tuple[int, int, int, int] | None = None
    guard: list[str] | None = None
    mark: str | None = None
    gate: str | None = None
    require: list[str] | None = None
    offset: tuple[int, int] | None = None

    hits: int = 0
    fails: int = 0
    last_hit: float = 0.0


class Bot:
    def __init__(self, config_path: str, *, max_runs: int = 0,
                 dry_run: bool = False, debug: bool = False,
                 log_file: str | None = None, max_minutes: float = 0,
                 on_event=None, label: str = "", hotkeys: bool = True,
                 session: Session | None = None, window=None) -> None:
        self.config_path = os.path.abspath(config_path)
        self.base_dir = os.path.dirname(os.path.dirname(self.config_path)) \
            if os.path.basename(os.path.dirname(self.config_path)) == "configs" \
            else os.path.dirname(self.config_path)
        with open(self.config_path, "r", encoding="utf-8") as f:
            self.cfg = json.load(f)

        self.name = self.cfg.get("name", "未命名任务")
        self.label = label or ""
        self.hotkeys_enabled = hotkeys
        self.interval = float(self.cfg.get("detect_interval", 0.25))
        self.max_runs, self.max_minutes = limits(
            max_runs or self.cfg.get("max_runs", 0), max_minutes or self.cfg.get("max_minutes", 0))
        self.debug = debug
        self.keep_foreground = bool(self.cfg.get("keep_foreground", False))
        self.humanize = self.cfg.get("humanize", {}) or {}
        self.stall_cfg = self.cfg.get("stall", {}) or {}
        stop = self.cfg.get("stop_file", "STOP")
        if Path(stop).name != stop or stop in ("", ".", ".."):
            raise ValueError("stop_file 必须是项目目录下的文件名")
        self.stop_file = os.path.join(self.base_dir, stop)
        self.owner = session is None
        self.session = session or Session(dry_run=dry_run, max_minutes=self.max_minutes,
                                           stop_file=self.stop_file,
                                           hotkeys=hotkeys and self.cfg.get("hotkeys", True))
        if dry_run and not self.session.dry_run:
            raise ValueError("子任务试运行设置与父任务不一致")
        self.dry_run = self.session.dry_run
        self.initial_window = window
        self.matcher = GameMatcher(self.base_dir)
        self.rules: list[Rule] = []
        self._tpl_specs = self.cfg.get("templates", []) or []
        self._rule_specs = self.cfg.get("rules", []) or []
        self.reference_size = tuple(self.cfg.get("reference_size", [1282, 722]))
        self.scale = 1.0
        self._build(1.0)

        self.rounds = Rounds.from_rules(self.rules)
        self.tickets = TicketReaderV3() if self.rounds.mode == "barrier" else None
        self.clicks = self.scans = 0
        self.started = self.ended = 0.0
        self.current_state = None
        self.on_event = on_event
        self.stop_reason = self.stop_code = ""
        self.win = None
        self.last_capture = None
        self._grid_misses = self._refresh_misses = self._drag_misses = 0
        self._ticket_misses = self._capture_failures = 0
        self._input_failures = self._confirm_until = self._back_tries = 0
        self._ticket_value = None
        self._last_warning = ""
        self._message_at = 0.0
        self.err_dir = os.path.join(self.base_dir, "captures", "errors")
        self._log_fp = open(log_file, "a", encoding="utf-8") if log_file else None

    @property
    def runs(self):
        return self.rounds.started

    @property
    def runs_done(self):
        return self.rounds.done

    @property
    def stopped(self):
        return bool(self.stop_code) or self.session.stopped

    @property
    def paused(self):
        return self.session.paused

    # ------------------------------------------------------------------ 构建
    def _build(self, scale: float) -> None:
        """按当前窗口尺寸重建模板和规则里的坐标。

        模板和坐标都是按 `reference_size`（默认 1282×722）量的，
        窗口被拉大/缩小后必须等比缩放，否则按钮位置全偏、模板也匹配不上。
        """
        s = 1.0 if abs(scale - 1.0) <= 0.005 else scale
        self.scale = s

        def sc(v):
            return int(round(v * s))

        self.matcher = GameMatcher(self.base_dir)
        for t in self._tpl_specs:
            roi = t.get("roi")
            self.matcher.load(
                t["name"], t["path"],
                threshold=float(t.get("threshold", 0.85)),
                roi=(tuple(sc(v) for v in roi) if roi else None),
                click_point=(tuple(t["click_point"])
                             if t.get("click_point") else None),
                scale=s,
            )

        previous = self.rules
        self.rules = []
        for r in self._rule_specs:
            action = r.get("action", "click")
            if action not in ACTIONS:
                raise ValueError(f"未知 action: {action}")
            self.rules.append(Rule(
                when=r["when"], action=action,
                log_text=r.get("log", r["when"]), min_gap=float(r.get("min_gap", 1.5)),
                delay=float(r.get("delay", 0.0)),
                threshold=(float(r["threshold"]) if r.get("threshold") is not None else None),
                expect_change=bool(r.get("expect_change", True)),
                change_timeout=float(r.get("change_timeout", 6.0)),
                count_as=r.get("count_as"),
                point=(tuple(sc(v) for v in r["point"]) if r.get("point") else None),
                area=(tuple(sc(v) for v in r["area"]) if r.get("area") else None),
                key=(int(r["key"], 16) if isinstance(r.get("key"), str) else r.get("key")),
                max_fail=int(r.get("max_fail", 4)),
                grid=(tuple(sc(v) for v in r["grid"]) if r.get("grid") else None),
                cols=int(r.get("cols", 3)),
                rows=int(r.get("rows", 3)),
                skip=r.get("skip"),
                refresh_area=(tuple(sc(v) for v in r["refresh_area"])
                              if r.get("refresh_area") else None),
                guard=(list(r["guard"]) if r.get("guard") else None),
                mark=r.get("mark"),
                gate=r.get("gate"),
                require=(list(r["require"]) if r.get("require") else None),
                offset=(tuple(sc(v) for v in r["offset"]) if r.get("offset") else None),
            ))

        if not self.rules:
            raise ValueError("配置里没有规则")
        for rule in self.rules:
            for name in [rule.when, *(rule.require or ()), *(rule.guard or ())]:
                if name not in self.matcher.templates:
                    raise ValueError(f"规则引用了未定义模板 {name}")
        for old, new in zip(previous, self.rules):
            new.hits, new.fails = old.hits, old.fails
            new.last_hit, new.grid_index = old.last_hit, old.grid_index

    def _maybe_rescale(self, width: int, height: int = 0) -> None:
        ref_w = float(self.reference_size[0])
        if ref_w <= 0 or width <= 0:
            return
        s = width / ref_w
        if height and abs(height / self.reference_size[1] / s - 1) > .045:
            raise RuntimeError("窗口宽高比与配置不符，请恢复原比例")
        if abs(s - self.scale) <= 0.005:
            return
        self._build(s)
        self.say(f"窗口客户区 {width}×{height}（参考 {self.reference_size[0]}×"
                 f"{self.reference_size[1]}）→ 按 {s:.3f} 倍重建模板与坐标")

    # ------------------------------------------------------------------ 基础
    def emit(self, kind: str, payload=None) -> None:
        """向外部（GUI）推送事件。必须线程安全：只往队列里丢。"""
        if self.on_event:
            try:
                self.on_event(kind, payload)
            except Exception:
                pass

    def stats(self):
        return dict(runs=self.runs, runs_done=self.runs_done, clicks=self.clicks,
                    attempts=self.rounds.attempts, scans=self.scans,
                    elapsed=(self.ended or time.monotonic()) - self.started if self.started else 0,
                    paused=self.paused, running=bool(self.started and not self.stopped),
                    stopped=self.stopped, reason=self.stop_reason or self.session.reason)

    def _notice(self, event, value):
        if event == "暂停":
            self.say("已暂停" if value else "已继续")
            self.emit("pause", value)
        elif event == "日志":
            self.say(value)

    def toggle_pause(self):
        return self.session.toggle_pause()

    def say(self, msg):
        if self.label:
            msg = f"[{self.label}] {msg}"
        log(msg)
        if self._log_fp:
            self._log_fp.write(f"[{datetime.now():%H:%M:%S}] {msg}\n")
            self._log_fp.flush()
        self.emit("log", msg)

    def warn(self, msg):
        now = time.monotonic()
        if msg != self._last_warning or now - self._message_at >= 5:
            self.say("⚠ " + msg)
            self._message_at, self._last_warning = now, msg

    def close(self):
        if self._log_fp:
            self._log_fp.close()
            self._log_fp = None

    def stop(self, reason):
        self.session.stop(reason)

    def _end(self, reason, code="error"):
        if not self.stop_code:
            self.stop_reason, self.stop_code = reason, code
            if self.owner:
                self.session.stop(reason, code)
            self.say("停止：" + reason)

    def _fail(self, reason):
        if self.last_capture is not None:
            try:
                folder = Path(self.err_dir)
                folder.mkdir(parents=True, exist_ok=True)
                file = folder / f"stuck_{datetime.now():%Y%m%d_%H%M%S_%f}.png"
                self.last_capture.save(file)
                reason += f"（截图 {file.name}）"
            except OSError as exc:
                reason += f"（截图保存失败 {exc}）"
        self._end(reason)

    def attach_window(self):
        win = self.initial_window
        if win is None:
            kw = self.cfg.get("keywords", W.DEFAULT_KEYWORDS)
            procs = self.cfg.get("procs", W.DEFAULT_PROCS)
            idx = self.cfg.get("window_index")
            if idx is None:
                win = W.find_window(kw, procs)
            else:
                games = W.game_windows(kw, procs)
                if 0 <= int(idx) < len(games):
                    win = games[int(idx)]
        if not win:
            self.say("未找到配置对应的游戏窗口，请确认客户端已打开")
            return False
        self.win = dict(win)
        _, _, w, h = W.validate(self.win)
        self._maybe_rescale(*(W.MUMU_SIZE if 'display' in self.win else (w, h)))
        self.say(f"已绑定窗口 {win['title']}  hwnd={win['hwnd']}  客户区={w}×{h}")
        return True

    def capture(self):
        self.session.check()
        if not self.win and not self.attach_window():
            raise W.WindowLost("未绑定游戏窗口")
        img = W.capture_bound(self.win, str(self.cfg.get("capture_mode", "screen")).lower())
        self._maybe_rescale(*img.size)
        self.last_capture = img
        return img

    def _eligible(self, rule):
        r = self.rounds
        if rule.when == "exp_monster" and (r.boss_done or r.boss_sent):
            return False
        if rule.action == "drag" and (r.boss_done or (r.boss_sent and not r.boss_reward)):
            return False
        if rule.gate == "boss_done" and not r.boss_done:
            return False
        if rule.gate == "no_boss_done" and r.boss_done:
            return False
        if rule.mark == "boss" and r.boss_done:
            return False
        if rule.mark == "back" and r.back_sent and time.monotonic() <= self._confirm_until:
            return False
        return True

    def _match(self, rule, img, gray):
        if not self._eligible(rule):
            return None
        if not all(self.matcher.match(img, name, gray) for name in rule.require or ()):
            return None
        if rule.when == "exp_monster":
            # 同一帧多个刀剑图标分数很接近，优先选完整且靠近中间的目标。
            tpl = self.matcher.templates[rule.when]
            hits = self.matcher.find_all(img, rule.when,
                    min_score=tpl.threshold if rule.threshold is None else rule.threshold,
                    limit=8, nms=max(10, tpl.w//2), gray=gray)
            if not hits:
                return None
            usable = [m for m in hits if m.score >= hits[0].score-.05
                      and tpl.w <= m.cx <= img.width-tpl.w]
            return min(usable, key=lambda m: abs(m.cx-img.width/2), default=hits[0])
        return self.matcher.match(img, rule.when, gray=gray, threshold=rule.threshold)

    def choose(self, img, gray=None):
        gray = V.to_gray(img) if gray is None else gray
        entry = lamp = None
        if self.matcher.lantern and not (self.rounds.pending or self.rounds.active):
            entry = next((r for r in self.rules if r.when == "exp_courtyard"), None)
            if entry is not None:
                lamp = self._match(entry, img, gray)
        for rule in self.rules:
            # 已确认庭院时跳过地图专属的全屏搜索，仍优先检查确认框和结算。
            if lamp and rule.when in ("exp_boss", "exp_boss_ring", "exp_monster", "exp_chapter"):
                continue
            match = lamp if lamp and rule is entry else self._match(rule, img, gray)
            if match is not None:
                return rule, match
        return None, None

    def _target(self, rule, mt):
        if rule.action == "key":
            return Target("key", (rule.key,))
        if rule.area is not None:
            return Target("area", rule.area)
        if rule.when == "exp_courtyard" and self.matcher.lantern:
            return Target("area", (mt.x, mt.y, mt.tpl.w, mt.tpl.h))
        if rule.action == "click_fixed":
            return Target("point", rule.point)
        if rule.offset is not None:
            return Target("point", (mt.x + rule.offset[0], mt.y + rule.offset[1]))
        if mt.tpl.click_point:
            return Target("point", (mt.cx, mt.cy))
        return Target("area", (mt.x, mt.y, mt.tpl.w, mt.tpl.h))

    def _send(self, version, locate):
        if self.dry_run:
            return False
        try:
            sent = send(self.session, version, self.win, self.capture, locate,
                        foreground=self.keep_foreground or "display" in self.win, config=self.humanize,
                        audit=lambda pt: self.say(f"已按下，客户区 {pt}"))
        except W.WindowLost:
            raise
        except (RuntimeError, OSError):
            self._input_failures += 1
            raise
        self._input_failures = 0
        if sent:
            self.clicks += 1
        return sent

    def _click(self, rule, version):
        def locate(frame):
            if not any(r is rule for r in self.rules):
                return None
            gray = V.to_gray(frame)
            if self.rounds.mode == "explore":
                if rule.when == "exp_confirm":
                    if not self.rounds.back_sent or time.monotonic() > self._confirm_until:
                        return None
                elif "exp_confirm" in self.matcher.templates and self.matcher.match(frame, "exp_confirm", gray):
                    return None
            mt = self._match(rule, frame, gray)
            if not mt:
                return None
            if self.tickets and rule.when == "btn_attack":
                n = self.tickets.read(frame)["count"]
                if n is None or n <= 0:
                    return None
            return self._target(rule, mt)
        return self._send(version, locate)

    def _drag(self, rule, version):
        if not rule.point or len(rule.point) != 4:
            raise ValueError("drag 需要四个坐标")
        def locate(img):
            if not any(r is rule for r in self.rules) or not self._eligible(rule):
                return None
            g = V.to_gray(img)
            protected = set(rule.guard or ()) | {"exp_boss", "exp_boss_ring"}
            if any(self.matcher.match(img, n, g) for n in protected if n in self.matcher.templates):
                return None
            if not self._match(rule, img, g):
                return None
            return Target("drag", rule.point)
        if self._drag_misses >= int(self.cfg.get("drag_max_misses", 8)):
            self._fail("多次拖动后仍未识别到目标")
            return False
        if self._send(version, locate):
            self._drag_misses += 1
            return True
        return False

    def _wait_template(self, name, timeout, version, *, appear=False, threshold=None):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.session.wait(min(.15, max(0, end - time.monotonic())), version)
            img = self.capture()
            found = self.matcher.match(img, name, threshold=threshold) is not None
            if found == appear:
                return True
        return False

    def _cell_is_done(self, img, rect, skip: dict) -> bool:
        """判断这一格是不是「已攻破」。

        用卡片上半部分的平均亮度：已攻破的卡片会整体变灰变暗，
        实测已攻破 97~101、未攻破 172~178，中间有 70 分的空档，比单靠「破」印章稳
        （第 2 行的印章本身只有 0.34 分，模板匹配会漏）。
        """
        x, y, w, h = rect
        mode = str(skip.get("mode", "dark"))
        if mode == "template":
            name = skip.get("template")
            if not name or name not in self.matcher.templates:
                return False
            sub = img.crop((x, y, x + w, y + h))
            return self.matcher.score_only(sub, name) >= float(skip.get("threshold", 0.8))
        # dark：只看上半部分，避开底部进度条压住的地方
        crop = img.crop((x + round(12*self.scale), y + round(8*self.scale), x + w - round(12*self.scale), y + int(h * 0.55)))
        a = np.asarray(crop, dtype=np.float32)
        if a.size == 0:
            return False
        return float(a.mean()) < float(skip.get("threshold", 135))

    def _scan_cells(self, img, rule):
        """扫一遍九宫格，返回 (可打的格子列表, 已攻破数量)。"""
        gx, gy, gw, gh = rule.grid
        total = max(1, rule.cols * rule.rows)
        cw, ch = gw / rule.cols, gh / rule.rows
        skip = rule.skip or {}
        cands, done_n = [], 0
        for k in range(total):
            idx = (rule.grid_index + k) % total
            r, c = divmod(idx, rule.cols)
            rect = (int(gx + c * cw), int(gy + r * ch), int(cw), int(ch))
            if skip and self._cell_is_done(img, rect, skip):
                done_n += 1
                continue
            cands.append((idx, r, c, rect))
        return cands, done_n, cw, ch


    def _verify_tickets(self, img, version):
        readings = []
        for i in range(3):
            if i:
                self.session.wait(.13, version)
                img = self.capture()
            value = self.tickets.read(img)
            readings.append(value["count"])
            count = consensus(readings)
            if count is not None:
                self._ticket_misses = 0
                if count != self._ticket_value:
                    self._ticket_value = count
                    self.say(f"确认结界突破券 {count}/30")
                if count == 0:
                    self._end("结界突破券已用完", "no_tickets")
                    return False
                return True
        self._ticket_misses += 1
        self.warn(f"未能确认券数，本次不点击（第 {self._ticket_misses}/3 次）")
        if self._ticket_misses >= 3:
            self._fail("多次无法可靠读取突破券，已停止")
        return False

    def _click_grid(self, rule, img, version):
        candidates, _, cw, ch = self._scan_cells(img, rule)
        if not candidates:
            self.session.wait(.75, version)
            img = self.capture()
            if not self.matcher.match(img, rule.when):
                return False
            candidates, _, cw, ch = self._scan_cells(img, rule)
        if candidates:
            self._refresh_misses = 0
            idx, _, _, rect = candidates[0]
            if self._grid_misses >= int(self.cfg.get("grid_max_misses", 10)):
                self._fail("连续选择对手未弹出进攻面板")
                return False
            fx, fy = ((.30, .40), (.52, .32), (.22, .58))[self._grid_misses % 3]
            target = Target("point", (int(rect[0]+cw*fx), int(rect[1]+ch*fy)))
        else:
            if self._refresh_misses >= 6:
                self._fail("连续 6 次刷新都未换出新对手")
                return False
            if not rule.refresh_area:
                self._fail("配置没有指定刷新区域")
                return False
            target = Target("area", rule.refresh_area)

        def locate(fresh):
            if not any(r is rule for r in self.rules):
                return None
            gray = V.to_gray(fresh)
            if not self._match(rule, fresh, gray) or self.matcher.match(fresh, "btn_attack", gray):
                return None
            if "txt_continue" in self.matcher.templates and self.matcher.match(fresh, "txt_continue", gray):
                return None
            available, _, _, _ = self._scan_cells(fresh, rule)
            if candidates and not any(c[0] == idx for c in available):
                return None
            if not candidates and available:
                return None
            if self.tickets and not (self.tickets.read(fresh)["count"] or 0):
                return None
            return target

        if not self._send(version, locate):
            return False
        if not candidates:
            self._refresh_misses += 1
            self.say(f"刷新对手（连续第 {self._refresh_misses} 次）")
        else:
            rule.grid_index = (idx + 1) % (rule.cols * rule.rows)
            self.say(f"已选第 {idx+1} 格")
            if self._wait_template("btn_attack", 2.6, version, appear=True):
                self._grid_misses = 0
            else:
                self._grid_misses += 1
        return True

    def _observe(self, rule):
        r = self.rounds
        previous = r.started
        was_boss_done = r.boss_done
        completed = r.observe(rule)
        if r.started != previous:
            self.say(f"确认第 {r.started} 轮开战")
        if r.boss_done and not was_boss_done:
            self.say("已确认首领战结束")
        if completed:
            self.say(f"✔ 第 {r.done} 轮完成")
            if self.max_runs and self.runs_done >= self.max_runs:
                self._end(f"已完成设定轮数 {self.max_runs}", "limit")
        if rule.when == "btn_attack":
            self._grid_misses = 0
        if rule.when in ("exp_boss", "exp_boss_ring", "exp_monster", "exp_enter", "txt_continue"):
            self._drag_misses = 0
        self.emit("stats", self.stats())

    def _act(self, rule, mt, img, version):
        if not self._eligible(rule):
            return
        if rule.when == "exp_confirm" and (not self.rounds.back_sent or time.monotonic() > self._confirm_until):
            self._end("出现未请求的确认框，已停止操作")
            return
        if rule.mark == "back" and self._back_tries >= 3:
            self._fail("多次返回后仍停留在地图")
            return
        if self.tickets and rule.when in ("btn_attack", "barrier_title"):
            if not self._verify_tickets(img, version):
                return
        if rule.action == "stop":
            self._end(rule.log_text, "rule")
            return
        if rule.action == "none":
            return
        if self.rounds.active and (rule.count_as == "run" or rule.action == "grid"):
            self._fail("上一轮没有确认结算，停止以免重复开战")
            return
        if rule.count_as == "run" and self.rounds.pending:
            if self.rounds.mode == "barrier" and self.tickets:
                self._fail("进攻后未确认准备或结算，请检查画面")
                return
            if getattr(self, "_pending_tries", 0) >= rule.max_fail:
                self._fail("多次尝试仍未确认开战")
                return
        if rule.delay:
            self.session.wait(rule.delay * random.uniform(.85, 1.25), version)
        self.session.guard(version)
        self.say(f"识别到 {rule.when} (score={mt.score:.3f}) → {rule.log_text}")
        if self.debug:
            os.makedirs(self.err_dir, exist_ok=True)
            V.save_debug(img, os.path.join(self.err_dir, f"hit_{rule.when}.png"), mt)
        if rule.action == "grid":
            sent = self._click_grid(rule, img, version)
        elif rule.action == "drag":
            sent = self._drag(rule, version)
        else:
            sent = self._click(rule, version)
        if not sent:
            if not self.stopped:
                self.warn("复查时目标已变化，未执行操作")
            return
        rule.hits += 1
        if rule.count_as == "run":
            self._pending_tries = getattr(self, "_pending_tries", 0) + 1 if self.rounds.pending else 1
        self.rounds.sent(rule)
        if rule.mark == "back":
            self._confirm_until = time.monotonic() + 8
            self._back_tries += 1
        elif rule.when == "exp_confirm" or rule.count_as == "run":
            self._confirm_until = 0
            if rule.count_as == "run":
                self._back_tries = 0
        self.emit("stats", self.stats())
        if rule.expect_change:
            changed = self._wait_template(rule.when, rule.change_timeout, version,
                                          threshold=rule.threshold)
            if changed:
                rule.fails = 0
                if rule.mark == "boss":
                    self.rounds.boss_left = True
            else:
                rule.fails += 1
                if rule.mark == "boss":
                    self.rounds.boss_sent = False
                if rule.when == "btn_attack" and not self._verify_tickets(self.last_capture, version):
                    return
                self.say(f"⚠ 画面未变化（连续 {rule.fails}/{rule.max_fail}）")
                if rule.fails >= rule.max_fail:
                    self._fail(f"「{rule.log_text}」连续 {rule.fails} 次无响应")

    def _step(self, img, version):
        rule, mt = self.choose(img)
        self.session.guard(version)
        if self.dry_run:
            self.scans += 1
        if rule is not None:
            self._idle = time.monotonic()
            self._reported = False
            self.current_state = (rule.when, mt.score, rule.log_text, mt)
            self.emit("state", self.current_state)
            if not self.dry_run:
                self._observe(rule)
            now = time.monotonic()
            if not self.stopped and now - rule.last_hit >= rule.min_gap:
                rule.last_hit = now
                if self.dry_run:
                    plan = rule.log_text
                    suffix = ""
                    if self.tickets and rule.when in ("btn_attack", "barrier_title"):
                        n = self.tickets.read(img)["count"]
                        suffix = f"  券数={n}" if n is not None else "  券数未知"
                        if n is None or n == 0:
                            plan = "不进攻，等待复核"
                    self.say(f"[仅识别] {rule.when} {mt.score:.3f} → {plan}{suffix}")
                else:
                    self._act(rule, mt, img, version)
        else:
            if self.current_state:
                self.current_state = None
                self.emit("state", None)
            idle = time.monotonic() - self._idle
            limit = float(self.stall_cfg.get("seconds", 60))
            if (self.rounds.mode == "barrier" and self.rounds.active and not self.rounds.settled
                    and idle >= limit and idle < max(limit, 300)
                    and marker(img, "combat") and marker(img, "speed")):
                self.warn("结界战斗仍在进行，继续等结算，最长等待 300 秒")
                return
            if not self._reported and idle >= limit:
                self._reported = True
                self.say(f"⚠ 已 {idle:.0f} 秒未识别到界面，暂停输入")
                if not self.dry_run:
                    if self.stall_cfg.get("action") == "stop":
                        self._fail("长时间无法识别画面")
                    else:
                        try:
                            os.makedirs(self.err_dir, exist_ok=True)
                            img.save(os.path.join(self.err_dir, f"unknown_{int(time.time())}.png"))
                        except OSError as exc:
                            self.warn(f"截图保存失败 {exc}")
            if not self.dry_run and not self.stopped and not self.owner and idle >= max(2 * limit, 120):
                self._fail("子任务长时间没有可识别画面")
        if self.dry_run and self.max_runs and self.scans >= self.max_runs:
            self._end(f"已完成 {self.scans} 次画面识别，未发送输入", "limit")
        self.emit("stats", self.stats())

    def _loop(self):
        self._idle, self._reported = time.monotonic(), False
        while not self.stopped:
            version = self.session.checkpoint()
            try:
                img = self.capture()
                self._step(img, version)
                self._capture_failures = 0
                if not self.stopped:
                    self.session.wait(max(.05, self.interval), version)
            except Interrupted:
                self.session.check()
                self._idle = time.monotonic()
            except W.WindowLost as exc:
                self._end(str(exc), "window")
            except (RuntimeError, OSError) as exc:
                self._capture_failures += 1
                self.warn(str(exc))
                if max(self._capture_failures, self._input_failures) >= 8:
                    self._fail(f"多次操作未通过安全检查：{exc}")
                else:
                    self.session.wait(.45)

    def run(self):
        self.started = time.monotonic()
        ctx = self.session.running(self._notice) if self.owner else nullcontext()
        try:
            with ctx:
                self.session.checkpoint()
                if not self.attach_window():
                    self._end("找不到对应游戏窗口", "window")
                else:
                    unit = "次识别" if self.dry_run else "轮"
                    self.say(f"开始任务「{self.name}」  {'仅识别' if self.dry_run else '真实点击'}"
                             + (f"  最多 {self.max_runs} {unit}" if self.max_runs else ""))
                    self._loop()
        except Interrupted:
            pass
        except KeyboardInterrupt:
            self.stop("Ctrl+C")
        except Exception as exc:
            self._end(f"任务异常：{exc}", "error")
            if self.debug:
                import traceback
                self.say(traceback.format_exc())
        finally:
            self.ended = time.monotonic()
            if self.session.stopped:
                self.stop_reason, self.stop_code = self.session.reason, self.session.code
            elif not self.stop_code:
                self._end("任务意外结束", "error")
            st = self.stats()
            self.say(f"结束：尝试 {st['attempts']} 次，确认开战 {self.runs} 轮，完成 "
                     f"{self.runs_done} 轮，{self.clicks} 次输入，耗时 {st['elapsed']/60:.1f} 分钟"
                     f"（{self.stop_reason}）")
            self.emit("stats", st)
            self.close()
            if self.owner:
                save_history(self.base_dir, self.name, self.session,
                             attempts=self.rounds.attempts, started=self.runs,
                             completed=self.runs_done, clicks=self.clicks, scans=self.scans)
                if not self.dry_run and self.cfg.get("beep_on_stop", True):
                    try:
                        import winsound
                        winsound.MessageBeep()
                    except (ImportError, RuntimeError):
                        pass
        return 2 if self.stop_code in ("error", "window") else 0
