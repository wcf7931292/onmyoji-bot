"""只使用项目已有模板，不启动客户端。"""
from pathlib import Path
import unittest
from unittest.mock import patch
from PIL import Image
from bot import Bot
from run_cycle import Cycle

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless((ROOT/"templates/navigation_features.npz").exists(), "需要本地模板")
class CourtyardTest(unittest.TestCase):
    def setUp(self):
        self.cycle = Cycle(hotkeys=False, dry_run=True)
        with Image.open(ROOT / "templates/exp_courtyard.png") as im:
            self.lamp = im.convert("RGB")

    def scene(self, x=715, right=True):
        im = Image.new("RGB", (1282, 722), (30, 75, 160))
        im.paste(self.lamp, (x, 210))
        im.paste((20, 20, 20), (x, 245, x+66, 290))
        if right:
            im.paste(self.lamp, (970, 188))
        return im

    def test_preview_updates_from_task_frame(self):
        from diagnostics import Probes
        probes = Probes({})
        def hint(frame):
            return probes.frame_hint("__cycle__", "", frame)[0]
        with patch("wincap.capture_bound",side_effect=AssertionError):
            self.assertIn("庭院",hint(self.scene()))
            frame = Image.new("RGB",(1282,722))
            with Image.open(ROOT/"templates/exp_map.png") as strip:
                frame.paste(strip,(990,598))
            self.assertIn("探索地图",hint(frame))
            self.assertIn("未识别",hint(Image.new("RGB",(1282,722))))

    def test_motion_and_overlay(self):
        b = Bot(ROOT/"configs/explore.json", hotkeys=False, dry_run=True)
        for x in (680, 715, 750):
            im = self.scene(x)
            self.assertEqual(self.cycle.state(im), "courtyard")
            rule, mt = b.choose(im)
            self.assertEqual(rule.when, "exp_courtyard")
            target = b._target(rule, mt)
            self.assertTrue(target.accepts(x+24, 248))
            self.assertEqual(target.kind, "area")
            self.assertLessEqual(abs(mt.cx-x-24), 2)

    def test_scale(self):
        for w in (960, 1282, 1600, 1920):
            im = self.scene().resize((w, round(w*722/1282)))
            self.assertEqual(self.cycle.state(im), "courtyard")
            mt = self.cycle.m.match(im, "exp_courtyard")
            self.assertAlmostEqual(mt.cx, 739*w/1282, delta=3)

    def test_incomplete_or_dark(self):
        for im in (self.scene(right=False), self.scene().point(lambda v:v*.5),
                   Image.new("RGB",(1282,722),"orange")):
            self.assertIsNone(self.cycle.m.match(im, "exp_courtyard"))

    def test_navigation_rechecks(self):
        c = Cycle(hotkeys=False)
        def simulate(session, version, win, capture, locate, **kw):
            self.assertTrue(locate(self.scene()).accepts(739,248))
            self.assertIsNone(locate(self.scene(right=False)))
            return False
        with patch("run_cycle.send",side_effect=simulate) as send:
            self.assertFalse(c.click_tpl("exp_courtyard", "courtyard"))
            send.assert_called_once()
