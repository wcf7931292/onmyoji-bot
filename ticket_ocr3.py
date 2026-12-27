"""突破券计数。仅在顶部的 /30 及券图标同时存在时读取，低置信度返回 None。"""
from __future__ import annotations

import json
from pathlib import Path
from functools import lru_cache
from collections import Counter

import numpy as np
from PIL import Image

import vision as V

TPL_DIR = Path(__file__).resolve().parent / "templates"


def _vector(a, lo=None, hi=None):
    """按明亮笔画的边界对齐。亮度基于同一帧 /30，适配灰暗弹窗。"""
    a = np.asarray(a, dtype=np.float32)
    if a.size < 10:
        return None
    if lo is None:
        lo, hi = np.percentile(a, [10, 97])
    if hi - lo < 15:
        return None
    v = np.clip((a - lo) / (hi - lo), 0, 1)
    rows, cols = np.nonzero(v > .5)
    if len(rows) < 8 or rows.max() - rows.min() + 1 < a.shape[0] * .57:
        return None
    v = v[rows.min():rows.max()+1, cols.min():cols.max()+1]
    data = np.asarray(Image.fromarray(v).resize((12, 18), Image.Resampling.BILINEAR))
    data = data.ravel() - data.mean()
    return data / max(1e-7, float(np.linalg.norm(data)))


def _blue(img):
    r, g, b = np.asarray(img.convert("RGB"), dtype=np.float32).transpose(2, 0, 1)
    return np.clip((b-r-20)/65, 0, 1) * np.clip((g-r)/30, 0, 1)


class TicketReaderV3:
    def __init__(self, directory=TPL_DIR):
        self.directory = Path(directory)
        digits = self.directory / "digits"
        self.dig = {str(d): [] for d in range(10)}
        for f in sorted(digits.glob("[0-9]*.png")):
            with Image.open(f) as img:
                self.dig[f.stem[0]].append(_vector(img.convert("L")))
        extra = digits / "extra.json"
        for key, value in (json.loads(extra.read_text(encoding="utf-8")) if extra.exists() else {}).items():
            self.dig[key].append(_vector(value))
        for name, samples in self.dig.items():
            if not samples or any(x is None for x in samples):
                raise ValueError(f"数字 {name} 缺少有效模板")
            self.dig[name] = np.stack(samples)
        with Image.open(self.directory / "ticket_icon.png") as icon:
            self.blue = _blue(icon)
        self._scaled = {}

    def _matcher(self, s):
        if s not in self._scaled:
            if len(self._scaled) >= 4:
                self._scaled.clear()
            matcher = V.Matcher(self.directory)
            matcher.load("slash", "ticket_slash30.png", threshold=.81, scale=s)
            matcher.load("icon", "ticket_icon.png", threshold=.38, scale=s)
            self._scaled[s] = matcher
        return self._scaled[s]

    def _classify(self, a, lo, hi):
        data = _vector(a, lo, hi)
        if data is None:
            return "?", 0.0, 0.0
        scores = sorted(((float((bank @ data).max()), name)
                         for name, bank in self.dig.items()), reverse=True)
        score, name = scores[0]
        return name, score, score - scores[1][0]

    def read(self, img):
        ratio = img.width / 1282
        if not .45 <= ratio <= 3 or img.height < 60:
            return {"count": None, "why": "无效画面尺寸"}
        if img.width != 1282:
            # 只还原顶栏。先按参考尺寸做像素对齐，再兼容只移动顶栏、字体未缩放的客户端。
            height = round(72 * ratio)
            band = img.crop((0, 0, img.width, height))
            norm = band.resize((1282, 72), Image.Resampling.LANCZOS)
            aligned = self._read_band(norm, 1.0)
            if "anchor" in aligned:
                x, y, score = aligned["anchor"]
                aligned["anchor"] = (round(x * ratio), round(y * height / 72), score)
                if aligned["count"] is not None:
                    return aligned
            native = self._read_band(img, ratio)
            return native if "anchor" in native else aligned
        return self._read_band(img, ratio)

    def _read_band(self, img, ratio):
        scales = [1.0] if abs(ratio - 1) < .025 else [round(ratio, 3), 1.0]
        x0 = round(.49 * img.width)
        top = img.crop((x0, 0, img.width, min(img.height, max(62, round(64 * ratio)))))
        gray = V.to_gray(top)
        best = None
        for s in scales:
            matcher = self._matcher(s)
            mt = matcher.match(top, "slash", gray=gray)
            if mt and (best is None or mt.score > best[0].score):
                best = mt, matcher, s
        if best is None:
            return {"count": None, "why": "未找到顶部 /30"}
        anchor, matcher, scale = best
        ax, ay = anchor.x + x0, anchor.y
        result = {"count": None, "anchor": (ax, ay, round(anchor.score, 3))}

        def rect(x, y, r, b):
            return (ax + round(x * scale), ay + round(y * scale),
                    ax + round(r * scale), ay + round(b * scale))

        icon = img.crop(rect(-118, -25, -12, 43))
        if not matcher.match(icon, "icon"):
            # 地图底色会透过顶栏。保留 /30 锚点，用蓝色轮廓独立复核图标。
            if scale != 1 or V.ncc_map(_blue(icon), self.blue).max(initial=0) < .78:
                return dict(result, why="缺少对应券图标")
        gray = V.to_gray(img.crop(rect(0, 0, 37, 18)))
        lo, hi = np.percentile(gray, (15, 96))
        if hi - lo < 24:
            return dict(result, why="数字对比度不足")
        left = V.to_gray(img.crop(rect(-30, -2, -16, 20)))
        right = V.to_gray(img.crop(rect(-16, -2, -1, 20)))
        digits = [self._classify(right, lo, hi)]
        # 左侧可能露出图标，检查十位中段的笔画。可疑但无法确认的十位不能直接丢弃。
        core = left[:, max(1, round(3 * scale)):max(2, left.shape[1] - round(2 * scale))]
        lit = (core > (lo + .56 * (hi - lo))).any(axis=1)
        if lit.sum() >= max(3, round(4 * scale)):
            # 章节页的券图标会侵入左边缘。列间有空隙时，从最靠右的字形起点读。
            active = (left > lo + .50 * (hi - lo)).any(axis=0)
            until = max(1, round(5 * scale))
            gaps = np.flatnonzero(~active[:until])
            if gaps.size:
                left = left[:, gaps[-1] + 1:]
            tens = self._classify(left, lo, hi)
            if not gaps.size and tens[1] < .64:
                # 十位为窄字 1 时，图标与数字间可能只有一列暗色噪声。
                narrow = self._classify(left[:, round(4*scale):], lo, hi)
                if narrow[0] == "1" and narrow[1] >= .90 and narrow[2] >= .15:
                    tens = narrow
            digits.insert(0, tens)
        raw = "".join(d for d, _, _ in digits)
        result.update(raw=raw, digits=[(d, round(q, 3)) for d, q, _ in digits],
                      margin=round(min(gap for _, _, gap in digits), 3))
        if any(score < .64 or gap < .07 for _, score, gap in digits):
            return dict(result, why="数字不清或候选过于接近")
        if len(raw) == 2 and raw[0] == "0" or int(raw) > 30:
            return dict(result, why="券数超出范围")
        return dict(result, count=int(raw))


def consensus(readings):
    """需要至少两次有效、绝对多数且最近两帧一致。"""
    if len(readings) < 2 or readings[-1] is None or readings[-1] != readings[-2]:
        return None
    values = [n for n in readings if n is not None]
    n, votes = Counter(values).most_common(1)[0]
    return n if n == readings[-1] and votes * 2 > len(values) else None


@lru_cache(maxsize=1)
def _reader():
    return TicketReaderV3()


def read_ticket(img):
    return _reader().read(img)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="离线读取截图中的结界突破券")
    parser.add_argument("files", type=Path, nargs="+")
    for path in parser.parse_args().files:
        with Image.open(path) as frame:
            print(path.name, read_ticket(frame))
