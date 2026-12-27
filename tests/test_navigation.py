"""切换故障回放，仅用本地样本，禁止真实输入。"""
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from PIL import Image
from run_cycle import Cycle
from navigation import marker, barrier_button
from bot import Bot

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless((ROOT/"templates/navigation_features.npz").exists(), "需要本地模板")
class Navigation(unittest.TestCase):
    def setUp(self):
        self.c = Cycle(hotkeys=False)

    def test_trial_stops(self):
        with patch.object(self.c, "state", return_value="trial"), patch("run_cycle.send") as send:
            with self.assertRaisesRegex(RuntimeError,"英杰试炼"):
                self.c._enter("barrier","btn_barrier")
            send.assert_not_called()

    def test_stale_hub(self):
        with patch.object(self.c, "state", side_effect=["hub","trial","trial"]), patch.object(self.c.session,"wait"), patch("run_cycle.send") as send:
            with self.assertRaisesRegex(RuntimeError,"英杰试炼"):
                self.c._enter("barrier","btn_barrier")
            send.assert_not_called()
