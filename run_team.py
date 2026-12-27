"""双开共用一组暂停、停止及截止时间。按窗口初始位置绑定队员和队长。"""
from __future__ import annotations

import argparse
import threading
from datetime import datetime
from pathlib import Path

import wincap as W
from bot import Bot, log
from runtime import Session, Interrupted, limits, save_history

HERE = Path(__file__).resolve().parent


class Team:
    def __init__(self, leader=None, member=None, *, max_runs=0, max_minutes=0,
                 dry_run=False, on_event=None, hotkeys=True, prefix="team"):
        self.max_runs, minutes = limits(max_runs, max_minutes)
        self.on_event = on_event
        self.session = Session(dry_run=dry_run, max_minutes=minutes, stop_file=HERE / "STOP",
                               hotkeys=hotkeys)
        self.dry_run = dry_run
        self.leader_config = leader or HERE / "configs/team_leader.json"
        self.member_config = member or HERE / "configs/team_member.json"
        self.prefix = prefix
        self.leader = self.member = None

    @property
    def paused(self):
        return self.session.paused

    @property
    def stop_reason(self):
        return self.session.reason

    @property
    def last_capture(self):
        return self.leader.last_capture if self.leader else None

    def stats(self):
        return self.leader.stats() if self.leader else {}

    def stop(self, reason):
        self.session.stop(reason)

    def toggle_pause(self):
        return self.session.toggle_pause()

    def _emit(self, event, value):
        if self.on_event:
            self.on_event(event, value)

    def _member_event(self, event, value):
        if event == "log":
            self._emit(event, value)

    def _notice(self, event, value):
        if event == "暂停":
            self._emit("pause", value)
            value = "双开已暂停" if value else "双开已继续"
        self._emit("log", value)
        log(value)

    def _worker(self, bot):
        try:
            self.session.checkpoint()
            rc = bot.run()
            code = bot.stop_code or ("error" if rc else "done")
            self.session.stop(f"{bot.label}结束：{bot.stop_reason or '已退出'}", code)
        except Interrupted:
            pass
        except Exception as exc:
            self.session.stop(f"{bot.label}异常：{exc}", "error")

    def _bind(self):
        games = W.game_windows()
        if len(games) < 2:
            raise W.WindowLost(f"双开需要两个游戏客户端，当前只有 {len(games)} 个")
        folder = HERE / "logs"
        folder.mkdir(exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        shared = dict(session=self.session, dry_run=self.dry_run, hotkeys=False)
        self.leader = Bot(self.leader_config, max_runs=self.max_runs, label="队长",
                          log_file=folder / f"{self.prefix}_leader_{ts}.log",
                          on_event=self._emit, **shared)
        self.member = Bot(self.member_config, label="队员",
                          log_file=folder / f"{self.prefix}_member_{ts}.log",
                          on_event=self._member_event, **shared)
        for bot, default in ((self.leader, 1), (self.member, 0)):
            idx = int(bot.cfg.get("window_index", default))
            if not 0 <= idx < len(games):
                raise W.WindowLost(f"{bot.label}窗口序号 {idx} 无效")
            bot.initial_window = games[idx].copy()
            W.validate(bot.initial_window)
        if self.leader.initial_window["hwnd"] == self.member.initial_window["hwnd"]:
            raise W.WindowLost("不能将队长和队员绑定到同一窗口")

    def run(self):
        threads = []
        try:
            with self.session.running(self._notice):
                self._bind()
                for bot in (self.member, self.leader):
                    self.session.checkpoint()
                    t = threading.Thread(target=self._worker, args=(bot,), name=bot.label)
                    t.start()
                    threads.append(t)
                while any(t.is_alive() for t in threads):
                    for t in threads:
                        t.join(.1)
        except Interrupted:
            pass
        except KeyboardInterrupt:
            self.stop("Ctrl+C")
        except Exception as exc:
            self.session.stop(f"双开启动失败：{exc}", "error")
        finally:
            if not self.session.stopped:
                self.session.stop("双开任务已结束", "done")
            for thread in threads:
                thread.join()
            for bot in (self.leader, self.member):
                if bot is not None:
                    bot.close()
            self._emit("stats", self.stats())
            self._emit("log", self.stop_reason)
            log(self.stop_reason)
            save_history(HERE, "双开御魂副本", self.session,
                         completed=self.stats().get("runs_done", 0),
                         started=self.stats().get("runs", 0),
                         leader_clicks=self.leader.clicks if self.leader else 0,
                         member_clicks=self.member.clicks if self.member else 0)
        return 2 if self.session.code in ("window", "error") else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--leader")
    parser.add_argument("--member")
    parser.add_argument("--max-runs", type=int, default=0, help="队长完成轮数")
    parser.add_argument("--max-minutes", type=float, default=0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--ask", action="store_true", help="交互输入轮数")
    args = parser.parse_args()
    if args.ask:
        args.max_runs = input("How many rounds? (0 = unlimited, Enter = 10): ").strip() or "10"
    del args.ask
    try:
        team = Team(**vars(args))
    except ValueError as exc:
        parser.error(str(exc))
    return team.run()


if __name__ == "__main__":
    raise SystemExit(main())
