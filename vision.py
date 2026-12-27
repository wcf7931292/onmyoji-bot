# -*- coding: utf-8 -*-
"""模板匹配 / 画面分析。纯 numpy 实现，算法等价于 OpenCV 的 TM_CCOEFF_NORMED。"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from functools import lru_cache

import numpy as np
from PIL import Image


def to_gray(img: Image.Image) -> np.ndarray:
    """Pillow 在 C 层做灰度转换，避免每张图临时分配三通道浮点矩阵。"""
    return np.asarray(img.convert("L"), dtype=np.float32)


def _integral(a):
    result = np.zeros((a.shape[0] + 1, a.shape[1] + 1), dtype=np.float64)
    body = result[1:, 1:]
    np.cumsum(a, axis=1, dtype=np.float64, out=body)
    np.cumsum(body, axis=0, dtype=np.float64, out=body)
    return result


def _window_sums(ii, h, w):
    out = ii[h:, w:] - ii[:-h, w:]
    out -= ii[h:, :-w]
    out += ii[:-h, :-w]
    return out


@lru_cache(maxsize=256)
def _fast(n):
    # 有效相关只保留模板完全落在图像内的偏移。不需要为模板尺寸额外补零。
    while True:
        k = n
        for p in (2, 3, 5):
            while k > 1 and k % p == 0:
                k //= p
        if k <= 1:
            return n
        n += 1


class _Search:
    """同一张图的全屏模板共享频谱和积分图，下一帧自动替换。"""
    def __init__(self, gray):
        g = np.asarray(gray, dtype=np.float32)
        self.size = g.shape
        self.shape = tuple(_fast(k) for k in g.shape)
        self.spectrum = np.fft.rfft2(g, s=self.shape, axes=(0, 1))
        self.first = _integral(g)
        self.second = _integral(np.square(g, dtype=np.float64))

    def scores(self, tpl, cache):
        height, width = self.size
        h, w = tpl.shape
        if h > height or w > width:
            return np.zeros((0, 0), dtype=np.float32)
        out_shape = (height - h + 1, width - w + 1)
        if cache.get("shape") != self.shape:
            centered = tpl.astype(np.float64)
            centered -= centered.mean()
            norm = np.linalg.norm(centered.ravel())
            if norm <= 1e-8:
                return np.zeros(out_shape, dtype=np.float32)
            unit = (centered / norm).astype(np.float32)
            spec = np.fft.rfft2(unit, s=self.shape, axes=(0, 1)).conj()
            cache.update(shape=self.shape, spectrum=spec, bias=float(unit.sum(dtype=np.float64)))
        corr = np.fft.irfft2(self.spectrum * cache["spectrum"], s=self.shape, axes=(0, 1))
        corr = corr[:out_shape[0], :out_shape[1]]
        total = _window_sums(self.first, h, w)
        var = _window_sums(self.second, h, w)
        corr -= total * (cache["bias"] / (h*w))
        var -= total * total * (1.0 / (h*w))
        valid = var > 1e-7 * (h*w)
        np.sqrt(var, out=var, where=valid)
        out = np.zeros(out_shape, dtype=np.float32)
        np.divide(corr, var, out=out, where=valid)
        return np.clip(out, -1.0, 1.0, out=out)


def ncc_map(gray: np.ndarray, tpl: np.ndarray) -> np.ndarray:
    if min(tpl.shape) < 1 or any(a < b for a, b in zip(gray.shape, tpl.shape)):
        return np.zeros((0, 0), dtype=np.float32)
    return _Search(gray).scores(tpl, {})


@dataclass
class Template:
    name: str
    path: str
    gray: np.ndarray
    w: int
    h: int
    threshold: float = 0.85
    roi: tuple[int, int, int, int] | None = None  # 客户区内 x,y,w,h
    click_point: tuple[int, int] | None = None     # 相对模板左上角
    _meta: dict = field(default_factory=dict)

    @property
    def center(self) -> tuple[int, int]:
        if self.click_point:
            return self.click_point
        return self.w // 2, self.h // 2


@dataclass
class Match:
    tpl: Template
    score: float
    x: int          # 命中点（模板左上角，客户区坐标）
    y: int
    cx: int         # 点击点（客户区坐标）
    cy: int

    def __repr__(self) -> str:
        return f"<{self.tpl.name} score={self.score:.3f} at({self.cx},{self.cy})>"


class Matcher:
    def __init__(self, base_dir: str) -> None:
        self.base_dir = base_dir
        self.templates: dict[str, Template] = {}
        self._full_gray = self._full_search = None

    def load(self, name: str, rel_path: str, threshold: float = 0.85,
             roi=None, click_point=None, scale: float = 1.0) -> Template:
        """scale != 1 时把模板缩放到当前窗口尺寸（模板都是按参考分辨率裁的）。"""
        p = rel_path if os.path.isabs(rel_path) else os.path.join(self.base_dir, rel_path)
        img = Image.open(p).convert("RGB")
        if scale and abs(scale - 1.0) > 0.005:
            img = img.resize((max(1, round(img.width * scale)),
                              max(1, round(img.height * scale))), Image.LANCZOS)
        cpt = click_point
        if cpt and scale and abs(scale - 1.0) > 0.005:
            cpt = (round(cpt[0] * scale), round(cpt[1] * scale))
        tpl = Template(name=name, path=p, gray=to_gray(img), w=img.width, h=img.height,
                       threshold=threshold, roi=roi, click_point=cpt)
        tpl.scale = scale
        self.templates[name] = tpl
        return tpl

    # ---------------------------------------------------------------- 匹配
    def _scores(self, img, tpl, gray):
        g = gray if gray is not None else to_gray(img)
        ox = oy = 0
        sub = g
        if tpl.roi:
            rx, ry, rw, rh = tpl.roi
            ox, oy = max(0, rx), max(0, ry)
            sub = g[oy:max(0, ry + rh), ox:max(0, rx + rw)]
        if sub.shape[0] < tpl.h or sub.shape[1] < tpl.w:
            return np.empty((0, 0), np.float32), ox, oy
        if not tpl.roi and gray is not None:
            if self._full_gray is not gray:
                self._full_search = _Search(g)
                self._full_gray = gray
            search = self._full_search
        else:
            search = _Search(sub)
        return search.scores(tpl.gray, tpl._meta), ox, oy

    def match(self, img: Image.Image, name: str, gray: np.ndarray | None = None,
              threshold: float | None = None) -> Match | None:
        tpl = self.templates[name]
        m, ox, oy = self._scores(img, tpl, gray)
        if m.size == 0:
            return None
        y, x = divmod(int(np.argmax(m)), m.shape[1])
        score = float(m[y, x])
        if score < (tpl.threshold if threshold is None else threshold):
            return None
        ccx, ccy = tpl.center
        return Match(tpl, score, ox+x, oy+y, ox+x+ccx, oy+y+ccy)

    def match_any(self, img: Image.Image, names, gray=None) -> Match | None:
        g = gray if gray is not None else to_gray(img)
        best = None
        for n in names:
            mt = self.match(img, n, gray=g)
            if mt and (best is None or mt.score > best.score):
                best = mt
        return best

    def score_only(self, img: Image.Image, name: str, gray=None) -> float:
        """只算分数，不做阈值判定（用于调试/探针）。"""
        m, _, _ = self._scores(img, self.templates[name], gray)
        return float(m.max()) if m.size else 0.0

    def find_all(self, img: Image.Image, name: str, min_score: float = 0.85,
                 limit: int = 5, nms: int = 12, gray=None) -> list[Match]:
        tpl = self.templates[name]
        m, ox, oy = self._scores(img, tpl, gray)
        if not m.size:
            return []
        out: list[Match] = []
        m2 = m.copy()
        for _ in range(limit):
            idx = int(np.argmax(m2))
            y, x = divmod(idx, m2.shape[1])
            s = float(m2[y, x])
            if s < min_score:
                break
            ccx, ccy = tpl.center
            out.append(Match(tpl=tpl, score=s, x=ox + x, y=oy + y,
                             cx=ox + x + ccx, cy=oy + y + ccy))
            y0, y1 = max(0, y - nms), min(m2.shape[0], y + nms + 1)
            x0, x1 = max(0, x - nms), min(m2.shape[1], x + nms + 1)
            m2[y0:y1, x0:x1] = -1.0
        return out


def frame_diff(a: Image.Image, b: Image.Image) -> float:
    """两帧平均绝对差（0-255）。用于判断画面是否变化。"""
    if a.size != b.size:
        return 255.0
    x = np.asarray(a, dtype=np.int16)
    y = np.asarray(b, dtype=np.int16)
    return float(np.abs(x - y).mean())


def region_mean(img: Image.Image, box: tuple[int, int, int, int]) -> tuple[float, float, float]:
    x, y, w, h = box
    a = np.asarray(img.crop((x, y, x + w, y + h)), dtype=np.float32)
    m = a.mean(axis=(0, 1))
    return tuple(round(float(v), 1) for v in m)


def region_std(img: Image.Image, box: tuple[int, int, int, int]) -> float:
    x, y, w, h = box
    a = np.asarray(img.crop((x, y, x + w, y + h)), dtype=np.float32)
    return round(float(a.std()), 2)


def save_debug(img: Image.Image, path: str, match: Match | None = None) -> None:
    im = img.copy()
    if match:
        try:
            from PIL import ImageDraw
            d = ImageDraw.Draw(im)
            w, h = match.tpl.w, match.tpl.h
            d.rectangle([match.x, match.y, match.x + w, match.y + h],
                        outline=(255, 0, 0), width=2)
            d.ellipse([match.cx - 4, match.cy - 4, match.cx + 4, match.cy + 4],
                      outline=(0, 255, 0), width=2)
        except Exception:
            pass
    im.save(path)
