# -*- coding: utf-8 -*-
"""窗口查找与截图（Win32 / GDI 实现）。

不依赖 pywin32，仅用 ctypes + Pillow。
"""
from __future__ import annotations

import ctypes
import os
import ctypes.wintypes as wt
import time

from PIL import Image

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

# ---------- DPI ----------
try:
    ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)  # PER_MONITOR_AWARE
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long), ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


def _types(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype = result
    fn.argtypes = args


# 64 位 Python 下 ctypes 默认 c_int 会截断原生指针。
_H, _I, _P = wt.HANDLE, ctypes.c_int, ctypes.c_void_p
_types(kernel32, "OpenProcess", _H, wt.DWORD, wt.BOOL, wt.DWORD)
_types(kernel32, "QueryFullProcessImageNameW", wt.BOOL, _H, wt.DWORD, wt.LPWSTR, _P)
_types(kernel32, "CloseHandle", wt.BOOL, _H)
for _name in ("GetWindowDC", "GetDC"):
    _types(user32, _name, _H, _H)
for _name in ("IsWindow", "IsWindowVisible", "IsIconic", "IsHungAppWindow"):
    _types(user32, _name, wt.BOOL, _H)
for _name in ("GetWindowRect", "GetClientRect", "ClientToScreen"):
    _types(user32, _name, wt.BOOL, _H, _P)
_types(user32, "GetWindowThreadProcessId", wt.DWORD, _H, _P)
_types(user32, "GetForegroundWindow", _H)
_types(user32, "GetAncestor", _H, _H, wt.UINT)
_types(user32, "WindowFromPoint", _H, wt.POINT)
_types(user32, "ReleaseDC", _I, _H, _H)
_types(user32, "PrintWindow", wt.BOOL, _H, _H, wt.UINT)
_types(gdi32, "CreateCompatibleDC", _H, _H)
_types(gdi32, "SelectObject", _H, _H, _H)
_types(gdi32, "DeleteDC", wt.BOOL, _H)
_types(gdi32, "DeleteObject", wt.BOOL, _H)
_types(gdi32, "CreateCompatibleBitmap", _H, _H, _I, _I)
_types(gdi32, "GetDIBits", _I, _H, _H, wt.UINT, wt.UINT, _P, _P, wt.UINT)
_types(gdi32, "BitBlt", wt.BOOL, _H, _I, _I, _I, _I, _H, _I, _I, wt.DWORD)


class WindowLost(RuntimeError):
    """原绑定的游戏窗口失效，必须重新启动任务。"""


SW_RESTORE = 9
SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
PW_CLIENTONLY = 0x1
PW_RENDERFULLCONTENT = 0x2

EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def _text(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 2)
    user32.GetWindowTextW(hwnd, buf, n + 2)
    return buf.value


def _class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _rect(hwnd: int) -> tuple[int, int, int, int]:
    r = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def proc_name(pid: int) -> str:
    return os.path.basename(proc_path(pid))


def proc_path(pid: int) -> str:
    h = kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(h)


def list_windows() -> list[dict]:
    out: list[dict] = []

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        t = _text(hwnd)
        if not t.strip():
            return True
        x0, y0, x1, y1 = _rect(hwnd)
        if x1 - x0 < 160 or y1 - y0 < 160:
            return True
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        out.append({"hwnd": hwnd, "pid": pid.value, "title": t,
                    "cls": _class(hwnd), "rect": (x0, y0, x1, y1)})
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return out


DEFAULT_KEYWORDS = ("阴阳师", "onmyoji")
DEFAULT_PROCS = ("onmyoji", "yys")
EXCLUDE = ("deepseek", "harness")


MUMU_SIZE = (1282, 722)
_types(user32, "EnumChildWindows", wt.BOOL, _H, EnumWindowsProc, wt.LPARAM)


def _display(host):
    children = []

    @EnumWindowsProc
    def visit(hwnd, _):
        if (user32.IsWindowVisible(hwnd) and _class(hwnd) == "nemuwin"
                and _text(hwnd).lower() == "nemudisplay"):
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == host["pid"] and user32.GetAncestor(hwnd, 2) == host["hwnd"]:
                children.append(hwnd)
        return True

    user32.EnumChildWindows(host["hwnd"], visit, 0)
    return children[0] if len(children) == 1 else None


def game_windows(keywords=DEFAULT_KEYWORDS, procs=DEFAULT_PROCS, exclude=EXCLUDE):
    """默认只接受配置中的进程名。标题仅用于显式的无进程名配置。"""
    allowed = {p.lower().removesuffix(".exe") for p in procs}
    mumu = os.getenv("ONMYOJI_CLIENT", "").lower() == "mumu"
    if mumu:
        allowed = {"mumunxdevice"}
    out = []
    for w in list_windows():
        if w["pid"] == os.getpid():
            continue
        pn = proc_name(w["pid"]).lower()
        title = w["title"].lower()
        if not pn or pn in ("python.exe", "pythonw.exe"):
            continue
        if any(k in (pn + " " + title) for k in exclude):
            continue
        if allowed:
            if pn.removesuffix(".exe") not in allowed:
                continue
        elif not any(k.lower() in title for k in keywords):
            continue
        if mumu:
            display = _display(w)
            if not display:
                continue
            w = dict(w, display=display)
        out.append(dict(w, proc=pn))
    return sorted(out, key=lambda w: (w["rect"][1], w["rect"][0], w["hwnd"]))


def find_window(keywords=DEFAULT_KEYWORDS, procs=DEFAULT_PROCS, exclude=EXCLUDE):
    def area(win):
        a, b, c, d = win["rect"]
        return (c - a) * (d - b)
    candidates = game_windows(keywords, procs, exclude)
    if len(candidates) > 1 and "display" in candidates[0]:
        raise WindowLost("检测到多个 MuMu 设备，单开请只保留一个可见设备")
    return max(candidates, key=area, default=None)


def client_rect_screen(hwnd: int):
    r = RECT()
    pt = wt.POINT(0, 0)
    if not (user32.GetClientRect(hwnd, ctypes.byref(r)) and
            user32.ClientToScreen(hwnd, ctypes.byref(pt))):
        raise WindowLost("无法读取游戏客户区")
    return pt.x, pt.y, r.right - r.left, r.bottom - r.top


def validate(win):
    if not win or not user32.IsWindow(win["hwnd"]):
        raise WindowLost("游戏窗口已关闭")
    hwnd = win["hwnd"]
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value != win["pid"]:
        raise WindowLost("原窗口的进程已改变")
    if user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
        raise RuntimeError("游戏已最小化或隐藏")
    if user32.IsHungAppWindow(hwnd):
        raise RuntimeError("游戏窗口未响应")
    rect = client_rect_screen(hwnd)
    if "display" in win:
        display = win["display"]
        if not user32.IsWindow(display) or _display(win) != display:
            raise WindowLost("MuMu 游戏显示区域已变化，请返回阴阳师后重新开始")
        x, y, w, h = rect
        rect = client_rect_screen(display)
        a, b, width, height = rect
        if not (a >= x and b >= y and a+width <= x+w+1 and b+height <= y+h+1):
            raise RuntimeError("MuMu 游戏画面超出主窗口")
        if height < 360 or abs(width/height - 16/9) > .06:
            raise RuntimeError("请把 MuMu 切换为 16:9 横屏")
    if min(rect[2:]) < 100:
        raise RuntimeError("游戏窗口太小")
    return rect


def owns_point(hwnd, x, y):
    under = user32.WindowFromPoint(wt.POINT(int(x), int(y)))
    return bool(under and (under == hwnd or user32.GetAncestor(under, 2) == hwnd))


def safe_target(win, rect, point=None):
    if validate(win) != rect or user32.GetForegroundWindow() != win["hwnd"]:
        return False
    if point is None:
        return True
    x, y = point
    cx, cy, cw, ch = rect
    return (cx <= x < cx + cw and cy <= y < cy + ch and owns_point(win["hwnd"], x, y))


def _bitmap(hwnd, rect, flags=None):
    x, y, w, h = rect
    if w <= 0 or h <= 0 or w * h > 50_000_000:
        raise RuntimeError("无效的截图尺寸")
    dc = user32.GetWindowDC(hwnd) if flags is not None else user32.GetDC(0)
    mem = bmp = old = None
    try:
        if not dc:
            raise ctypes.WinError(ctypes.get_last_error())
        mem = gdi32.CreateCompatibleDC(dc)
        bmp = gdi32.CreateCompatibleBitmap(dc, w, h)
        if not mem or not bmp:
            raise ctypes.WinError(ctypes.get_last_error())
        old = gdi32.SelectObject(mem, bmp)
        if not old:
            raise ctypes.WinError(ctypes.get_last_error())
        if flags is not None:
            if not user32.PrintWindow(hwnd, mem, flags):
                return None
        elif not gdi32.BitBlt(mem, 0, 0, w, h, dc, x, y, SRCCOPY | CAPTUREBLT):
            raise ctypes.WinError(ctypes.get_last_error())
        gdi32.SelectObject(mem, old)
        old = None
        bmi = BITMAPINFO()
        hdr = bmi.bmiHeader
        hdr.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        hdr.biWidth, hdr.biHeight = w, -h
        hdr.biPlanes, hdr.biBitCount = 1, 32
        buf = ctypes.create_string_buffer(w * h * 4)
        if gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bmi), 0) != h:
            raise RuntimeError("读取截图失败")
        return Image.frombytes("RGB", (w, h), buf.raw, "raw", "BGRX")
    finally:
        if mem and old:
            gdi32.SelectObject(mem, old)
        if bmp:
            gdi32.DeleteObject(bmp)
        if mem:
            gdi32.DeleteDC(mem)
        if dc:
            user32.ReleaseDC(hwnd if flags is not None else 0, dc)


def capture_printwindow(hwnd, client_only=False):
    if client_only:
        rect = client_rect_screen(hwnd)
    else:
        l, t, r, b = _rect(hwnd)
        rect = l, t, r - l, b - t
    flags = PW_RENDERFULLCONTENT | (PW_CLIENTONLY if client_only else 0)
    return _bitmap(hwnd, rect, flags)


def capture_screen_rect(x, y, w, h):
    return _bitmap(0, (x, y, w, h))


def _visible(hwnd, rect):
    x, y, w, h = rect
    return all(owns_point(hwnd, x + a, y + b) for a in (5, w // 2, w - 6)
               for b in (5, h // 2, h - 6))


def capture_bound(win, mode="print"):
    """失败时只回退到原客户区，禁止重新查找另一个窗口。"""
    rect = validate(win)
    hwnd = win["hwnd"]
    if "display" in win:
        from mumu_touch import capture_android
        img = capture_android(win)
        validate(win)
        return img
    img = None
    visible = _visible(hwnd, rect)
    if mode == "print" or not visible:
        try:
            img = capture_printwindow(hwnd, client_only=True)
        except OSError:
            img = None
        if img is not None and not img.getbbox():
            img = None
    if img is None:
        if not visible or not _visible(hwnd, rect):
            raise RuntimeError("后台截图失败且游戏被遮挡")
        img = capture_screen_rect(*rect)
    if validate(win) != rect or img.size != rect[2:]:
        raise RuntimeError("窗口在截图时移动或缩放")
    return img


def grab_game_client(keywords=DEFAULT_KEYWORDS, timeout=0.0):
    deadline = time.monotonic() + timeout
    while True:
        win = find_window(keywords)
        if win:
            win["client"] = validate(win)
            return win, capture_bound(win, "screen")
        if time.monotonic() >= deadline:
            raise WindowLost("未找到游戏窗口，请确认游戏已启动")
        time.sleep(0.3)


if __name__ == "__main__":
    import sys
    win = find_window()
    print("window:", win)
    if win:
        print("client:", client_rect_screen(win["hwnd"]))
