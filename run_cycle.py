"""探索 28 章 / 结界突破。一次大循环计一次完成的章节或一次正常结束的结界阶段。"""
from __future__ import annotations

import argparse
import ctypes
import json
import sys
import time
from pathlib import Path
from datetime import datetime

import vision as V
from courtyard import GameMatcher
import wincap as W
from actions import Target, TargetChanged, send
from bot import Bot, log
from navigation import marker, barrier_button
from runtime import Session, Interrupted, limits, save_history
from ticket_ocr3 import TicketReaderV3, consensus

HERE = Path(__file__).resolve().parent
EXPLORE_CFG = HERE / "configs" / "explore.json"
BARRIER_CFG = HERE / "configs" / "barrier.json"
TPL = HERE / "templates"
LOGDIR = HERE / "logs"
TICKET_LIMIT = 21

# 先检查弹窗和结界，底层界面在有遮罩时仍可能可见。
STATES = (("exp_confirm", "dialog"), ("barrier_title", "barrier"),
          ("hub_marker", "hub"), ("exp_enter", "chapter"), ("exp_map", "map"))


class Cycle:
    def __init__(self, dry_run=False, ticket_limit=TICKET_LIMIT, hotkeys=True,
                 max_minutes=0, on_event=None, log_file=None):
        self.dry_run = bool(dry_run)
        self.ticket_limit = int(ticket_limit)
        self.session = Session(dry_run=self.dry_run, max_minutes=max_minutes,
                               stop_file=HERE / "STOP", hotkeys=hotkeys)
        self.on_event = on_event
        self.log_file = Path(log_file) if log_file else None
        self._fp = None
        self.tickets = TicketReaderV3()
        self.win = self.current_bot = self._image = None
        self.explore_rounds = self.barrier_fights = self.cycles = self.scans = 0
        self.ended = 0
        self._expect_dialog_until = 0
        self.areas = {"hub_marker": (960, 60, 322, 260),
                      "btn_barrier": (210, 567, 215, 155),
                      "exp_chapter": (925, 125, 357, 508),
                      "barrier_exit": (1110, 40, 172, 185),
                      "exp_courtyard": (580, 100, 350, 340)}
        for cfg in (EXPLORE_CFG, BARRIER_CFG):
            spec = json.loads(cfg.read_text(encoding="utf-8"))
            self.areas.update({t["name"]: t["roi"] for t in spec["templates"] if t.get("roi")})
        self.scale = 0
        self._resize(1282, 722)

    @property
    def last_capture(self):
        bot = self.current_bot
        return (bot.last_capture if bot is not None else None) or self._image

    @property
    def stop_reason(self):
        return self.session.reason

    @property
    def paused(self):
        return self.session.paused

    def stop(self, reason):
        self.session.stop(reason)

    def toggle_pause(self):
        return self.session.toggle_pause()

    def emit(self, kind, payload):
        if self.on_event:
            self.on_event(kind, payload)

    def say(self, message):
        log(message)
        if self._fp:
            self._fp.write(f"[{datetime.now():%H:%M:%S}] {message}\n")
            self._fp.flush()
        self.emit("log", message)

    def _notice(self, kind, value):
        if kind == "暂停":
            self.emit("pause", value)
            self.say("大循环已暂停" if value else "大循环继续")
        elif kind == "日志":
            self.say(value)

    def _child_event(self, kind, value):
        if kind == "log" and self._fp:
            self._fp.write(f"[{datetime.now():%H:%M:%S}] {value}\n")
            self._fp.flush()
        if kind in ("state", "log"):
            self.emit(kind, value)
        elif kind == "stats":
            self.emit("stats", self.stats())

    def stats(self):
        current = self.current_bot
        n = current.runs_done if current and current.rounds.mode == "barrier" else 0
        t = self.session.started
        return dict(runs=self.explore_rounds, runs_done=self.barrier_fights+n, clicks=self.cycles,
                    scans=self.scans, elapsed=((self.ended or time.monotonic()) - t) if t else 0,
                    paused=self.paused, reason=self.stop_reason, stopped=self.session.stopped)

    def _resize(self, width, height):
        s = width / 1282
        if s <= 0 or abs(height / (722*s) - 1) > .045:
            raise RuntimeError("请将游戏恢复到参考宽高比")
        if abs(self.scale - s) < .005:
            return
        self.scale = s
        self.m = GameMatcher(TPL)
        for name, threshold in (("hub_marker", .88), ("btn_barrier", .76),
                                ("exp_chapter", .85), ("exp_back", .85),
                                ("exp_confirm", .85), ("exp_enter", .85),
                                ("exp_map", .85), ("barrier_title", .85),
                                ("barrier_exit", .82), ("exp_courtyard", .78)):
            self.m.load(name, name + ".png", threshold=threshold, scale=s,
                        roi=tuple(round(v*s) for v in self.areas[name]))

    def attach(self):
        self.win = W.find_window()
        if not self.win:
            return False
        physical = W.validate(self.win)[2:]
        self._resize(*(W.MUMU_SIZE if 'display' in self.win else physical))
        self.say(f"绑定游戏窗口 {self.win['hwnd']}")
        return True

    def capture(self):
        self.session.check()
        if self.win is None and not self.attach():
            raise W.WindowLost("找不到游戏窗口")
        img = W.capture_bound(self.win, "print")
        self._resize(*img.size)
        self._image = img
        return img

    def state(self, img=None):
        img = img if img is not None else self.capture()
        self._resize(*img.size)
        gray = V.to_gray(img)
        if marker(img, "trial"):
            return "trial"
        for name, stage in STATES:
            if self.m.match(img, name, gray):
                return stage
        # 对手面板可能遮住标题。必须同时确认右上退出按钮和券计数器。
        if self.m.match(img, "barrier_exit", gray) and self.tickets.read(img).get("anchor"):
            return "barrier"
        # 退出结界后的地图背景会影响主标记。仅在多个独立特征一致时补判。
        if (self.m.match(img, "exp_chapter", gray, threshold=.90)
                and self.m.match(img, "exp_back", gray)
                and barrier_button(img, self.m.templates["btn_barrier"])
                and self.tickets.read(img).get("count") is not None):
            return "hub"
        if self.m.match(img, "exp_courtyard", gray):
            return "courtyard"
        return "unknown"

    def diagnose(self, img=None):
        img = img if img is not None else self.capture()
        state = self.state(img)
        result = self.tickets.read(img) if state in ("barrier", "chapter", "hub") else {}
        return state, result

    def click_tpl(self, name, source):
        if self.dry_run:
            return False
        version = self.session.checkpoint()

        def locate(img):
            if self.state(img) != source:
                return None
            if name == "exp_confirm" and time.monotonic() > self._expect_dialog_until:
                return None
            if name == "btn_barrier":
                target = barrier_button(img, self.m.templates[name])
                if not target:
                    self.say("未同时确认结界图标和文字，本次取消")
                return target
            mt = self.m.match(img, name)
            if mt is None:
                return None
            if name == "exp_courtyard":
                self.say(f"复核探索灯笼，位置 ({mt.cx},{mt.cy})，双灯得分 {mt.score:.3f}")
            return Target("area", (mt.x, mt.y, mt.tpl.w, mt.tpl.h))

        try:
            sent = send(self.session, version, self.win, self.capture, locate, foreground=True,
                        config={"reset_cursor": [0]} if name == "btn_barrier" else None,
                        audit=lambda pt: self.say(f"导航已按下 {source} → {name}，客户区 {pt}"))
        except TargetChanged as exc:
            self.session.guard(version)
            self.say(f"取消导航 {source} → {name}，{exc}")
            return False
        if sent:
            if name == "exp_back" and source == "map":
                self._expect_dialog_until = time.monotonic() + 8
            elif name == "exp_confirm":
                self._expect_dialog_until = 0
        return sent

    def go_hub(self, max_tries=8):
        """只对已知页面执行导航。未知画面和未经请求的确认框不发送输入。"""
        for _ in range(max_tries):
            version = self.session.checkpoint()
            st = self.state()
            self.session.guard(version)
            if st == "trial":
                raise RuntimeError("检测到英杰试炼，停止导航，请手动返回探索大界面")
            if st == "hub":
                return True
            if self.dry_run:
                return False
            targets = {"chapter": "exp_back", "map": "exp_back", "barrier": "barrier_exit",
                       "courtyard": "exp_courtyard", "dialog": "exp_confirm"}
            if st == "dialog" and time.monotonic() > self._expect_dialog_until:
                self.say("出现未请求的确认框，已停止导航")
                return False
            if st in targets:
                self.say(f"从 {st} 返回探索大界面")
                sent = self.click_tpl(targets[st], st)
                if not sent:
                    self.say("导航复查时界面或目标变化，本次未点击")
            else:
                self.say("当前界面未知，等待重新识别，不发送输入")
            self.session.wait(1.2, version)
        return False

    def _enter(self, target, template):
        for _ in range(3):
            version = self.session.checkpoint()
            st = self.state()
            self.session.guard(version)
            if st == target:
                self.session.wait(.3, version)
                if self.state() == target:
                    return True
                continue
            if st == "trial":
                raise RuntimeError("检测到英杰试炼，已停止，不执行试炼操作")
            if st == "hub" and target == "barrier":
                self.session.wait(.45, version)
                if self.state() != "hub":
                    continue
                self.session.guard(version)
            if st == "hub" and self.click_tpl(template, "hub"):
                # 点击后可能仍有数帧旧页面，等待加载结束，避免重复按下。
                for _ in range(12):
                    self.session.wait(.25, version)
                    current = self.state()
                    if current == "trial":
                        raise RuntimeError("检测到英杰试炼，已停止，不执行试炼操作")
                    if current == target:
                        self.session.wait(.3, version)
                        if self.state() == target:
                            self.say(f"已连续确认目标页面 {target}")
                            return True
            else:
                self.session.wait(.6, version)
        return False

    def read_tickets(self, retries=6):
        seen = []
        for i in range(retries):
            version = self.session.checkpoint()
            st, info = self.diagnose()
            self.session.guard(version)
            seen.append(info.get("count"))
            count = consensus(seen)
            if count is not None:
                return count
            if i + 1 < retries:
                self.session.wait(.25, version)
        self.say(f"券数未确认（{st}，{info.get('why') or seen}）")
        return None

    def _child(self, explore):
        version = self.session.checkpoint()
        child = Bot(EXPLORE_CFG if explore else BARRIER_CFG,
                    max_runs=1 if explore else 0, session=self.session,
                    window=self.win, dry_run=self.dry_run, hotkeys=False,
                    label="探索" if explore else "结界", on_event=self._child_event)
        self.current_bot = child
        try:
            self.session.guard(version)
            rc = child.run()
        finally:
            if child.last_capture is not None:
                self._image = child.last_capture
            self.current_bot = None
            child.close()
            if explore:
                self.explore_rounds += child.runs_done
            else:
                self.barrier_fights += child.runs_done
            self.emit("stats", self.stats())
        self.session.check()
        success = (child.stop_code == "limit" and child.runs_done == 1 if explore
                   else child.stop_code == "no_tickets")
        if rc or not success:
            raise RuntimeError(f"子任务未正常结束：{child.stop_reason or '没有结束状态'}")

    def _preview(self, max_cycles):
        while not self.session.stopped:
            self.session.checkpoint()
            st, info = self.diagnose()
            n = info.get("count")
            plan = "等待画面或券数确认"
            if st == "courtyard":
                plan = "定位探索灯笼，进入探索大界面后读券"
            if n is not None:
                plan = "结界突破" if n > self.ticket_limit else "探索第 28 章"
            self.scans += 1
            self.say(f"[仅识别] 当前={st}  券数={n if n is not None else '未知'}  计划={plan}")
            self.emit("stats", self.stats())
            if max_cycles and self.scans >= max_cycles:
                self.session.stop(f"已完成 {self.scans} 次画面识别，未发送输入", "limit")
                return
            self.session.wait(.8)

    def _run(self, max_cycles):
        if not self.attach():
            raise W.WindowLost("找不到游戏窗口")
        if self.dry_run:
            self._preview(max_cycles)
            return
        if "display" in self.win:
            self.say("MuMu 使用安卓触控，每次按下前核对设备和游戏页面")
        read_errors = 0
        while not self.session.stopped:
            try:
                version = self.session.checkpoint()
                st = self.state()
                if st not in ("hub", "chapter", "barrier"):
                    if not self.go_hub():
                        raise RuntimeError("无法确认探索大界面，请手动检查当前画面")
                    st = "hub"
                count = self.read_tickets()
                self.session.guard(version)
                if count is None:
                    read_errors += 1
                    if read_errors >= 3:
                        raise RuntimeError("连续 3 组读券失败，停止以免切错任务")
                    if st != "hub" and not self.go_hub():
                        raise RuntimeError("读券失败且无法返回大界面")
                    self.session.wait(1, version)
                    continue
                read_errors = 0
                explore = count <= self.ticket_limit
                target, template = (("chapter", "exp_chapter") if explore else ("barrier", "btn_barrier"))
                self.say(f"第 {self.cycles+1} 次大循环，突破券 {count}/30，进入"
                         f"{'探索 28 章' if explore else '结界突破'}")
                if st != target and st != "hub" and not self.go_hub():
                    raise RuntimeError("切换副本前无法确认大界面")
                self.session.guard(version)
                if not self._enter(target, template):
                    raise RuntimeError("未能确认目标界面，停止以免误点")
                self.session.guard(version)
                self._child(explore)
                self.cycles += 1
                self.emit("stats", self.stats())
                if max_cycles and self.cycles >= max_cycles:
                    self.session.stop(f"已完成设定的 {self.cycles} 次大循环", "limit")
                    break
                if not explore and not self.go_hub():
                    raise RuntimeError("结界已结束，未能返回探索大界面")
            except Interrupted:
                self.session.check()

    def run(self, max_cycles=0):
        max_cycles = limits(max_cycles, 0)[0]
        prevent_sleep = False
        try:
            if self.log_file:
                self.log_file.parent.mkdir(parents=True, exist_ok=True)
                self._fp = self.log_file.open("a", encoding="utf-8")
            with self.session.running(self._notice):
                if not self.dry_run:
                    prevent_sleep = bool(ctypes.windll.kernel32.SetThreadExecutionState(0x80000001))
                self.say(f"大循环启动，阈值 >{self.ticket_limit}  "
                         f"{'仅识别' if self.dry_run else '真实点击'}")
                self._run(max_cycles)
        except Interrupted:
            pass
        except KeyboardInterrupt:
            self.stop("Ctrl+C")
        except Exception as exc:
            self.session.stop(f"大循环异常：{exc}", "error")
            if self._image is not None and not self.dry_run:
                try:
                    path = HERE / "captures" / "errors"
                    path.mkdir(parents=True, exist_ok=True)
                    self._image.save(path / f"cycle_{datetime.now():%Y%m%d_%H%M%S}.png")
                except OSError:
                    pass
        finally:
            self.ended = time.monotonic()
            if prevent_sleep:
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            self.say(f"结束：探索 {self.explore_rounds} 轮，结界 {self.barrier_fights} 场，"
                     f"大循环 {self.cycles} 次（{self.stop_reason}）")
            self.emit("stats", self.stats())
            if self._fp:
                self._fp.close()
                self._fp = None
            save_history(HERE, "大循环", self.session, explore=self.explore_rounds,
                         barrier=self.barrier_fights, cycles=self.cycles, scans=self.scans)
        return 2 if self.session.code in ("window", "error") else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-cycles", type=int, default=0)
    parser.add_argument("--max-minutes", type=float, default=0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--ticket-limit", type=int, default=TICKET_LIMIT)
    parser.add_argument("--log")
    args = parser.parse_args()
    try:
        n, minutes = limits(args.max_cycles, args.max_minutes)
    except ValueError as exc:
        parser.error(str(exc))
    logfile = args.log or LOGDIR / f"cycle_{datetime.now():%Y%m%d_%H%M%S}.log"
    return Cycle(args.dry_run, args.ticket_limit, max_minutes=minutes, log_file=logfile).run(n)


if __name__ == "__main__":
    sys.exit(main())
