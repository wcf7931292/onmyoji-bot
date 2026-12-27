"""所有入口共用一个运行会话。一个会话只注册一套热键，子任务不消费 STOP。"""
from __future__ import annotations

import json
import math
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


def limits(rounds=0, minutes=0):
    try:
        n = int(str(rounds or 0).strip())
        m = float(minutes or 0)
    except (ValueError, TypeError):
        raise ValueError("轮数需为非负整数，分钟需为非负数") from None
    if n < 0 or m < 0 or not math.isfinite(m * 60):
        raise ValueError("轮数和分钟不能为负数或无穷大")
    return n, m


class Interrupted(Exception):
    """暂停、停止或画面已经过期。本次动作作废。"""


class Session:
    def __init__(self, *, dry_run=False, max_minutes=0, stop_file=None, hotkeys=True):
        self.dry_run = bool(dry_run)
        self.max_minutes = limits(0, max_minutes)[1]
        self.stop_file = Path(stop_file) if stop_file else None
        self.hotkeys = hotkeys
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.cancelled = threading.Event()
        self.closed = threading.Event()
        self.paused = False
        self.version = 0
        self.reason = self.code = ""
        self.started = self.deadline = 0.0
        self._listener = None
        self._notify = None

    @property
    def stopped(self):
        return self.cancelled.is_set()

    def stop(self, reason, code="user"):
        with self.changed:
            if self.stopped:
                return False
            self.reason, self.code = reason, code
            self.version += 1
            self.cancelled.set()
            self.changed.notify_all()
        if self._notify:
            self._notify("控制", reason)
        return True

    def toggle_pause(self):
        with self.changed:
            if self.stopped:
                return False
            self.paused = not self.paused
            self.version += 1
            self.changed.notify_all()
            paused = self.paused
        if self._notify:
            self._notify("暂停", paused)
        return paused

    def check(self):
        if self.deadline and time.monotonic() >= self.deadline:
            self.stop(f"达到时间上限 {self.max_minutes:g} 分钟", "timeout")
        if self.stopped or self.closed.is_set():
            raise Interrupted(self.reason or "任务已结束")

    def guard(self, version=None):
        """在动作边界再次检查。即使暂停后立即恢复也必须重拍。"""
        self.check()
        if self.paused or (version is not None and version != self.version):
            raise Interrupted("控制状态已变化，重新识别")

    def checkpoint(self):
        """暂停期间继续响应热键和截止时间。返回下一帧的版本。"""
        with self.changed:
            self.check()
            while self.paused:
                self.changed.wait(0.1)
                self.check()
            return self.version

    def wait(self, seconds, version=None):
        with self.changed:
            end = time.monotonic() + max(0.0, seconds)
            while True:
                if version is None:
                    self.checkpoint()
                else:
                    self.guard(version)
                left = end - time.monotonic()
                if left <= 0:
                    return
                if self.deadline:
                    left = min(left, max(0.0, self.deadline - time.monotonic()))
                self.changed.wait(left)

    def _check_file(self):
        if self.stop_file and self.stop_file.is_file():
            self.stop("检测到 STOP 文件")
            # 只消费约定的单次 STOP 标志，配置指定的其他文件只读。
            if self.stop_file.name.upper() == "STOP":
                try:
                    self.stop_file.unlink()
                except OSError:
                    pass

    def _watch(self, ready):
        hk = None
        try:
            if self.hotkeys:
                import input as I
                hk = I.Hotkeys()
                ok9 = hk.register("stop", I.VK_F9)
                ok8 = hk.register("pause", I.VK_F8)
                if not (ok8 and ok9) and self._notify:
                    self._notify("日志", f"热键 F8={'可用' if ok8 else '不可用'}，"
                                 f"F9={'可用' if ok9 else '不可用'}，可使用面板或 STOP 文件")
            ready.set()
            while not self.closed.is_set() and not self.stopped:
                self.check()
                self._check_file()
                if hk:
                    for key in hk.poll():
                        if key == "stop":
                            self.stop("用户按 F9")
                        elif key == "pause":
                            self.toggle_pause()
                self.closed.wait(0.04)
        except Interrupted:
            pass
        except Exception as exc:
            self.stop(f"任务控制异常，已停止输入：{exc}", "error")
        finally:
            ready.set()
            if hk:
                hk.unregister_all()

    @contextmanager
    def running(self, notify=None):
        if self.started:
            raise RuntimeError("同一运行会话不能重复启动")
        self._notify = notify
        self.started = time.monotonic()
        if self.max_minutes:
            self.deadline = self.started + 60 * self.max_minutes
        try:
            self._check_file()
            self.check()
            if self.stop_file or self.hotkeys or self.deadline:
                ready = threading.Event()
                self._listener = threading.Thread(target=self._watch, args=(ready,),
                                                  name="task-control", daemon=True)
                self._listener.start()
                if not ready.wait(3):
                    self.stop("任务控制初始化超时", "error")
            self.checkpoint()
            yield self
        finally:
            self.closed.set()
            with self.changed:
                self.changed.notify_all()
            if self._listener and self._listener.is_alive():
                self._listener.join(timeout=2)
            self._notify = None


def save_history(base, name, session, **fields):
    """一次顶层运行一行。历史写入失败不影响停止或退出。"""
    directory = Path(base) / "logs"
    record = {"ended": datetime.now().isoformat(timespec="seconds"), "name": name,
              "dry_run": session.dry_run, "status": session.code, "reason": session.reason,
              "seconds": round(time.monotonic() - session.started, 2) if session.started else 0}
    record.update(fields)
    try:
        directory.mkdir(exist_ok=True)
        with (directory / "history.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        return False
    return True
