"""离线回归。所有输入使用替身，不要求打开游戏。"""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime import Session, Interrupted, limits
from actions import send, Target
from bot import Bot, Rule
from progress import Rounds
from run_cycle import Cycle
from run_team import Team
from ticket_ocr3 import consensus
import input as I
import vision as V
import wincap as W
import gui


class Regression(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for key in ("input._transmit", "input.foreground", "input.Hotkeys", "bot.log",
                    "run_cycle.log", "run_team.log", "run_cycle.save_history"):
            p = patch(key)
            setattr(self, key.split(".")[-1], p.start())
            self.addCleanup(p.stop)

    def test_control(self):
        for a,b in [(-1,0),(1,-1),("1.2",1),(0,"nan"),(0,"inf")]:
            with self.assertRaises(ValueError):
                limits(a,b)
        s = Session(hotkeys=False, max_minutes=.002)
        with s.running():
            v = s.checkpoint()
            s.toggle_pause()
            s.toggle_pause()
            with self.assertRaises(Interrupted):
                s.guard(v)
            s.toggle_pause()
            with self.assertRaises(Interrupted):
                s.checkpoint()
        self.assertEqual(s.code, "timeout")

    def test_hotkey(self):
        registered, released = [], []
        hk = self.Hotkeys.return_value
        hk.register.side_effect = lambda *a: registered.append(threading.get_ident()) or True
        hk.unregister_all.side_effect = lambda: released.append(threading.get_ident())
        hk.poll.return_value = ["stop"]
        s = Session()
        with self.assertRaises(Interrupted), s.running():
            s.wait(2)
        self.assertIn("F9",s.reason)
        self.assertEqual(registered, released*2)
        self.assertEqual(len(released),1)

    def test_stop_file(self):
        f = self.tmp / "STOP"
        s = Session(hotkeys=False,stop_file=f)
        with s.running():
            f.touch()
            with self.assertRaises(Interrupted):
                s.wait(2)
        self.assertFalse(f.exists())
        self.assertIn("STOP",s.reason)

    @unittest.skipUnless((Path(__file__).resolve().parents[1]/"templates/navigation_features.npz").exists(), "需要本地模板")
    def test_gui_options_and_preview(self):
        with patch("gui.HERE", str(self.tmp)):
            c, kw = gui.build_task("__cycle__","2","5",True,None)
            t, _ = gui.build_task("__team__","2","5",True,None)
            b, _ = gui.build_task("barrier.json","2","5",True,None)
            b.close()
        self.assertEqual((kw["max_cycles"], t.max_runs,b.max_runs),(2,2,2))
        for task in (b,c,t):
            self.assertTrue(task.session.dry_run)
            self.assertEqual(task.session.max_minutes,5)
        c.session.stop_file = None
        c.session.hotkeys = False
        c.attach = Mock(return_value=True)
        c.diagnose = Mock(return_value=("hub",{"count":22}))
        c._child = Mock()
        with patch.object(c.session,"wait"), patch("run_cycle.send") as input_call:
            self.assertEqual(c.run(**kw),0)
            input_call.assert_not_called()
        self.assertEqual(c.scans,2)
        c._child.assert_not_called()
        self.foreground.assert_not_called()
        self._transmit.assert_not_called()

    @unittest.skipUnless((Path(__file__).resolve().parents[1]/"templates/navigation_features.npz").exists(), "需要本地模板")
    def test_navigation_stop_and_unknown(self):
        c = Cycle(hotkeys=False)
        c.state = Mock(return_value="unknown")
        c.click_tpl = Mock()
        with patch.object(c.session,"wait"):
            self.assertFalse(c.go_hub(2))
        c.state.return_value="dialog"
        self.assertFalse(c.go_hub())
        c.click_tpl.assert_not_called()
        c.state.return_value="map"
        with patch.object(c.session,"wait",side_effect=lambda *a:c.stop("F9")):
            with self.assertRaises(Interrupted):
                c.go_hub()
        self.assertEqual(c.click_tpl.call_count,1)

    @unittest.skipUnless((Path(__file__).resolve().parents[1]/"templates/navigation_features.npz").exists(), "需要本地模板")
    def test_child_cancel(self):
        c = Cycle(hotkeys=False)
        with patch("run_cycle.Bot") as factory:
            child=factory.return_value
            child.runs_done=0
            child.run.side_effect=lambda:c.stop("STOP")
            with self.assertRaises(Interrupted):
                c._child(True)
            child.close.assert_called_once()
        self.assertIsNone(c.current_bot)
        self.assertEqual(c.cycles,0)

    @unittest.skipUnless((ROOT/"templates/navigation_features.npz").exists(), "需要本地模板")
    def test_team_shutdown(self):
        t=Team(max_runs=1,hotkeys=False)
        t.session.stop_file=None
        launched=threading.Event()
        exited=threading.Event()
        def fake_run(bot):
            if bot.label=="队员":
                launched.set()
                if bot.session.cancelled.wait(3):
                    exited.set()
            else:
                if not launched.wait(2):
                    raise RuntimeError("队员未启动")
                bot.stop_code="limit"
            return 0
        with patch("run_team.HERE",self.tmp),patch.object(W,"game_windows",return_value=[{"hwnd":1},{"hwnd":2}]),patch.object(W,"validate"),patch.object(Bot,"run",fake_run):
            self.assertEqual(t.run(),0)
        self.assertTrue(exited.is_set())
        self.assertEqual(t.session.code,"limit")
        self.assertIs(t.leader.session,t.member.session)

    def test_bound_window(self):
        win={"hwnd":100}
        rect=(20,30,200,180)
        img=Image.new("RGB",rect[2:])
        with patch.object(W,"validate",return_value=rect),patch.object(W,"_visible",return_value=True) as vis,patch.object(W,"capture_printwindow",return_value=None),patch.object(W,"capture_screen_rect",return_value=img) as grab,patch.object(W,"find_window") as find:
            self.assertIs(W.capture_bound(win),img)
            vis.return_value=False
            with self.assertRaises(RuntimeError):
                W.capture_bound(win)
            find.assert_not_called()
            grab.assert_called_once_with(*rect)

    def test_press_guards(self):
        win={"hwnd":100}
        s=Session(hotkeys=False)
        key=Target("key",(13,))
        with patch.object(W,"validate",return_value=(0,0,300,200)),patch.object(W,"safe_target",return_value=True) as safe,patch.object(W,"user32") as api:
            api.GetForegroundWindow.return_value=101
            self.foreground.return_value=False
            with self.assertRaises(RuntimeError):
                send(s,0,win,Mock(),Mock(return_value=key),foreground=True)
            api.GetForegroundWindow.return_value=100
            with self.assertRaises(RuntimeError):
                send(s,0,win,Mock(),Mock(side_effect=[key,None]))
            with self.assertRaises(OSError):
                send(s,0,win,Mock(side_effect=OSError()),Mock())
            safe.return_value=False
            with self.assertRaises(RuntimeError):
                send(s,0,win,Mock(),Mock(return_value=key))
            self._transmit.assert_not_called()
            safe.return_value=True
            flags=[]
            def stub(inp):
                flags.append(inp.ki.dwFlags)
                s.stop("F9")
            self._transmit.side_effect=stub
            self.assertTrue(send(s,0,win,Mock(),Mock(return_value=key)))
            self.assertEqual(flags,[0,2])

    def test_rounds(self):
        r=Rounds("barrier")
        for _ in range(19):
            r.sent(Rule("btn_attack",count_as="run"))
            for n in ("btn_ready","txt_continue","txt_continue","barrier_title"):
                r.observe(Rule(n))
        for _ in range(3):
            r.sent(Rule("btn_attack",count_as="run"))
        self.assertEqual((r.attempts,r.started,r.done),(22,19,19))
        r=Rounds("explore")
        enter=Rule("exp_enter",count_as="run")
        boss=Rule("exp_boss",mark="boss")
        r.sent(enter)
        r.observe(boss)
        r.sent(boss)
        self.assertFalse(r.boss_done)
        r.observe(Rule("txt_continue"))
        r.observe(boss)
        self.assertFalse(r.boss_done)
        r.sent(boss)
        r.observe(Rule("txt_continue"))
        r.observe(Rule("exp_map"))
        self.assertTrue(r.boss_done)
        self.assertTrue(r.observe(enter))
        self.assertEqual(r.done,1)

    def test_consensus(self):
        for sequence in [[21,None,None],[None,22],[21,22],[21,21,22,22]]:
            self.assertIsNone(consensus(sequence))
        self.assertEqual(consensus([21,None,22,22]),22)
        self.assertEqual(consensus([0,0]),0)

    def test_ncc(self):
        rng=np.random.default_rng(123)
        a=rng.normal(size=(31,43))
        t=a[-7:,-9:]
        windows=np.lib.stride_tricks.sliding_window_view(a,t.shape)
        centered=windows-windows.mean(axis=(-1,-2),keepdims=True)
        q=t-t.mean()
        expected=(centered*q).sum(axis=(-1,-2))/(np.linalg.norm(q)*np.linalg.norm(centered,axis=(-1,-2)))
        np.testing.assert_allclose(V.ncc_map(a,t),expected,atol=2e-6)
        self.assertFalse(V.ncc_map(np.ones_like(a),t).any())

    @unittest.skipUnless((Path(__file__).resolve().parents[1]/"templates/navigation_features.npz").exists(), "需要本地模板")
    def test_all_configs(self):
        for path in (ROOT/"configs").glob("*.json"):
            b=Bot(path,hotkeys=False,dry_run=True)
            b._maybe_rescale(1923,1083)
            b._maybe_rescale(1282,722)
            self.assertTrue(b.rules)
