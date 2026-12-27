"""庭院识别。用原探索灯笼的上沿定位，避开下半部的「已完成」和动画背景。"""
from __future__ import annotations

from dataclasses import replace

import numpy as np
from PIL import Image, ImageFilter

import vision as V


def _orange(im):
    """保留明亮的橙色轮廓，压低灯笼文字、粒子与背景的影响。"""
    rgb = np.asarray(im.convert("RGB"), dtype=np.float32)
    red, blue = rgb[..., 0], rgb[..., 2]
    mask = np.clip((red - blue - 36) / 80, 0, 1) * np.clip((red - 155) / 55, 0, 1)
    smooth = Image.fromarray((mask * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.25))
    return np.asarray(smooth, dtype=np.float32) / 255


class Lantern:
    # 仅还原两个小区域到参考尺寸。两个灯笼都会摆动，不能使用固定落点。
    LEFT = (608, 160, 841, 345)
    RIGHT = (848, 146, 1128, 345)

    def __init__(self, image, tpl):
        self.cap = _orange(image.crop((0, 2, 52, 32)))
        self.detail = V.to_gray(image.crop((5, 10, 45, 31)))
        self.tpl = tpl

    def _peak(self, img, box, sx, sy):
        l, t, r, b = box
        sub = img.crop((round(l*sx), round(t*sy), round(r*sx), round(b*sy)))
        if sub.size != (r-l, b-t):
            sub = sub.resize((r-l, b-t), Image.Resampling.BILINEAR)
        mask = _orange(sub)
        h, w = self.cap.shape
        if np.count_nonzero(mask > .5) < 230:
            return None
        scores = V.ncc_map(mask, self.cap)
        y, x = divmod(int(scores.argmax()), scores.shape[1])
        score = float(scores[y, x])
        if score < .81 or mask[y:y+h, x:x+w].mean() < .22:
            return None
        return score, l+x, t+y, sub, x, y

    def match(self, img, threshold):
        sx, sy = img.width / 1282, img.height / 722
        if sx < .45 or abs(sy / sx - 1) > .045:
            return None
        left = self._peak(img, self.LEFT, sx, sy)
        if not left:
            return None
        score, x, y, sub, dx, dy = left
        # 校验「探」字上部和灯笼明暗；排除召唤灯笼、橙色装饰及遮罩。
        detail = V.to_gray(sub.crop((dx+1, dy+5, dx+49, dy+32)))
        if V.ncc_map(detail, self.detail).max() < .56:
            return None
        right = self._peak(img, self.RIGHT, sx, sy)
        if not right:
            return None
        other, rx, ry = right[:3]
        if not (170 <= rx-x <= 345 and -70 <= ry-y <= 48):
            return None
        score = min(score, other)
        if score < threshold:
            return None
        # 只给灯笼本体的可点区域。再次识别时必须重新计算，不能复用上一帧。
        cx, cy = round((x+24)*sx), round((y+36)*sy)
        w, h = round(36*sx), round(36*sy)
        px, py = cx - w//2, cy - h//2
        body = replace(self.tpl, w=w, h=h, click_point=None,
                       gray=V.to_gray(img.crop((px, py, px+w, py+h))), _meta={})
        return V.Match(body, score, px, py, cx, cy)


class GameMatcher(V.Matcher):
    """普通规则和大循环共用同一检测器；其他模板和自定义大小沿用通用匹配。"""
    lantern = None
    cost_parts = ()

    def load(self, name, rel_path, *args, **kwargs):
        tpl = super().load(name, rel_path, *args, **kwargs)
        if name == "exp_courtyard":
            with Image.open(tpl.path) as image:
                self.lantern = Lantern(image, tpl) if image.size == (66, 107) else None
        if name == "exp_map":
            self.cost_parts = ()
            if (tpl.w, tpl.h) == (170, 34) and tpl.roi:
                self.cost_parts = tuple((a, replace(tpl, gray=tpl.gray[:, a:b].copy(),
                                                    w=b-a, _meta={}))
                                        for a,b in ((0,78),(85,115),(116,170)))
        return tpl

    def _cost_match(self, img, gray, limit):
        # 安卓版文字、体力图标和次数间距有差异，三者须同排且相邻。
        gray = V.to_gray(img) if gray is None else gray
        scores = []
        for offset, part in self.cost_parts:
            result, ox, oy = self._scores(img, part, gray)
            if not result.size:
                return None
            y, x = divmod(int(np.argmax(result)), result.shape[1])
            score = float(result[y, x])
            if score < max(.85, limit):
                return None
            if not scores:
                left, top = x+ox, y+oy
            elif abs(x+ox-left-offset) > 10 or abs(y+oy-top) > 3:
                return None
            scores.append(score)
        tpl = self.templates["exp_map"]
        return V.Match(tpl, min(scores), left, top, left+tpl.w//2, top+tpl.h//2)

    def match(self, img, name, gray=None, threshold=None):
        if name == "exp_courtyard" and self.lantern:
            limit = self.templates[name].threshold if threshold is None else threshold
            return self.lantern.match(img, limit)
        hit = super().match(img, name, gray, threshold)
        if hit is None and name == "exp_map" and self.cost_parts:
            limit = self.templates[name].threshold if threshold is None else threshold
            return self._cost_match(img, gray, limit)
        return hit

    def score_only(self, img, name, gray=None):
        if name == "exp_courtyard" and self.lantern:
            mt = self.lantern.match(img, 0)
            return mt.score if mt else 0.0
        score = super().score_only(img, name, gray)
        if name == "exp_map" and self.cost_parts and score < self.templates[name].threshold:
            hit = self._cost_match(img, gray, self.templates[name].threshold)
            if hit:
                return hit.score
        return score
