"""用户桌面上的只读自检。只用窗口截图和识别，不调用任务运行与输入模块的操作。"""
from __future__ import annotations

import os
import json
from datetime import datetime
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import wincap as W
import vision as V
from bot import Bot
from run_cycle import Cycle
from diagnostics import LABELS


def examine(win):
    cycle = Cycle(dry_run=True, hotkeys=False)
    cycle.win = win.copy()
    states, counts, durations = [], [], []
    for _ in range(5):
        frame = cycle.capture()
        t = time.perf_counter()
        st, result = cycle.diagnose(frame)
        durations.append((time.perf_counter() - t) * 1000)
        states.append(LABELS[st])
        counts.append(result.get("count"))
        time.sleep(.15)
    summary = dict(size=frame.size, states=states, tickets=counts,
                   median_ms=round(statistics.median(durations), 1), matches={})
    if "display" in win:
        summary.update(client="MuMu 安卓", size=W.validate(win)[2:], recognition_size=frame.size)
    gray = V.to_gray(frame)
    for path in sorted((ROOT / "configs").glob("*.json")):
        if path.name.startswith("_"):
            continue
        bot = Bot(path, dry_run=True, hotkeys=False)
        bot._maybe_rescale(*frame.size)
        rule, mt = bot.choose(frame, gray)
        if rule:
            summary["matches"][path.name] = [rule.when, round(mt.score, 3)]
    return summary


def main():
    if sys.stdout is not None:
        sys.stdout.reconfigure(errors="replace")
    print("只读自检开始。只读取游戏客户区，不点击、不切换前台、不保存画面。")
    report = {"time": datetime.now().isoformat(timespec="seconds"), "windows": []}
    try:
        games = W.game_windows()
        if not games:
            report["error"] = "当前桌面未发现可见的游戏窗口"
        for win in games:
            try:
                report["windows"].append(examine(win))
            except Exception as exc:
                report["windows"].append({"error": str(exc)})
    except Exception as exc:
        report["error"] = str(exc)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    mumu = os.getenv("ONMYOJI_CLIENT", "").lower() == "mumu"
    out = ROOT / "logs" / ("client_check_mumu.json" if mumu else "client_check.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    print(f"检测结果已保存到 logs/{out.name}")
    return 2 if "error" in report or any("error" in w for w in report["windows"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
