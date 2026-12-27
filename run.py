# -*- coding: utf-8 -*-
"""阴阳师自动代操 —— 主入口。

常用命令:
    python run.py --diagnose                    # 看当前画面识别到什么
    python run.py --dry-run                     # 只识别不点击（先跑这个）
    python run.py --config configs/yuhun.json --max-runs 20
    python run.py --list                        # 列出所有窗口
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# 控制台编码兜底：遇到 GBK 打不出的字符也不崩
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

from runtime import Interrupted, limits
import vision as V         # noqa: E402
import wincap as W         # noqa: E402
from bot import Bot   # noqa: E402


def list_windows() -> None:
    rows = W.list_windows()
    print(f"{'hwnd':>9} {'pid':>7} {'proc':<22} {'size':>11}  title")
    for w in sorted(rows, key=lambda x: -(x["rect"][2] - x["rect"][0])):
        x0, y0, x1, y1 = w["rect"]
        print(f"{w['hwnd']:>9} {w['pid']:>7} {W.proc_name(w['pid']):<22} "
              f"{x1 - x0:>5}x{y1 - y0:<5} at({x0},{y0})  {w['title']}")


def diagnose(bot: Bot, watch: bool = False, rounds: int = 0) -> int:
    from diagnostics import describe

    try:
        with bot.session.running(bot._notice):
            if not bot.attach_window():
                return 2
            n = 0
            while True:
                bot.session.checkpoint()
                t0 = time.monotonic()
                img = bot.capture()
                g = V.to_gray(img)
                print("\n" + "=" * 74)
                print(f"画面 {img.width}x{img.height}   "
                      f"客户区原点 {W.validate(bot.win)[:2]}")
                print(f"{'模板':<20}{'分数':>8}{'阈值':>8}  结果")
                print("\n".join(describe(bot, img)))
                rule, mt = bot.choose(img, g)
                if rule:
                    print(f"识别到规则 {rule.when} → {rule.log_text}（只读）")
                else:
                    print("无规则命中")
                out = os.path.join(HERE, "captures", "diagnose.png")
                os.makedirs(os.path.dirname(out), exist_ok=True)
                V.save_debug(img, out, mt)
                print(f"标注图 {out}  用时 {time.monotonic() - t0:.2f}s")
                n += 1
                if not watch or (rounds and n >= rounds):
                    break
                bot.session.wait(1.0)
    except (Interrupted, KeyboardInterrupt):
        print(bot.session.reason or "诊断结束")
    except (OSError, RuntimeError) as exc:
        print(f"诊断失败：{exc}")
        return 2
    finally:
        bot.close()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="阴阳师自动代操脚本")
    ap.add_argument("-c", "--config", default=os.path.join(HERE, "configs", "yuhun.json"))
    ap.add_argument("--max-runs", type=int, default=0, help="最多刷几轮，0=不限")
    ap.add_argument("--max-minutes", type=float, default=0, help="最多跑几分钟，0=不限")
    ap.add_argument("--dry-run", action="store_true", help="只识别不点击")
    ap.add_argument("--debug", action="store_true", help="保存每次命中的截图")
    ap.add_argument("--diagnose", action="store_true", help="诊断当前画面识别情况")
    ap.add_argument("--watch", action="store_true", help="配合 --diagnose 持续刷新")
    ap.add_argument("--list", action="store_true", help="列出所有窗口后退出")
    ap.add_argument("--interval", type=float, default=None, help="识别间隔秒")
    a = ap.parse_args()

    if a.list:
        list_windows()
        return 0

    try:
        limits(a.max_runs, a.max_minutes)
    except ValueError as exc:
        ap.error(str(exc))
    if a.interval is not None and (not math.isfinite(a.interval) or a.interval <= 0):
        ap.error("识别间隔必须为正数")
    if a.watch:
        a.diagnose = True
    if not os.path.exists(a.config):
        print(f"配置文件不存在: {a.config}")
        return 2

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    logdir = os.path.join(HERE, "logs")
    os.makedirs(logdir, exist_ok=True)
    logfile = os.path.join(logdir, f"run_{ts}.log")

    bot = Bot(a.config, max_runs=a.max_runs, dry_run=a.dry_run or a.diagnose,
              debug=a.debug, log_file=logfile, max_minutes=a.max_minutes)
    if a.interval:
        bot.interval = a.interval

    if a.diagnose:
        return diagnose(bot, watch=a.watch, rounds=a.max_runs)

    print("=" * 74)
    print(f"  阴阳师代操  |  任务: {bot.name}")
    print(f"  热键: F8 暂停/继续    F9 停止")
    print(f"  日志: {logfile}")
    print("=" * 74)
    return bot.run()


if __name__ == "__main__":
    raise SystemExit(main())
