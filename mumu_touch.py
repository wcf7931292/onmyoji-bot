"""MuMu 安卓触控。只连接当前窗口对应的本机设备。"""
import json
import os
from datetime import datetime
from pathlib import Path
import re
import random
import subprocess
import struct
from PIL import Image

import wincap as W


def adb_environment():
    # 仅改变本脚本发起的 ADB 子进程，避免与其他程序共用临时日志。
    folder = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "OnmyojiBot" / "adb"
    folder.mkdir(parents=True, exist_ok=True)
    return dict(os.environ, TEMP=str(folder), TMP=str(folder))


def report_failure(exc):
    detail = (getattr(exc, "stderr", None) or b"").decode("utf8", errors="replace").strip()
    try:
        path = Path(__file__).resolve().parent / "logs" / "mumu_error.log"
        path.parent.mkdir(exist_ok=True)
        with path.open("a", encoding="utf8") as log:
            log.write(f"{datetime.now()} {exc}\n{detail}\n")
    except OSError:
        pass
    if "cannot open" in detail.lower():
        return "ADB 无法打开文件，详见 logs/mumu_error.log"
    return (detail.splitlines()[-1] if detail else str(exc))[:110]


def run(*args):
    try:
        adb = Path(args[0]).name.lower() == "adb.exe"
        result = subprocess.run(args, capture_output=True, timeout=10 if adb else 5,
                                stdin=subprocess.DEVNULL, env=adb_environment() if adb else None,
                                creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        return result.stdout.decode("utf8", errors="replace").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"MuMu 接口失败 {report_failure(exc)}") from exc


def endpoint(win):
    exe = Path(W.proc_path(win["pid"]))
    if exe.name.lower() != "mumunxdevice.exe":
        raise RuntimeError("绑定的 MuMu 进程已变化")
    folder = exe.parents[3] / "nx_main"
    info = json.loads(run(folder / "MuMuManager.exe", "info", "-v", "all"))
    matches = [d for d in info.values() if d.get("pid") == win["pid"]
               and d.get("is_android_started") and d.get("adb_host_ip") == "127.0.0.1"
               and int(d.get("main_wnd") or "0", 16) == win["hwnd"]]
    if len(matches) != 1:
        raise RuntimeError("未找到与当前窗口唯一对应的 MuMu 安卓设备")
    serial = "127.0.0.1:" + str(int(matches[0]["adb_port"]))
    adb = folder / "adb.exe"
    cmd = (adb, "-s", serial)
    if win.get("_connected") != serial:
        try:
            devices = run(adb, "devices")
        except RuntimeError:
            run(adb, "start-server")
            devices = run(adb, "devices")
        if not any(row.split() == [serial, "device"] for row in devices.splitlines()):
            run(adb, "connect", serial)
        if run(*cmd, "get-state") != "device":
            raise RuntimeError("MuMu 本机调试连接不可用")
        win["_connected"] = serial
    return cmd


def decode_screen(data):
    if len(data) < 16:
        raise ValueError("安卓截图为空或不完整")
    w, h, fmt = struct.unpack_from("<III", data)
    if not (360 <= h <= 4320 and 1.72 < w/h < 1.84):
        raise ValueError(f"安卓画面 {w}×{h}，请保持游戏横屏")
    if fmt not in (1, 2) or len(data) != 16 + w*h*4:
        raise ValueError(f"安卓截图格式或长度异常 {fmt} / {len(data)}")
    img = Image.frombuffer("RGBX", (w,h), data[16:], "raw", "RGBX", 0, 1)
    img = img.resize(W.MUMU_SIZE, Image.Resampling.BILINEAR).convert("RGB")
    if img.getbbox() is None:
        raise ValueError("安卓返回黑屏")
    return img


def capture_android(win):
    # 不依赖 Windows 前台、截图权限或窗口遮挡情况。只重试读取，绝不重发触控。
    for attempt in range(2):
        try:
            cmd = endpoint(win)
            result = subprocess.run([*cmd, "exec-out", "screencap"], capture_output=True,
                                    stdin=subprocess.DEVNULL, env=adb_environment(),
                                    timeout=4, creationflags=subprocess.CREATE_NO_WINDOW, check=True)
            return decode_screen(result.stdout)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            win.pop("_connected", None)
            if isinstance(exc, subprocess.SubprocessError):
                report_failure(exc)
            if attempt:
                raise RuntimeError(f"MuMu 安卓取图失败，已重试一次。{exc}") from exc


def game_size(cmd):
    report = run(*cmd, "shell", "dumpsys", "window", "displays")
    if not re.search(r"mCurrentFocus=Window\{[^\n]*\scom\.netease\.onmyoji(?:\.[\w.]+)?/com\.netease\.onmyoji\.Client\}", report):
        raise RuntimeError("MuMu 内前台应用不是已验证的阴阳师客户端，取消触控")
    size = re.search(r"\bcur=(\d+)x(\d+)", report)
    if not size or not 1.72 < int(size[1])/max(1,int(size[2])) < 1.84:
        raise RuntimeError("未能确认 MuMu 横屏分辨率")
    return int(size[1]), int(size[2])


def tap_position(target, latest, center, size, scale, previous, config):
    """仅在两帧共同认可的范围内选择落点，按安卓实际像素去重。"""
    cfg = config or {}
    radius = max(0, min(6, int(float(cfg.get("offset_radius", 3)))))
    inset = max(0.0, min(.45, float(cfg.get("area_inset", .30))))
    x, y = center
    def inside(t, a, b):
        if t.kind != "area":
            return t.accepts(a, b)
        left, top, w, h = t.coords
        mx, my = int(w * inset), int(h * inset)
        return left+mx <= a < left+w-mx and top+my <= b < top+h-my

    choices = {}
    for dx in range(-radius, radius+1):
        for dy in range(-radius, radius+1):
            if dx*dx + dy*dy > radius*radius:
                continue
            a, b = x+dx, y+dy
            if (0 <= a < size[0] and 0 <= b < size[1]
                    and inside(target, a, b) and inside(latest, a, b)):
                choices[scale(a,b)] = (a,b)
    if not choices:
        # 移动目标仅保留已通过两帧复核的原落点。
        return center
    if len(choices) > 1:
        choices.pop(previous, None)
    return random.choice(tuple(choices.values()))


def touch(win, rect, capture, locate, session, version, config=None):
    from actions import TargetChanged
    session.guard(version)
    frame = capture()
    target = locate(frame)
    if target is None:
        return None
    if target.kind not in ("area", "point", "drag") or not target.fits(*frame.size):
        raise RuntimeError("MuMu 触控目标类型或范围无效")
    cmd = endpoint(win)
    latest_frame = capture()
    latest = locate(latest_frame)
    if latest_frame.size != frame.size or latest is None or latest.kind != target.kind or not latest.fits(*frame.size):
        raise TargetChanged("复核时页面或目标已变化")
    x,y,*rest = target.coords
    if target.kind == "area":
        x += rest[0] // 2
        y += rest[1] // 2
    if not latest.accepts(x,y) or (target.kind == "drag" and latest.coords != target.coords):
        raise TargetChanged("复核时目标已移动")
    width,height = game_size(cmd)
    def scale(a,b):
        return (min(width-1, round(a*width/frame.width)), min(height-1, round(b*height/frame.height)))
    if target.kind != "drag":
        x,y = tap_position(target, latest, (x,y), frame.size, scale,
                           win.get("_last_android_tap"), config)
    point = scale(x,y)
    args = ("swipe", *point, *scale(*rest), 350) if target.kind == "drag" else ("tap", *point)
    with session.lock:
        session.guard(version)
        if session.dry_run or W.validate(win) != rect:
            raise TargetChanged("窗口变动或仅识别模式，取消触控")
        result = run(*cmd, "shell", "input", *map(str,args))
        if result:
            raise RuntimeError("MuMu 触控返回异常 " + result[:160])
        if target.kind != "drag":
            win["_last_android_tap"] = point
    return (round(x*rect[2]/frame.width), round(y*rect[3]/frame.height))
