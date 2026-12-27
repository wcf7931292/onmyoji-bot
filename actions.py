"""将规则的目标限定到一个已经绑定的游戏窗口。"""
from __future__ import annotations

from dataclasses import dataclass

import input as I
import wincap as W
from runtime import Interrupted


class TargetChanged(RuntimeError):
    """复查期间目标已消失或移动，本次没有按下。"""


@dataclass(frozen=True)
class Target:
    kind: str
    coords: tuple

    def fits(self, width, height):
        if self.kind == "key":
            return bool(self.coords and self.coords[0])
        x, y, *rest = self.coords
        if not (0 <= x < width and 0 <= y < height):
            return False
        if self.kind == "area":
            w, h = rest
            return 0 < w <= width - x and 0 < h <= height - y
        if self.kind == "drag":
            return 0 <= rest[0] < width and 0 <= rest[1] < height
        return self.kind == "point"

    def physical(self, size, screen):
        if self.kind == "key" or size == screen:
            return self
        if not self.fits(*size):
            raise RuntimeError("目标在识别画面之外")
        coords = tuple(round(v * screen[i % 2] / size[i % 2]) for i, v in enumerate(self.coords))
        return Target(self.kind, coords)

    def accepts(self, x, y):
        tx, ty, *rest = self.coords
        if self.kind == "area":
            return tx <= x < tx + rest[0] and ty <= y < ty + rest[1]
        return abs(tx - x) <= 6 and abs(ty - y) <= 6


def send(session, version, win, capture, locate, *, foreground=False, config=None, audit=None):
    """locate(新截图) 返回当前有效目标，None 表示跳过。任何复查异常都中止。"""
    session.guard(version)
    if session.dry_run:
        return False
    while not I.CLICK_LOCK.acquire(timeout=0.05):
        session.guard(version)
    sent = False
    pressed = None

    def committed():
        nonlocal sent
        sent = True

    try:
        session.guard(version)
        rect = W.validate(win)
        cx, cy, cw, ch = rect

        def verify(point=None):
            nonlocal pressed
            if point is not None:
                pressed = (point[0] - cx, point[1] - cy)
            if not W.safe_target(win, rect, point):
                raise RuntimeError("游戏失焦、移动或目标被遮挡，跳过操作")

        def resolve():
            return locate(capture())

        def before_press():
            session.guard(version)
            verify()
            latest = resolve()
            if latest is None or latest.kind != target.kind or not latest.fits(cw, ch):
                raise TargetChanged(f"按下前复核失败，原目标 {target}，复核目标 {latest}")
            if latest.kind != "key":
                x, y = I.get_cursor()
                if not latest.accepts(x - cx, y - cy):
                    raise TargetChanged(f"鼠标落点 {(x-cx, y-cy)} 超出目标 {latest.coords}，原目标 {target.coords}，窗口 {rect}")

        if "display" in win:
            from mumu_touch import touch
            pressed = touch(win, rect, capture, locate, session, version, config)
            sent = pressed is not None
            return sent
        with I.controlled(session, version, verify, before_press, config, committed):
            if W.user32.GetForegroundWindow() != win["hwnd"]:
                session.guard(version)
                if not foreground or not I.foreground(win["hwnd"]):
                    raise RuntimeError("请将游戏切到前台，本次未发送输入")
            session.guard(version)
            verify()
            target = resolve()
            if target is None:
                return False
            if not target.fits(cw, ch):
                raise RuntimeError("动作坐标超出客户区，已取消")
            session.guard(version)
            verify()
            if target.kind == "key":
                I.key(target.coords[0])
            else:
                x, y, *rest = target.coords
                if target.kind == "area":
                    I.click(area=(cx + x, cy + y, *rest), client_rect=rect)
                elif target.kind == "point":
                    I.click(cx + x, cy + y, client_rect=rect)
                elif target.kind == "drag":
                    I.drag(cx + x, cy + y, cx + rest[0], cy + rest[1])
        return sent
    except (Interrupted, RuntimeError):
        if sent:
            # 按下后暂停或画面变化，输入已经发生，调用者必须等返回画面确认。
            return True
        raise
    finally:
        I.CLICK_LOCK.release()
        if sent and audit and pressed is not None:
            audit(pressed)
