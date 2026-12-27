"""一次尝试只有进入下一阶段后才算开战，有结算证据并返回起点才算完成。"""
from dataclasses import dataclass


@dataclass
class Rounds:
    mode: str
    attempts: int = 0
    started: int = 0
    done: int = 0
    pending: bool = False
    active: bool = False
    settled: bool = False
    boss_sent: bool = False
    boss_done: bool = False
    back_sent: bool = False
    boss_left: bool = False
    boss_reward: bool = False

    @classmethod
    def from_rules(cls, rules):
        names = {r.when for r in rules}
        if {"btn_attack", "barrier_title"} <= names:
            mode = "barrier"
        elif {"exp_enter", "exp_map"} <= names:
            mode = "explore"
        else:
            mode = "regular"
        return cls(mode)

    def sent(self, rule):
        if rule.count_as == "run":
            if self.active:
                raise RuntimeError("上一轮结算尚未确认")
            self.attempts += 1
            self.pending = True
            self.boss_sent = self.boss_reward = self.boss_left = self.boss_done = self.back_sent = False
        if rule.mark == "boss":
            self.boss_sent = True
            self.boss_left = False
        elif rule.mark == "back":
            self.back_sent = True

    def observe(self, rule):
        """只处理可解释的画面证据。普通按钮消失、拖动、空白帧均不计数。"""
        name = rule.when
        reward = name == "txt_continue" or name.startswith("btn_victory")
        if self.mode == "explore":
            entry = name in ("exp_map", "exp_monster", "exp_boss", "exp_boss_ring")
        else:
            entry = name in ("btn_ready", "btn_yuling_ready", "btn_start_battle") or reward
        if self.pending and entry:
            self.pending = False
            self.active = True
            self.started += 1
        if self.mode == "explore":
            if self.boss_sent and reward:
                self.boss_reward = True
            if self.boss_reward and rule.mark == "boss":
                # 结算后首领仍在，不能退出本章。
                self.boss_reward = self.boss_sent = self.boss_left = False
            returned = name in ("exp_enter", "exp_chapter")
            if self.boss_sent and ((self.boss_reward and (name == "exp_map" or returned))
                                   or (self.boss_left and returned)):
                self.boss_done = True
                self.boss_sent = self.boss_reward = False
            if self.active and self.boss_done:
                self.settled = True
        elif self.active and reward:
            self.settled = True
        home = name == "barrier_title" if self.mode == "barrier" else rule.count_as == "run"
        if self.mode == "explore" and name == "exp_chapter":
            home = True
        if home and self.active and self.settled:
            self.done += 1
            self.active = self.settled = False
            return True
        return False
