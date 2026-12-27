from pathlib import Path
import os
import unittest
from unittest.mock import patch
from PIL import Image
import wincap as W
from actions import Target


class MuMuTests(unittest.TestCase):
    def test_mode_and_multiple_devices(self):
        hosts = [dict(hwnd=i, pid=i, rect=(0,0,1280,720), title="test") for i in (1,2)]
        with patch.dict(os.environ, ONMYOJI_CLIENT=""), patch.object(W, "list_windows", return_value=hosts), \
             patch.object(W, "proc_name", lambda i: "onmyoji.exe" if i == 1 else "MuMuNxDevice.exe"), \
             patch.object(W, "_display", lambda w: w["hwnd"] + 10):
            self.assertEqual(W.find_window()["hwnd"], 1)
            os.environ["ONMYOJI_CLIENT"] = "mumu"
            self.assertEqual(W.find_window()["display"], 12)
            hosts.append(dict(hosts[1], hwnd=3, pid=3))
            with self.assertRaises(W.WindowLost):
                W.find_window()

    def test_scale(self):
        for kind, coords in (("point",(100,50)), ("drag",(100,50,1250,700)), ("area",(20,50,100,90))):
            self.assertEqual(Target(kind, coords).physical(W.MUMU_SIZE,(2564,1444)).coords,
                             tuple(v*2 for v in coords))
        with self.assertRaises(RuntimeError):
            Target("point",(1282,99)).physical(W.MUMU_SIZE,(2560,1440))

    def test_background_capture_without_windows(self):
        import mumu_touch as M
        with patch.object(W, "validate", return_value=(50,110,1280,720)), \
             patch.object(W, "capture_printwindow", return_value=None) as windows, \
             patch.object(W, "capture_screen_rect", side_effect=AssertionError), \
             patch.object(M, "capture_android", return_value=Image.new("RGB",W.MUMU_SIZE,"white")):
            self.assertEqual(W.capture_bound(dict(hwnd=111,display=222)).size, W.MUMU_SIZE)
            windows.assert_not_called()

    def test_retry_incomplete_frame(self):
        import mumu_touch as M
        import struct
        from unittest.mock import Mock
        data = struct.pack("<IIII",640,360,1,1) + bytes([20,80,120,255])*(640*360)
        with patch.object(M,"endpoint",return_value=("adb",)), \
             patch.object(M.subprocess,"run",side_effect=[Mock(stdout=b""),Mock(stdout=data)]) as run:
            win = {"_connected":"local"}
            im = M.capture_android(win)
            self.assertNotIn("_connected",win)
            self.assertEqual(run.call_count,2)
            self.assertEqual(im.getpixel((44,55)),(20,80,120))

    def test_retry_timeout_stops(self):
        import mumu_touch as M
        with patch.object(M,"endpoint",return_value=("adb",)), \
             patch.object(M.subprocess,"run",side_effect=M.subprocess.TimeoutExpired("adb",4)) as run:
            with self.assertRaisesRegex(RuntimeError,"安卓取图失败"):
                M.capture_android({})
            self.assertEqual(run.call_count,2)

    def test_android_touch_rechecks_before_press(self):
        from actions import send, TargetChanged
        from runtime import Session
        import mumu_touch as M
        session = Session(dry_run=False, hotkeys=False)
        rect = (1223,378,2560,1440)
        frame = Image.new("RGB", W.MUMU_SIZE)
        win = dict(hwnd=111,display=222)
        target = Target("area", (1078,457,132,34))
        with patch.object(W,"validate",return_value=rect), \
             patch.object(M,"endpoint",return_value=("adb","-s","local")), \
             patch.object(M,"game_size",return_value=(2560,1440)), \
             patch.object(M,"run",return_value="") as event:
            def attempt(second):
                sequence = iter([target, second])
                return send(session, session.checkpoint(), win, lambda:frame, lambda img:next(sequence))
            self.assertTrue(attempt(target))
            event.assert_called_once()
            self.assertEqual(event.call_args.args[:6], ("adb","-s","local","shell","input","tap"))
            first = win["_last_android_tap"]
            self.assertLessEqual(abs(first[0]-2284), 6)
            self.assertLessEqual(abs(first[1]-945), 6)
            self.assertTrue(attempt(target))
            self.assertNotEqual(win["_last_android_tap"], first)
            event.reset_mock()
            with self.assertRaises(TargetChanged):
                attempt(None)
            with self.assertRaises(TargetChanged):
                attempt(Target("area",(100,200,130,50)))
            event.assert_not_called()

    def test_wrong_android_app(self):
        import mumu_touch as M
        with patch.object(M,"run",return_value="cur=2560x1440 mCurrentFocus=Window{123 u0 launcher/home}"):
            with self.assertRaises(RuntimeError):
                M.game_size(("mock",))

    @unittest.skipUnless((Path(__file__).resolve().parents[1]/"templates/navigation_features.npz").exists(), "需要本地模板")
    def test_android_map_spacing_and_missing_parts(self):
        from pathlib import Path
        from bot import Bot
        from run_cycle import Cycle
        root = Path(__file__).resolve().parents[1]
        with Image.open(root/"templates/exp_map.png") as src:
            strip = src.convert("RGB")
        frame = Image.new("RGB",W.MUMU_SIZE,(30,30,30))
        cycle = Cycle(dry_run=True,hotkeys=False)
        bot = Bot(root/"configs/explore.json",dry_run=True,hotkeys=False)
        bot.rounds.active = bot.rounds.boss_sent = bot.rounds.boss_reward = True
        for start,end,dx in [(0,78,0),(85,115,4)]:
            frame.paste(strip.crop((start,0,end,34)),(993+start+dx,597))
        self.assertIsNone(cycle.m.match(frame,"exp_map"))
        frame.paste(strip.crop((116,0,170,34)),(1116,597))
        self.assertEqual(cycle.state(frame),"map")
        with Image.open(root/"templates/exp_back.png") as back:
            frame.paste(back,(10,10))
        rule,_ = bot.choose(frame)
        self.assertEqual(rule.when,"exp_map")
        bot.rounds.observe(rule)
        self.assertTrue(bot.rounds.boss_done)
        self.assertEqual(bot.choose(frame)[0].when,"exp_back")

    @unittest.skipUnless((Path(__file__).resolve().parents[1]/"templates/navigation_features.npz").exists(), "需要本地模板")
    def test_hub_after_last_ticket(self):
        from run_cycle import Cycle
        cycle = Cycle(dry_run=True, hotkeys=False)
        frame = Image.new("RGB", W.MUMU_SIZE)
        found = {"exp_chapter", "exp_back"}
        with patch.object(cycle.m, "match", side_effect=lambda img, name, *a, **kw: name in found), \
             patch("run_cycle.barrier_button", return_value=True) as button, \
             patch.object(cycle.tickets, "read", return_value={"count":0}) as tickets:
            self.assertEqual(cycle.diagnose(frame), ("hub", {"count":0}))
            tickets.return_value = {"count":None}
            self.assertEqual(cycle.state(frame), "unknown")
            tickets.return_value = {"count":0}
            button.return_value = None
            self.assertEqual(cycle.state(frame), "unknown")
            button.return_value = True
            found.remove("exp_chapter")
            self.assertEqual(cycle.state(frame), "unknown")
            found.add("exp_chapter")
            with patch("run_cycle.marker", return_value=True):
                self.assertEqual(cycle.state(frame), "trial")

    def test_tap_bounds(self):
        from mumu_touch import tap_position
        scale = lambda x,y: (x*2,y*2)
        for target, center in [(Target("point",(0,0)),(0,0)),
                               (Target("area",(12,5,6,5)),(15,7))]:
            previous = None
            for _ in range(100):
                x,y = tap_position(target,target,center,(18,10),scale,previous,{})
                self.assertTrue(target.accepts(x,y))
                self.assertTrue(0 <= x < 18 and 0 <= y < 10)
                self.assertNotEqual(scale(x,y),previous)
                previous = scale(x,y)
            self.assertEqual(tap_position(target,target,center,(18,10),scale,None,
                                         {"offset_radius":0}),center)
        tiny = Target("area",(5,6,1,1))
        self.assertEqual(tap_position(tiny,tiny,(5,6),(18,10),scale,(10,12),{}),(5,6))

    def test_server_recovery_before_connect(self):
        import mumu_touch as M
        import json
        info = json.dumps({"0":dict(pid=123,is_android_started=True,main_wnd="000F",
                              adb_host_ip="127.0.0.1",adb_port=16384)})
        with patch.object(W,"proc_path",return_value="root/nx_device/15.0/shell/MuMuNxDevice.exe"), \
             patch.object(M,"run",side_effect=[info,RuntimeError("server"),"", "", "connected","device"]) as call:
            cmd=M.endpoint(dict(pid=123,hwnd=15))
            self.assertEqual(cmd[-1],"127.0.0.1:16384")
            self.assertEqual(call.call_args_list[2].args[-1],"start-server")
            self.assertEqual(call.call_args_list[4].args[-2],"connect")
