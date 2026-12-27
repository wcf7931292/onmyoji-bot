"""只读识别。面板预览和诊断不注册热键，不构造输入动作。"""
from pathlib import Path
import json

import vision as V
import wincap as W
from bot import Bot
from courtyard import GameMatcher

BASE = Path(__file__).resolve().parent
LABELS = dict(trial="英杰试炼", hub="探索大界面", chapter="章节页", dialog="确认弹窗", map="探索地图",
              courtyard="庭院", barrier="结界突破", unknown="未识别")


def describe(bot, img):
    g = V.to_gray(img)
    lines = []
    for name, tpl in bot.matcher.templates.items():
        score = bot.matcher.score_only(img, name, gray=g)
        flag = "✔ 命中" if score >= tpl.threshold else ""
        lines.append(f"  {name:<18}{score:>7.3f} / {tpl.threshold:.2f}  {flag}")
    if bot.tickets:
        result = bot.tickets.read(img)
        lines.append(f"  券数 {result.get('count')}，{result.get('digits') or result.get('why')}")
    return lines


def diagnose(config):
    if config == "__cycle__":
        from run_cycle import Cycle
        task = Cycle(dry_run=True, hotkeys=False)
        img = task.capture()
        stage, info = task.diagnose(img)
        count = info.get("count")
        values = info.get("digits") or info.get("why") or "当前画面无券计数"
        lines = [f"大循环 · {LABELS[stage]}",
                 f"突破券 {count if count is not None else '未知'}/30，{values}"]
    else:
        name = "team_leader.json" if config == "__team__" else config
        task = Bot(BASE / "configs" / name, dry_run=True, hotkeys=False)
        img = task.capture()
        lines = describe(task, img)
    return img, lines


class Probes:
    def __init__(self, configs):
        self.specs = []
        self.size = None
        for label, name in configs.items():
            if name.startswith(("__", "team_")):
                continue
            try:
                cfg = json.loads((BASE / "configs" / name).read_text(encoding="utf-8"))
                probe = cfg.get("probe")
                if probe is None and name == "barrier.json":
                    probe = "barrier_title"
                t = next((x for x in cfg["templates"] if x["name"] == probe), cfg["templates"][0])
                self.specs.append((label, t, cfg.get("reference_size", [1282, 722])[0]))
            except (OSError, ValueError, KeyError, IndexError, TypeError):
                continue

    def _best(self, img):
        if img.size != self.size:
            self.matcher = GameMatcher(BASE)
            for label, tpl, reference in self.specs:
                scale = img.width / reference
                roi = tpl.get("roi")
                self.matcher.load(label, tpl["path"], threshold=tpl.get("threshold", .85),
                                  roi=tuple(round(x*scale) for x in roi) if roi else None, scale=scale)
            self.size = img.size
        gray = V.to_gray(img)
        return max(((self.matcher.score_only(img, n, gray), n)
                    for n in self.matcher.templates), default=(0.0, ""))

    def preview(self, config, label, probe):
        if config == "__team__":
            games = W.game_windows()
            if not games:
                raise W.WindowLost("未找到游戏窗口")
            win = games[1 if len(games) > 1 else 0]
            hint = (("双开模式：队长=下窗口 / 队员=上窗口", "ok")
                    if len(games) > 1 else ("双开模式：只找到 1 个客户端", "warn"))
        else:
            win = W.find_window()
            if not win:
                raise W.WindowLost("未找到游戏窗口")
            hint = None
        img = W.capture_bound(win, "print")
        return img, self.frame_hint(config, label, img, hint)

    def frame_hint(self, config, label, img, hint=None):
        """只判断传入的预览帧，不取第二张截图，不修改任务状态。"""
        if config == "__cycle__":
            from run_cycle import Cycle
            from navigation import marker
            if not hasattr(self, "cycle_probe"):
                self.cycle_probe = Cycle(dry_run=True, hotkeys=False)
            stage, result = self.cycle_probe.diagnose(img)
            count = result.get("count")
            tickets = f" · 突破券 {count}/30" if count is not None else ""
            if stage == "unknown" and marker(img, "combat") and marker(img, "speed"):
                return ("当前画面  战斗中", "ok")
            return (f"当前画面  {LABELS[stage]}{tickets}", "warn" if stage == "unknown" else "ok")
        if config != "__team__":
            score, best = self._best(img)
            if best and score >= self.matcher.templates[best].threshold:
                same = best == label
                hint = (f"当前画面：{best}（{score:.2f}）" +
                        (" ✔ 与所选一致" if same else " ⚠ 与所选配置不一致"), "ok" if same else "warn")
            else:
                hint = (f"当前画面：未识别（最佳 {best or '无'} {score:.2f}）", "")
        return hint
