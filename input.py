# -*- coding: utf-8 -*-
"""鼠标 / 键盘注入：拟人轨迹 + 区域内随机取点。纯 ctypes，无第三方依赖。

轨迹模型（对齐 winback.py 的做法）::

    human     （默认）二次贝塞尔弧线 + minimum-jerk 速度曲线 + 少量过冲 + 亚像素手抖
    windmouse BenLand100 WindMouse：重力拉向目标 + 随机风力 + 限速 + 临近收力
    linear    直线（调试用）

点击模型：
    * 目标点默认在「命中模板的矩形」内随机取，离边缘留 area_inset 的比例，
      所以按钮挪了、UI 缩放变了也照样点在按钮里，而不是死点中心；
    * 从「决定点」到「按下」的总耗时锁在 pre_click_total 区间里（移动和犹豫共用这份预算），
      不是「移动耗时 + 犹豫耗时」各自叠加；
    * 按下时长随机；点完按概率把光标丢到别处，避免光标一直停在按钮上。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from contextlib import contextmanager
from copy import deepcopy
import math
import random
import threading
import time

from runtime import Interrupted

# 双开时两个 Bot 跑在同一个进程里，点击必须串行
# （两边都要抢前台，同时点会互相打断；截图可以并行，点击不行）
CLICK_LOCK = threading.Lock()

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

ULONG_PTR = ctypes.c_size_t

# ---- 鼠标事件标志 ----
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

# ---- 虚拟屏幕度量 ----
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79

# ---- 热键 ----
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x1, 0x2, 0x4, 0x8
WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


INPUT_MOUSE, INPUT_KEYBOARD, INPUT_HARDWARE = 0, 1, 2


_local = threading.local()
user32.GetForegroundWindow.restype = wt.HWND
user32.SendInput.argtypes = (wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wt.UINT


def _sleep(seconds):
    if hasattr(_local, "session"):
        _local.session.wait(seconds, _local.version)
    else:
        time.sleep(seconds)


def _transmit(inp):
    if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
        raise OSError("Windows 未接受输入事件")


def _send(inp: INPUT) -> None:
    # 松开必须成功执行，暂停或停止后禁止新的移动和按下。
    up = (bool(inp.mi.dwFlags & (MOUSEEVENTF_LEFTUP | MOUSEEVENTF_RIGHTUP))
          if inp.type == INPUT_MOUSE else bool(inp.ki.dwFlags & 2))
    if up or not hasattr(_local, "session"):
        _transmit(inp)
        return
    session = _local.session
    session.guard(_local.version)
    press = inp.type == INPUT_KEYBOARD or bool(inp.mi.dwFlags & (MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_RIGHTDOWN))
    if press:
        _local.before_press()
    with session.lock:
        session.guard(_local.version)
        if session.dry_run:
            raise Interrupted("仅识别模式禁止输入")
        point = get_cursor() if press and inp.type == INPUT_MOUSE else None
        _local.verify(point)
        if point and _local.target is not None and math.dist(point, _local.target) > 5:
            raise RuntimeError("光标位置已改变，取消本次操作")
        _transmit(inp)
        if press:
            _local.on_sent()


def _mouse_input(flags: int, x: int | None = None, y: int | None = None) -> INPUT:
    mi = MOUSEINPUT(0, 0, 0, flags, 0, 0)
    if x is not None and y is not None:
        vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
        vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
        mi.dx = int(round((x - vx) * 65535.0 / max(vw - 1, 1)))
        mi.dy = int(round((y - vy) * 65535.0 / max(vh - 1, 1)))
        mi.dwFlags |= MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    return INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=mi))


def move_to(x: int, y: int) -> None:
    _send(_mouse_input(MOUSEEVENTF_MOVE, x, y))


def get_cursor() -> tuple[int, int]:
    pt = wt.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


# ---------------------------------------------------------------- 拟人化参数
HUMAN: dict = {
    "mouse": "human",            # human | windmouse | linear
    "area_inset": 0.30,          # 区域内取点时离边缘的余量（0.3 = 只用中间 40%）
    "offset_radius": 3,          # 没给区域时，以目标点为圆心的随机半径
    "pre_click_total": (0.45, 1.15),   # 决定点 → 按下 的总耗时
    "move_ratio": (0.55, 0.85),  # 上面这份预算里，多少比例分给「移动」
    "press_ms": (60, 180),       # 按住时长
    "step_delay": (0.006, 0.013),
    "bow_range": (0.015, 0.06),  # 弧线侧向偏移 = 距离 × 这个比例
    "duration_range": (0.15, 0.65),
    "max_jump": 60.0,            # 单步最大位移，卡顿时也不会瞬移
    "reset_cursor": (0.7, 150.0, 550.0),        # 点完挪开光标：概率, 最小距离, 最大距离
    "reset_area_frac": (0.5, 0.0, 0.5, 1.0),    # 挪到客户区右半边（挑战按钮在右下）
    "wind": {"G_0": 12.0, "W_0": 1.5, "M_0": 20.0, "D_0": 30.0},
}


_DEFAULT_HUMAN = deepcopy(HUMAN)


@contextmanager
def controlled(session, version, verify, before_press, config, on_sent):
    """调用者持有 CLICK_LOCK。仅在这一条动作内使用对应副本的参数。"""
    global HUMAN
    previous = HUMAN
    HUMAN = deepcopy(_DEFAULT_HUMAN)
    try:
        configure(config)
        _local.session, _local.version = session, version
        _local.verify, _local.before_press, _local.target = verify, before_press, None
        _local.on_sent = on_sent
        yield
    finally:
        _local.__dict__.clear()
        HUMAN = previous


def configure(cfg: dict | None) -> None:
    """用配置里的 humanize 段覆盖默认值。"""
    if not cfg:
        return
    for k, v in cfg.items():
        if k in ("pre_click_total", "move_ratio", "press_ms", "step_delay",
                 "bow_range", "duration_range", "reset_cursor", "reset_area_frac"):
            HUMAN[k] = tuple(float(x) for x in v)
        elif k == "wind" and isinstance(v, dict):
            HUMAN["wind"].update({kk: float(vv) for kk, vv in v.items()})
        else:
            HUMAN[k] = v


def random_point_in(rect: tuple[int, int, int, int], inset: float | None = None
                    ) -> tuple[float, float]:
    """在矩形内随机取一点，四边各留 inset 比例。"""
    x, y, w, h = rect
    i = HUMAN["area_inset"] if inset is None else inset
    i = max(0.0, min(0.45, float(i)))
    mx, my = w * i, h * i
    return (x + mx + random.random() * max(1.0, w - 2 * mx),
            y + my + random.random() * max(1.0, h - 2 * my))


# ---------------------------------------------------------------- 轨迹
def _step_clamp(px: float, py: float, x: float, y: float) -> tuple[float, float, float]:
    """限制单步位移，避免卡顿导致「一闪就到」。"""
    max_jump = float(HUMAN.get("max_jump", 60.0))
    jx, jy = x - px, y - py
    jd = math.hypot(jx, jy)
    if jd > max_jump:
        f = max_jump / jd
        return px + jx * f, py + jy * f, jd
    return x, y, jd


def human_move(sx: float, sy: float, dx: float, dy: float,
               duration: float | None = None) -> dict:
    """二次贝塞尔 + minimum-jerk 速度曲线 + 过冲 + 亚像素手抖。"""
    dist = math.hypot(dx - sx, dy - sy)
    t_start = time.monotonic()
    if dist < 3:
        move_to(int(round(dx)), int(round(dy)))
        return {"dist": round(dist, 1), "steps": 1, "seconds": 0.0, "style": "human"}

    ux, uy = (-(dy - sy) / dist, (dx - sx) / dist)

    if random.random() < 0.25:
        bow = 0.0
    else:
        bow = dist * random.uniform(*HUMAN["bow_range"]) * random.choice((-1.0, 1.0))
    cap = max(6.0, min(60.0, dist * 0.06))
    bow = max(-cap, min(cap, bow))
    cx = (sx + dx) / 2.0 + ux * bow * 2.0
    cy = (sy + dy) / 2.0 + uy * bow * 2.0

    if duration is None:
        lo, hi = HUMAN["duration_range"]
        duration = min(hi, max(lo, 0.10 + dist / 2200.0)) * random.uniform(0.85, 1.2)
        deadline = None
    else:
        # 长距离必须给足时间，否则就是「瞬移」
        floor = min(1.2, dist / 2600.0)
        duration = max(float(duration), floor) * random.uniform(0.97, 1.03)
        deadline = t_start + duration

    over = random.uniform(0.01, 0.05) if random.random() < 0.35 else 0.0
    amp = random.uniform(0.0, 0.8)
    ph = random.uniform(0.0, math.tau)
    freq = random.uniform(0.6, 1.6)
    tick = random.uniform(*HUMAN["step_delay"])

    px_, py_ = float(sx), float(sy)
    steps = 0
    while True:
        t = (time.monotonic() - t_start) / duration
        t = 1.0 if t > 1.0 else t
        e = 10.0 * t ** 3 - 15.0 * t ** 4 + 6.0 * t ** 5      # minimum-jerk
        if over:
            e *= 1.0 + over * math.sin(math.pi * t)
        mt = 1.0 - e
        x = mt * mt * sx + 2.0 * mt * e * cx + e * e * dx
        y = mt * mt * sy + 2.0 * mt * e * cy + e * e * dy
        if amp > 0 and t < 0.99:
            w = math.sin(t * math.pi * freq * 2.0 + ph) * amp * (1.0 - t)
            x += ux * w
            y += uy * w
        x, y, _ = _step_clamp(px_, py_, x, y)
        move_to(int(round(x)), int(round(y)))
        px_, py_ = x, y
        steps += 1
        if math.hypot(dx - px_, dy - py_) < 1.5 and t >= 0.98:
            break
        if steps > 600:
            break
        if deadline is None:
            _sleep(tick * random.uniform(0.8, 1.25))
        else:
            remain = deadline - time.monotonic()
            _sleep(min(remain, tick * random.uniform(0.8, 1.25)) if remain > 0.002
                       else max(0.004, tick * 0.7))
    return {"dist": round(dist, 1), "steps": steps,
            "seconds": round(time.monotonic() - t_start, 3), "style": "human"}


def windmouse_move(sx: float, sy: float, dx: float, dy: float,
                   max_steps: int = 400) -> dict:
    """BenLand100 WindMouse：路径是随机游走出来的，比固定曲线更难被轨迹分析认出来。"""
    W = HUMAN["wind"]
    cx, cy = float(sx), float(sy)
    vx = vy = wx = wy = 0.0
    sqrt3, sqrt5 = math.sqrt(3.0), math.sqrt(5.0)
    g = W["G_0"] * random.uniform(0.8, 1.25)
    w = W["W_0"] * random.uniform(0.6, 1.5)
    m0 = W["M_0"] * random.uniform(0.8, 1.2)
    d0 = W["D_0"] * random.uniform(0.7, 1.4)

    total = math.hypot(dx - sx, dy - sy)
    if total > 1e-6:
        lux, luy = (-(dy - sy) / total, (dx - sx) / total)
    else:
        lux = luy = 0.0
    dev_cap = max(8.0, min(70.0, total * 0.07))

    steps = 0
    t_start = time.monotonic()
    tick = random.uniform(*HUMAN["step_delay"])
    while steps < max_steps:
        dist = math.hypot(dx - cx, dy - cy)
        if dist < 1.0:
            break
        w_mag = min(w, dist)
        if dist >= d0:
            wx = wx / sqrt3 + (2.0 * random.random() - 1.0) * w_mag / sqrt5
            wy = wy / sqrt3 + (2.0 * random.random() - 1.0) * w_mag / sqrt5
        else:
            wx /= 4.0
            wy /= 4.0
            m0 = 3.0 + random.random() * 3.0 if m0 < 3.0 else m0 / sqrt5
        vx += wx + g * (dx - cx) / dist
        vy += wy + g * (dy - cy) / dist
        v_mag = math.hypot(vx, vy)
        if v_mag > m0:
            clip = m0 / 2.0 + random.random() * m0 / 2.0
            vx, vy = vx / v_mag * clip, vy / v_mag * clip
        cx += vx
        cy += vy
        dev = (cx - sx) * lux + (cy - sy) * luy
        if abs(dev) > dev_cap:
            over = abs(dev) - dev_cap
            sign = 1 if dev > 0 else -1
            cx -= lux * over * sign
            cy -= luy * over * sign
        move_to(int(round(cx)), int(round(cy)))
        steps += 1
        _sleep(tick * random.uniform(0.7, 1.3))
    move_to(int(round(dx)), int(round(dy)))
    return {"dist": round(total, 1), "steps": steps,
            "seconds": round(time.monotonic() - t_start, 3), "style": "windmouse"}


def hover(x: int, y: int, budget: float | None = None) -> dict:
    """只移动不点击。"""
    sx, sy = get_cursor()
    mode = str(HUMAN.get("mouse", "human")).lower()
    if mode == "linear":
        move_to(x, y)
        return {"style": "linear"}
    if mode == "windmouse":
        return windmouse_move(sx, sy, x, y)
    if budget is None:
        lo, hi = HUMAN["pre_click_total"]
        budget = random.uniform(lo, hi) * random.uniform(*HUMAN["move_ratio"])
    return human_move(sx, sy, x, y, duration=budget)


# ---------------------------------------------------------------- 点击
def click(x: float | None = None, y: float | None = None, *,
          area: tuple[int, int, int, int] | None = None,
          client_rect: tuple[int, int, int, int] | None = None,
          inset: float | None = None,
          budget: float | None = None) -> dict:
    """左键点击。

    area        —— 屏幕坐标矩形 (x, y, w, h)，在区域内随机取点（推荐，按钮挪位也点得准）。
    x, y        —— 没给 area 时用的目标点，会在 offset_radius 内再抖一下。
    client_rect —— 客户区屏幕矩形，用来把点完的光标挪走（不给就不挪）。
    """
    if area is not None:
        tx, ty = random_point_in(area, inset)
    else:
        if x is None or y is None:
            raise ValueError("click 需要 area 或 (x, y)")
        tx, ty = float(x), float(y)
        r = float(HUMAN.get("offset_radius", 0) or 0)
        if r > 0:
            ang = random.uniform(0.0, math.tau)
            rad = r * math.sqrt(random.random())
            tx += rad * math.cos(ang)
            ty += rad * math.sin(ang)

    if budget is None:
        lo, hi = HUMAN["pre_click_total"]
        budget = random.uniform(lo, hi)

    t0 = time.monotonic()
    sx, sy = get_cursor()
    move_budget = budget * random.uniform(*HUMAN["move_ratio"])
    mode = str(HUMAN.get("mouse", "human")).lower()
    if mode == "linear":
        move_to(int(round(tx)), int(round(ty)))
    elif mode == "windmouse":
        windmouse_move(sx, sy, tx, ty)
    else:
        human_move(sx, sy, tx, ty, duration=move_budget)

    # 预算剩下的部分当作「按下前的犹豫」，不是额外叠加
    remain = budget - (time.monotonic() - t0)
    if remain > 0.01:
        _sleep(remain * random.uniform(0.55, 1.0))
    # 到位后至少停一下再按：部分界面（结界突破）在光标刚停下时那一下点击会丢
    _sleep(random.uniform(0.09, 0.20))

    hold = random.uniform(*HUMAN["press_ms"]) / 1000.0
    _local.target = tx, ty
    _send(_mouse_input(MOUSEEVENTF_LEFTDOWN))
    try:
        _sleep(max(0.02, hold))
    finally:
        _send(_mouse_input(MOUSEEVENTF_LEFTUP))

    info = {"x": int(round(tx)), "y": int(round(ty)),
            "budget": round(budget, 3), "hold_ms": int(hold * 1000)}

    # 点完把光标丢到别处：真人不会让光标停在按钮上
    rc = HUMAN.get("reset_cursor") or (0.0,)
    if client_rect and rc and random.random() < float(rc[0]):
        cx, cy, cw, ch = client_rect
        fx, fy, fw, fh = HUMAN.get("reset_area_frac", (0.5, 0.0, 0.5, 1.0))
        ax, ay = cx + cw * fx, cy + ch * fy
        aw, ah = cw * fw, ch * fh
        min_d = float(rc[1]) if len(rc) > 1 else 100.0
        max_d = float(rc[2]) if len(rc) > 2 else 550.0
        rx = ry = 0.0
        for _ in range(24):
            rx = ax + 20 + random.random() * max(1.0, aw - 40)
            ry = ay + 20 + random.random() * max(1.0, ah - 40)
            d = math.hypot(rx - tx, ry - ty)
            if min_d <= d <= max_d:
                break
        else:
            rx = ry = None
        if rx is not None:
            _sleep(random.uniform(0.05, 0.18))
            hover(int(rx), int(ry))
            info["reset_to"] = (int(rx), int(ry))
    return info


def drag(x1: int, y1: int, x2: int, y2: int, *, steps: int | None = None,
         hold: tuple[float, float] = (0.06, 0.12),
         step_delay: tuple[float, float] = (0.012, 0.03),
         settle: tuple[float, float] = (0.25, 0.45)) -> dict:
    """按住左键拖动（探索地图平移用）。

    拖动和点击要严格区分：先按住 → 分步移动 → 停一下再松开。
    路径做二次贝塞尔弯曲、速度做随机加减速、步数每次不同，
    避免"固定直线 + 固定步数"的机械痕迹被判成脚本。
    """
    if steps is None:
        steps = random.randint(13, 27)
    mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    length = math.hypot(x2 - x1, y2 - y1) or 1.0
    px, py = -(y2 - y1) / length, (x2 - x1) / length   # 垂直方向
    bow = random.uniform(-0.10, 0.10) * length          # 弧度随机
    cx_, cy_ = mx + px * bow, my + py * bow

    hover(x1, y1)
    _sleep(random.uniform(0.06, 0.16))
    _local.target = x1, y1
    _send(_mouse_input(MOUSEEVENTF_LEFTDOWN, x1, y1))
    try:
        _sleep(random.uniform(*hold))
        for i in range(1, steps + 1):
            t = i / steps
            e = t * t * (3 - 2 * t)
            # 二次贝塞尔
            bx = (1 - e) ** 2 * x1 + 2 * (1 - e) * e * cx_ + e ** 2 * x2
            by = (1 - e) ** 2 * y1 + 2 * (1 - e) * e * cy_ + e ** 2 * y2
            move_to(int(round(bx)), int(round(by)))
            _sleep(random.uniform(*step_delay))
        _sleep(random.uniform(*settle))
    finally:
        _send(_mouse_input(MOUSEEVENTF_LEFTUP))
    _sleep(random.uniform(0.25, 0.5))
    return {"from": (x1, y1), "to": (x2, y2), "steps": steps, "bow": round(bow, 1)}


def double_click(x: int, y: int, gap: tuple[float, float] = (0.06, 0.11)) -> None:
    click(x, y, budget=0.05)
    _sleep(random.uniform(*gap))
    _send(_mouse_input(MOUSEEVENTF_LEFTDOWN))
    try:
        _sleep(random.uniform(0.04, 0.08))
    finally:
        _send(_mouse_input(MOUSEEVENTF_LEFTUP))


def key(vk: int, hold: tuple[float, float] = (0.03, 0.07)) -> None:
    down = INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=KEYBDINPUT(vk, 0, 0, 0, 0)))
    up = INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(
        ki=KEYBDINPUT(vk, 0, 0x0002, 0, 0)))  # KEYEVENTF_KEYUP
    _send(down)
    try:
        _sleep(random.uniform(*hold))
    finally:
        _send(up)


# 常用虚拟键
VK_ESCAPE = 0x1B
VK_RETURN = 0x0D
VK_SPACE = 0x20
VK_F8, VK_F9, VK_F10, VK_F12 = 0x77, 0x78, 0x79, 0x7B


def foreground(hwnd: int) -> bool:
    """把窗口切到前台并置顶。"""
    SW_RESTORE = 9
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    cur = kernel32.GetCurrentThreadId()
    fg = user32.GetForegroundWindow()
    tp = user32.GetWindowThreadProcessId(fg, None)
    attached = False
    if tp and tp != cur:
        attached = bool(user32.AttachThreadInput(tp, cur, True))
    try:
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(tp, cur, False)
    _sleep(0.12)
    return user32.GetForegroundWindow() == hwnd


class Hotkeys:
    """注册并轮询全局热键（不需要额外消息循环线程）。"""

    def __init__(self) -> None:
        self._map: dict[int, str] = {}
        self._ids: dict[str, int] = {}
        self._next = 1

    def register(self, name: str, vk: int, mods: int = 0) -> bool:
        hid = self._next
        self._next += 1
        ok = user32.RegisterHotKey(None, hid, mods | 0x4000, vk)
        if ok:
            self._map[hid] = name
            self._ids[name] = hid
        return bool(ok)

    def unregister_all(self) -> None:
        for hid in self._map:
            user32.UnregisterHotKey(None, hid)
        self._map.clear()
        self._ids.clear()

    def poll(self) -> list[str]:
        """返回本次轮询内触发的热键名列表。"""
        hits: list[str] = []
        msg = wt.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            if msg.message == WM_HOTKEY:
                n = self._map.get(int(msg.wParam))
                if n:
                    hits.append(n)
            else:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        return hits
