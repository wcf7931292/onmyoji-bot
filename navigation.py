"""副本切换的额外检查，按客户区尺寸还原局部区域。"""
from functools import lru_cache
from pathlib import Path
from PIL import Image
import numpy as np
from actions import Target
import vision as V


@lru_cache(maxsize=1)
def _features():
    with np.load(Path(__file__).parent / "templates/navigation_features.npz", allow_pickle=False) as data:
        return {k: data[k].astype(np.float32) for k in data.files}


def _region(img, box):
    x, y, r, b = box
    scale = img.width / 1282
    patch = img.crop(tuple(round(v*scale) for v in box))
    if patch.size != (r-x, b-y):
        patch = patch.resize((r-x, b-y), Image.Resampling.LANCZOS)
    return V.to_gray(patch)


def marker(img, key):
    box = {"trial": (120, 0, 316, 88), "combat": (5, 610, 125, 715),
           "speed": (75, 570, 170, 660)}[key]
    patch = _region(img, box)
    return any(V.ncc_map(patch, ref).max(initial=0) >= .84
               for name, ref in _features().items() if name in (key, key+"2"))


@lru_cache(maxsize=2)
def _button(path):
    with Image.open(path) as img:
        return V.to_gray(img)


def barrier_button(img, template):
    # 原模板右侧有动态背景，中心偏右。分别核对卷轴和下方文字，只点卷轴内部。
    ref = _button(template.path)
    if ref.shape != (88, 100):
        return None
    patch = _region(img, (230, 604, 355, 719))
    points = []
    for x, y, w, h in ((3, 8, 42, 47), (0, 62, 58, 26)):
        scores = V.ncc_map(patch, ref[y:y+h, x:x+w])
        dy, dx = divmod(int(scores.argmax()), scores.shape[1])
        if scores[dy, dx] < .83:
            return None
        points.append((230+dx-x, 604+dy-y))
    (x, y), (tx, ty) = points
    if abs(tx-x) > 4 or abs(ty-y) > 4 or abs(x-262) > 12 or abs(y-618) > 12:
        return None
    return Target("area", tuple(round(v*img.width/1282) for v in (x+8, y+16, 32, 32)))
