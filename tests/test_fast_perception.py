"""Native-pixel comparison, stable transitions and box timing without a controller."""
from collections import Counter
from importlib.util import find_spec
import sys
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from recognition.scripts import arkbattle, arkinfo

with patch.object(sys, "path", list(sys.path)), patch.dict(sys.modules, {"arkinfo": arkinfo}):
    from recognition.scripts import arkd, arkflow


class OverlayGuards(TestCase):
    def test_formation_and_squad_fade(self):
        def w(text, x, y):
            return dict(t=text, n=arkd.norm(text), x=x, y=y, w=50, h=24)
        quick = w("快捷编队",954,20)
        team = [quick,w("开始行动",950,637),w("编队上限",29,671)]
        picking = [w("技能",61,313),w("分支+",236,316)]
        ok = w("确认",1157,688)
        for words in [team+picking,[quick,ok],[w("快捷编队",861,14),*picking,ok]]:
            self.assertEqual(arkd.Engine.scene(None,None,words),"rogue_team_transition")
            self.assertEqual(arkinfo.info(None,None,words,"rogue_team_transition"),
                             ["编队和选人页仍有重叠，等待切换完成"])
        for words in [team,picking+[ok],[quick,w("确认",220,390)],picking+[w("快捷编队",912,490)]]:
            self.assertFalse(arkd._team_transition(words))

    def test_item_card_blocks_underlying_event_and_direct_choose(self):
        words=[dict(t=t,x=x,y=y,w=w,h=h) for t,x,y,w,h in (
            ("异铁小圆盾",558,255,132,33), ("所有我方单位的防御力+15%",560,308,236,22),
            ("被歌颂的影子",148,489,146,35),("天",1146,431,88,85),("X",622,528,46,41))]
        with patch.object(arkinfo,"fix_item",side_effect=lambda name:name):
            self.assertIn("关闭: ✕@645,548",arkinfo._detail_card(words))
            self.assertNotIn("关闭:",arkinfo._detail_card(words[:-1]))
        caller = Mock()
        caller.e.screen.return_value=(None,words)
        with self.assertRaisesRegex(arkflow.FlowFail,"物品说明"):
            arkflow.rogue_choose(caller,["1"])
        caller.e.tap.assert_not_called()
        caller.e.drag.assert_not_called()


class OfflineIsolation(TestCase):
    def test_simulated_controller_never_imports_or_overwrites_live_stage(self):
        import os
        e = NS(frozen=None)
        with (patch.dict(os.environ, ARKFAST_OFFLINE="1"),
              patch.object(arkinfo, "_battle_data", return_value={"stages":{"败叶":{}}}),
              patch.object(arkbattle, "find_stage", return_value={"id":"example"}),
              patch("builtins.open") as op, patch.object(os, "makedirs") as mkdir):
            with self.assertRaises(arkbattle.BattleFail):
                arkbattle._stage_map(e)
            arkinfo.remember_stage(e, "败叶", "居民据点")
            self.assertEqual(arkbattle._stage_map(e)[0], "败叶")
            self.assertFalse(arkinfo.utopia_record(e, "血色空脉", {"name": "黑流地脉"}))
            self.assertFalse(arkinfo.utopia_icon_learn(e, None, "黑流地脉"))
            op.assert_not_called()
            mkdir.assert_not_called()


class InMemoryDispatch(TestCase):
    def test_client_to_first_controller_request(self):
        """No listener or network. Carry a real request through both HTTP adapters."""
        from collections import Counter
        from contextlib import nullcontext
        from email.message import Message
        from io import BytesIO
        import os
        from pathlib import Path
        with patch.object(sys, "path", [str(Path(__file__).parents[1]/"blackflow/pilot_live"), *sys.path]):
            from bfpilot import arkclient, engine, types as T
        client = arkclient.ArkClient("live", T.LIVE_PORT, live_flag=True)
        env = NS(client=client,mode="live",dry_run=False,validate=False,invocation_actions=0)
        fake = NS(lock=nullcontext(),frame=None,dry=False,controller=Mock(),stats=Counter())
        links = []
        def issue(script):
            if "tap 640,600" in script:
                arkd.Engine.tap(fake,640,600)
            return "ok [19ms]\n# total 44ms"

        def transport(request,timeout):
            h = arkd.Handler.__new__(arkd.Handler)
            h.path = request.selector
            h.headers = Message()
            for key,value in request.header_items():
                h.headers[key] = value
            h.headers["Content-Length"] = str(len(request.data))
            h.rfile, h.wfile = BytesIO(request.data), BytesIO()
            response = Message()
            h.send_header = response.__setitem__
            h.send_response, h.end_headers = Mock(), Mock()
            h.do_POST()
            links.append(h.headers.get("X-Rhodes-Frame"))
            h.send_response.assert_called_once_with(200)
            return nullcontext(NS(headers=response,read=h.wfile.getvalue))

        action = T.Action(T.ActKind.CLOSE,"关闭",script="tap 640,600; ready 3")
        with patch.object(client._opener,"open",side_effect=transport), patch.dict(
                arkd.STATE,engine=fake), patch.dict(os.environ, ARKFAST_OFFLINE=""), patch.object(
                arkd,"Runner",return_value=NS(run=issue)):
            status,res,_,info = engine.execute(env,T.Decision(T.DecisionKind.ACT, action))
            self.assertEqual(status,"acted")
            self.assertIsNotNone(res.first_input_at)
            self.assertGreaterEqual(info["dispatch_to_input_ms"],0)
            self.assertEqual(client.sent,["quiet; tap 640,600; ready 3"])
            client.post("see")
            client.post("see")
            self.assertTrue(links[0].isdigit())
            self.assertEqual(links, [links[0], links[0], None])
            client.post("quiet; parts")
            client.post("see")
            self.assertTrue(links[3].isdigit())
            self.assertEqual(links[3], links[4])
            self.assertIsNone(client.run("quiet; see").first_input_at)
            self.assertEqual(arkd._input_meter.first,0)
            fake.controller.post_click.assert_called_once_with(640,600)


class Clock:
    def __init__(self):
        self.now = 0.

    def perf_counter(self):
        return self.now

    def sleep(self, duration):
        self.now += duration


@skipUnless(find_spec("cv2") and find_spec("numpy"), "recognition libraries required")
class NamedButtonWait(TestCase):
    def setUp(self):
        import numpy as np
        self.clock = Clock()
        self.img = np.zeros((720,1280,3), np.uint8)
        self.hit = (700,400,"确认招募",1)
        self.e = NS(frame=self.img, dirty=False, frozen=None, cfg={"find_timeout":.5},
                    tap=Mock(), cap=Mock(return_value=self.img))
        self.runner = arkd.Runner(self.e)
        timer = patch.object(arkd,"time",self.clock)
        timer.start()
        self.addCleanup(timer.stop)

    def test_missed_label_and_skip_icon_poll_at_the_start_interval(self):
        calls = []
        def detect(*args, **kwargs):
            calls.append(self.clock.now)
            self.clock.sleep(.063)
            return self.hit if len(calls)==2 else None
        self.runner.probe = detect
        self.assertEqual(self.runner.locate(arkd.Target("确认招募")), self.hit)
        self.assertAlmostEqual(calls[1]-calls[0], .08)
        calls.clear()
        self.e.widget = detect
        self.e.ocr = Mock(return_value=[])
        self.runner._single_wait = True
        self.runner.do_widget("skip", [])
        self.assertAlmostEqual(calls[1]-calls[0], .08)
        self.e.ocr.assert_called_once()
        self.e.tap.assert_called_once_with(700,400)

    def test_slow_ocr_counts_towards_stability_but_still_takes_another_image(self):
        for age in (.02,.12):
            self.e._capture_tick = (id(self.img), self.clock.now)
            self.clock.sleep(age)
            start = self.clock.now
            self.assertEqual(self.runner.steady(arkd.Target("确认招募"), self.hit), self.hit)
            self.assertAlmostEqual(self.clock.now-start, max(0., .07-age))
        self.assertEqual(self.e.cap.call_count, 2)

    def test_faded_label_cannot_be_tapped_at_the_old_offset(self):
        def erase():
            self.img[399:401,699:701] = 0  # very small mean difference
        self.e.cap = erase
        for optional in (True,False):
            self.img[399:401,699:701] = 250
            self.runner.locate = Mock(side_effect=[(700,460,"确认招募",1),None])
            self.runner.probe = Mock(return_value=None)
            cmd = ["确认招募+0,60","nowait"]
            if optional:
                self.assertIn("skip", self.runner.do_tap(cmd, optional=True))
            else:
                with self.assertRaisesRegex(arkd.Fail,"disappeared"):
                    self.runner.do_tap(cmd)
        self.e.tap.assert_not_called()

    def test_moving_label_is_followed_until_stable_only(self):
        def animate():
            self.img[:] = 255-self.img
        self.e.cap = animate
        self.runner.locate = Mock(return_value=self.hit)
        moved = (728,420,"确认招募",1)
        self.runner.probe = Mock(return_value=moved)
        self.runner.do_tap(["确认招募", "nowait"])
        self.e.tap.assert_called_once_with(728,420)
        self.assertEqual(self.runner.probe.call_count, 2)
        self.runner.probe = Mock(side_effect=[moved,self.hit]*3)
        self.assertIsNone(self.runner.steady(arkd.Target("确认招募"), self.hit, max_s=.22))


@skipUnless(find_spec("cv2") and find_spec("numpy"), "recognition libraries required")
class ItemPixels(TestCase):
    def test_channel_bounds_match_reductions_even_on_sliced_and_empty_crops(self):
        import numpy as np
        rng = np.random.default_rng(245)
        frame = rng.integers(0, 256, (148, 250, 3), dtype=np.uint8)
        for sample in (frame, frame[4:49, 101:206], frame[::2, ::-1], frame[:0],
                       frame[:1, :1], frame.astype(np.int16)-129, frame[..., :2]):
            lo, hi = arkinfo._channel_bounds(sample)
            np.testing.assert_array_equal(lo, sample.min(axis=2))
            np.testing.assert_array_equal(hi, sample.max(axis=2))
            self.assertEqual(lo.dtype, sample.dtype)
            self.assertEqual(hi.dtype, sample.dtype)

    def test_price_components_keep_only_valid_glyphs_including_high_ids(self):
        import numpy as np
        labels = np.arange(400, dtype=np.int32).reshape(20,20)
        for keep in ([16], [6, 260, 399], [1, 3, 17, 321]):
            mask = arkinfo._glyph_mask(labels, 400, keep)
            self.assertEqual(mask.dtype, np.uint8)
            np.testing.assert_array_equal(mask, np.isin(labels, keep))

    def test_summary_preserves_thresholds_and_edges_before_morphology(self):
        import cv2
        import numpy as np
        frame = np.random.default_rng(17).integers(0, 256, (720,1280,3), dtype=np.uint8)
        frame[190, 255:261] = [[120,0,0],[121,0,0],[150,150,150],[151,151,151],
                               [200,140,200],[200,139,200]]
        for sample in (frame, frame[:350,:580]):
            hi, lo = sample.max(axis=2).astype(np.int16), sample.min(axis=2).astype(np.int16)
            expected = ((hi > 120) & ((hi-lo > 60) | (lo > 150))).astype(np.uint8)
            expected[:, :255] = expected[:, 1165:] = expected[:190] = expected[665:] = 0
            with patch.object(cv2, "morphologyEx", wraps=cv2.morphologyEx) as close:
                arkinfo.summary_cells(sample)
            np.testing.assert_array_equal(close.call_args.args[0], expected)
        self.assertEqual(arkinfo.summary_cells(frame[:150]), [])

    def test_tile_black_threshold_applies_to_all_three_channels(self):
        import numpy as np
        frame = np.full((218,550,3), 70, dtype=np.uint8)
        frame[54:154, 46:146] = (25, 25, 25)
        for index in range(3):
            start = 173 + index * 120
            frame[54:154, start:start+100] = (0, 0, 0)
            frame[54:154, start:start+100, index] = 26
        roi = (23, 17, 506, 186)
        self.assertEqual(arkinfo._dark_tiles(frame, roi), [(96,103)])
        self.assertEqual(arkinfo._dark_tiles(frame.astype(np.int16), roi), [(96,103)])


@skipUnless(find_spec("cv2") and find_spec("numpy"), "recognition libraries required")
class FreshFrames(TestCase):
    def setUp(self):
        import numpy as np
        self.img = np.zeros((720, 1280, 3), np.uint8)
        self.e = arkd.Engine.__new__(arkd.Engine)
        self.e.frame = self.img
        self.e.cfg = {"find_timeout": 3.}
        self.e.stats = Counter()
        self.e._ocr_memo = None
        self.e._layout = lambda img: None
        self.e._gray_tpl = {}

    def test_widgets_join_before_the_next_frame_and_never_control_the_game(self):
        import threading
        current = threading.get_ident()
        e = self.e
        e.dirty, e.words, e.fast_ocr = False, None, object()
        e._gray_tpl = {f:None for files,_,_ in arkd.WIDGETS.values() for f in files}
        started = threading.Event()
        calls = []
        def widgets(frame):
            calls.append((threading.get_ident(), frame is self.img))
            started.set()
            return ["confirm@908,440"]
        def read():
            self.assertEqual(threading.get_ident(),current)
            self.assertTrue(started.wait(4))
            return e.frame, [{"t":"确认"}]
        e.widgets, e.screen = widgets, read
        tm = {}
        r = arkd.Runner(e)
        words, icons = r._read_dump_frame(tm)
        self.assertEqual(icons,["confirm@908,440"])
        self.assertEqual(words,[{"t":"确认"}])
        self.assertEqual(len(calls),1)
        self.assertTrue(calls[0][1])
        self.assertNotEqual(calls[0][0],current)
        self.assertTrue(tm["ocr"]>=0 and tm["widgets"]>=0)
        # A different frame returned by screen() invalidates the icons.
        e.screen = lambda: (self.img.copy(), words)
        self.assertIsNone(r._read_dump_frame({})[1])
        self.assertEqual(len(calls),2)
        # No templates, no accelerated OCR, battle time or an already
        # decoded frame all take the original caller-only path.
        for field, value in (("_gray_tpl",{}),("fast_ocr",None),("dp_clock",{}),("words",[])):
            with patch.object(e,field,value,create=True):
                self.assertIsNone(r._read_dump_frame({})[1])
        self.assertEqual(len(calls),2)
        # Do not cache a failed result as an empty list of controls.
        e.screen = lambda: (self.img,words)
        e.widgets = Mock(side_effect=ValueError("test"))
        with patch.object(arkd,"log"):
            self.assertEqual(r._read_dump_frame({}), (words,None))
        e.widgets.assert_called_once()

    def test_map_geometry_requires_all_pixels_text_and_settings(self):
        e = self.e
        e._map_readout = None
        e.nodes = object()
        e.dry, e.dirty, e.frozen = False, False, None
        labels = [{"t": "未知的诡秘", "x": 780, "y": 270}]
        def read(*, ap=5, floor=2, panel=False, cover=False):
            return arkinfo._map_readout(e, e.frame, labels, 870, floor, ap, panel, cover)
        with (patch.object(arkinfo, "rogue_map", return_value={}) as build,
              patch.object(arkinfo, "floor_fill") as fill,
              patch.object(arkinfo, "rogue_map_lines", return_value=["地图网格"]),
              patch.object(arkinfo, "floor_lines", return_value=["整层地图(MAA楼层版型 floor-2-10, 吻合: 看到"]) as floor,
              patch.object(arkinfo, "utopia_cover_lines", return_value=["实托邦范围"])):
            first = read()
            e.frame = self.img.copy()
            self.assertEqual(read(), first)
            build.assert_called_once()
            e.frame[0,0,1] += 1  # even one pixel outside the node area invalidates reuse
            read()
            labels[0]["t"] = "秘境行商"
            read()
            read(ap=4)
            read(floor=3)
            read(panel=True)
            self.assertIn("实托邦范围", read(cover=True))
            self.assertEqual(build.call_count, 7)
            e.dirty = True
            read(cover=True)
            e.dirty = False
            e.frozen = self.img
            read(cover=True)
            e.frozen = None
            self.assertEqual(build.call_count, 9)
            floor.return_value = ["整层地图(MAA楼层版型 floor-2-10, 基本吻合: 看到"]
            read()
            read()
            self.assertEqual(build.call_count, 11)
            floor.return_value = ["整层地图(MAA楼层版型 floor-2-10, 吻合: 看到"]
            fill.side_effect = ValueError("incomplete")
            read()
            read()
            self.assertEqual(build.call_count, 13)

    def test_layout_and_button_caches_are_distinct(self):
        e = self.e
        e.nodes = NS(image=Mock(return_value=None))
        self.assertIsNone(arkd.Engine._layout(e, self.img))
        self.assertEqual(len(e._layout_cache),1)
        self.assertEqual(e.widgets(self.img),[])
        self.assertEqual(len(e._icon_cache),len(arkd.WIDGETS))
        self.assertFalse(e._layout_cache.keys() & e._icon_cache.keys())

    def test_forward_scores_require_exact_crop_and_current_portraits(self):
        import cv2
        import numpy as np
        rng = np.random.default_rng(95)
        port = rng.integers(0, 255, (96, 112, 3), dtype=np.uint8)
        tile = port[9:81, 22:94].copy()
        e = NS(roster={"甲": port})
        with patch.object(arkbattle, "roles_of", return_value={"guard"}), patch.object(
                cv2, "matchTemplate", wraps=cv2.matchTemplate) as match:
            first, same = arkbattle._forward_scores(e, [tile, tile.copy()])
            self.assertEqual(first, same)
            self.assertAlmostEqual(first[0][0], 1, places=5)
            self.assertEqual(match.call_count, 3)
            self.assertEqual(arkbattle._forward_scores(e, [tile])[0], first)
            self.assertEqual(match.call_count, 3)
            tile[1, 1, 2] ^= 1
            arkbattle._forward_scores(e, [tile])
            self.assertEqual(match.call_count, 6)
            port[10, 10, 1] ^= 1
            arkbattle._forward_scores(e, [tile])
            self.assertEqual(match.call_count, 9)
            e.roster["乙"] = e.roster.pop("甲")
            self.assertEqual(arkbattle._forward_scores(e, [tile])[0][0][1], "乙")
            self.assertEqual(match.call_count, 12)

    def test_forward_new_portrait_rescores_only_that_name_including_ties(self):
        import numpy as np
        rng = np.random.default_rng(101)
        samples = [rng.integers(0,255,(92,92,3),dtype=np.uint8) for _ in range(5)]
        tiles = [p[10:82,10:82].copy() for p in samples]
        for shortlist in (False, True):
            with self.subTest(shortlist=shortlist), patch.object(arkbattle,"roles_of",return_value={"guard"}):
                e = NS(roster={str(i):p for i,p in enumerate(samples[:4])})
                def inspect():
                    return arkbattle._forward_scores(e,tiles,shortlist=shortlist)
                inspect()
                for label, photo in (("new",samples[4]),("tied", samples[1])):
                    e.roster[label] = photo
                    with patch.object(arkbattle,"_portrait_score",wraps=arkbattle._portrait_score) as exact:
                        result = inspect()
                        self.assertEqual(exact.call_count,len(tiles))
                    self.assertEqual(result,arkbattle._forward_scores(NS(roster=e.roster),tiles))
                self.assertEqual({n for _,n in result[1][:2]}, {"tied","1"})
                self.assertEqual(result[-1][0][1], "new")
                # A removal can bring a previously discarded competitor back.
                e.roster.pop("new")
                with patch.object(arkbattle,"_portrait_score",wraps=arkbattle._portrait_score) as exact:
                    result = inspect()
                    self.assertEqual(exact.call_count,len(tiles)*len(e.roster))
                self.assertEqual(result,arkbattle._forward_scores(NS(roster=e.roster),tiles))

    def test_forward_parallel_ranking_matches_sequential_including_runner_up(self):
        import numpy as np
        rng = np.random.default_rng(96)
        portraits = {f"干员{i}": rng.integers(0, 255, (80, 84, 3), dtype=np.uint8) for i in range(65)}
        tiles = [p[:72, :72].copy() for p in list(portraits.values())[-2:]]
        with patch.object(arkbattle, "roles_of", return_value={"guard"}):
            with patch.object(arkbattle.os, "cpu_count", return_value=1):
                slow = arkbattle._forward_scores(NS(roster=portraits), tiles)
            with patch.object(arkbattle.os, "cpu_count", return_value=4):
                fast = arkbattle._forward_scores(NS(roster=portraits), tiles)
        self.assertEqual(fast, slow)
        self.assertEqual([row[0][1] for row in fast], ["干员63", "干员64"])

    def marker_inputs(self):
        self.img[20:33, 161:221] = 244
        self.img[22:39, 1107:1167] = 236
        old = self.img.copy()
        old[127:142, 954:1064] = 234
        new = old.copy()
        def capture():
            self.e.frame = new
            return new
        self.e.dry = self.e.dirty = False
        self.e.frozen = None
        self.e.frame = old
        self.e.frame_t = arkflow.time.time()
        self.e.cap = Mock(side_effect=capture)
        self.e.ocr = Mock(return_value=[dict(t="步行前往")])
        return (self.img, [], None), (old, [], None), new

    def test_fast_marker_reads_new_frame_and_button(self):
        ref, panel, new = self.marker_inputs()
        hit = dict(here=(200, 200), position_only=True, zoom=1.)
        with patch.object(arkinfo, "rogue_map", return_value=hit) as detect:
            frame, buttons, model = arkflow._scout_marker_frame(self.e, ref, panel)
        self.assertIs(frame, new)
        self.assertEqual(buttons[0]["t"], "步行前往")
        self.assertTrue(model["panel_crop"])
        self.assertEqual(detect.call_count, 2)
        self.e.ocr.assert_called_once_with(new, (880, 495, 400, 109))

    def test_fast_marker_rejects_camera_motion_hud_drift_and_pending_battle(self):
        hit = dict(here=(200, 200), position_only=True, zoom=1.)
        for y, x in ((20, 162), (24, 1110), (128, 957)):
            ref, panel, new = self.marker_inputs()
            new[y:y+5, x:x+5] = 0
            with patch.object(arkinfo, "rogue_map") as detect:
                self.assertIsNone(arkflow._scout_marker_frame(self.e, ref, panel))
                detect.assert_not_called()
        ref, panel, new = self.marker_inputs()
        with patch.object(arkinfo, "rogue_map", side_effect=[hit, dict(hit, here=(208, 200))]):
            self.assertIsNone(arkflow._scout_marker_frame(self.e, ref, panel))
            self.e.ocr.assert_not_called()
        ref, panel, new = self.marker_inputs()
        self.e.ocr.return_value = [dict(t="出发前往")]
        with patch.object(arkinfo, "rogue_map", return_value=hit), self.assertRaises(arkflow.FlowFail):
            arkflow._scout_marker_frame(self.e, ref, panel)

    def test_changed_pixel_at_odd_coordinates_forces_fresh_word(self):
        def raw(img, roi, **kwargs):
            x, y, w, h = roi
            self.assertTrue(x <= 957 < x+w and y <= 121 < y+h)
            return [dict(x=938, y=109, w=40, h=22, t=str(img[121, 957, 2]))]
        self.e._ocr_raw = Mock(side_effect=raw)
        self.e.ocr(self.img)[0]["t"] = "caller edit"
        self.assertEqual(self.e.ocr(self.img)[0]["t"], "0")
        self.img[121, 957, 2] = 1
        self.assertEqual(self.e.ocr(self.img)[0]["t"], "1")
        self.assertEqual(self.e._ocr_raw.call_count, 2)
        self.assertEqual(self.e.stats["ocr_partial"], 1)

    def test_different_screen_uses_fresh_full_ocr(self):
        self.e._ocr_raw = Mock(return_value=[])
        self.e.ocr(self.img)
        self.e.ocr(self.img + 128)
        self.assertEqual(self.e._ocr_raw.call_args.args[1], (0, 0, 1280, 720))
        self.assertEqual(self.e._ocr_raw.call_count, 2)

    def test_partial_ocr_does_not_split_a_chain_of_touching_words(self):
        # A change near the left edge must pull the adjacent words into the
        # same read, even if the OCR detector returned them right-to-left.
        words = [dict(x=x, y=10, w=20, h=20) for x in reversed(range(5, 170, 23))]
        changed = self.img.copy()
        changed[13, 7] = 1
        rects = self.e._changed_rects(self.img, changed, words, [])
        self.assertEqual(len(rects), 1)
        x, y, w, h = rects[0]
        self.assertTrue(all(x <= d["x"] and d["x"]+d["w"] <= x+w for d in words))

    def test_transient_digit_failure_does_not_cache_an_empty_price(self):
        region = (188, 247, 65, 30)
        self.e._line_raw = Mock(side_effect=["", "7"])
        with patch.object(arkinfo, "_OCR_CACHE", {}):
            self.assertEqual([arkinfo._cached_ocr(self.e, self.img, region) for _ in range(3)], ["", "7", "7"])
        self.assertEqual(self.e._line_raw.call_count, 2)

    def test_region_cache_is_scoped_by_pixels_location_and_recognizer(self):
        self.e._line_raw = Mock(side_effect=["7", "8", "9", "", "4"])
        self.e._ocr_raw = Mock(return_value=[dict(x=4, y=5, w=12, h=12, t="7")])
        region = (0, 0, 100, 90)
        self.assertEqual(self.e.ocr_line(self.img, region), "7")
        self.img[301, 201] = 143
        self.assertEqual(self.e.ocr_line(self.img, region), "7")
        self.e.ocr(self.img, region)[0]["t"] = "caller edit"
        self.assertEqual(self.e.ocr(self.img, region)[0]["t"], "7")
        self.e._ocr_raw.assert_called_once()
        self.assertEqual(self.e.ocr_line(self.img, (101, 0, 100, 90)), "8")
        self.img[1, 21, 2] = 1
        self.assertEqual(self.e.ocr_line(self.img, region), "9")
        self.img[1, 21, 2] = 2
        self.assertEqual(self.e.ocr_line(self.img, region), "")
        self.assertEqual(self.e.ocr_line(self.img, region), "4")

    def test_widget_hit_or_miss_invalidated_by_crop_change(self):
        import cv2
        self.e.nodes = NS(image=lambda name: self.img[:10,:10].copy())
        with patch.object(cv2, "matchTemplate", wraps=cv2.matchTemplate) as match:
            self.e.widget("loading", self.img)
            self.img[0, 0, 2] = 1
            self.e.widget("loading", self.img)
            self.assertEqual(match.call_count, 1)
            self.img[235, 491, 2] = 1
            self.e.widget("loading", self.img)
            self.assertEqual(match.call_count, 2)

    def test_box_pause_waits_for_transition_then_stable_pair(self):
        for kind, expected in (("still", .6), ("changing", .6), ("stable", .27)):
            clock = Clock()
            self.e.cap = lambda: self.img + (0 if kind == "still" else 80 if kind == "stable" else int(clock.now*150))
            with self.subTest(kind=kind), patch.object(arkflow, "time", clock):
                arkflow._box_pause(NS(e=self.e, breathe=clock.sleep), self.img, .6)
                self.assertAlmostEqual(clock.now, expected)

    def _map_frame(self, panel=False):
        f = self.img.copy()
        f[650:670,925:956] = 225
        if panel:
            f[543:563,1150:1185] = 230
        else:
            f[503:513,45:64] = 250
            f[566:576,45:63] = 250
        return f

    def test_map_wait_requires_visible_controls_stable_camera_ap_and_prices(self):
        import numpy as np
        panel = self._map_frame(True)
        tpl = np.random.default_rng(213).integers(0,255,(28,18),dtype=np.uint8)
        self.e._gray_tpl["marker", 1.] = tpl
        panel[304:332,471:489] = tpl[:,:,None]
        words = [dict(t=t,s=.98) for t in ("行动力", "零件箱", "指挥等级")]
        bare = self._map_frame()
        with patch.dict(sys.modules, arkinfo=arkinfo):
            target = arkd.Runner._map_target
            pick = ["quiet","tap 530,344","ready 3"]
            self.assertEqual(target((bare,words),pick),"node")
            self.assertEqual(target((bare,words),["quiet","tap 55,573","ready 3"]),"map")
            self.assertIsNone(target((panel,words),pick))
            self.assertIsNone(target((bare,words),["quiet","tap 1194,550","ready 8"]))
            self.assertIsNone(target((bare,words),pick+["see"]))
            self.assertIsNone(target((bare,words+[dict(t="出发前往",s=1)]),pick))
            self.assertEqual(target((panel,words+[dict(t="步行前往",s=1)]),
                                    ["quiet","tap 40,420","ready 3"]),"map")
        with patch.object(arkinfo,"ap_read",return_value=("4",True,[])) as ap:
            key = arkinfo.map_wait_key(self.e,panel,"node")
            self.assertEqual(key,("4",471,304))
            self.assertEqual(arkinfo.map_wait_key(self.e,panel,"node",key),key)
            self.assertIsNone(arkinfo.map_wait_key(self.e,bare,"node",key))
            for shift in (-4,-1,1,4):
                moved = panel.copy()
                moved[300:336] = np.roll(panel[300:336],shift,axis=1)
                self.assertIsNone(arkinfo.map_wait_key(self.e,moved,"node",key))
            for changed in (("5",True,[]),("4",False,[]),None):
                ap.return_value = changed
                self.assertIsNone(arkinfo.map_wait_key(self.e,panel,"node",key))
        self.assertTrue(arkd.Runner._map_text_still(panel,panel,"node"))
        for y,x in [(40,220),(31,1210),(682,771),(548,1156)]:
            other = panel.copy()
            other[y,x] = 120
            self.assertFalse(arkd.Runner._map_text_still(panel,other,"node"))

    def test_close_box_only_shortens_matching_map_return(self):
        bare = self._map_frame()
        origin = ("4",bare[646:715,743:1256].copy())
        for case in ("ok","cap","button","ap","incomplete","other"):
            clock = Clock()
            def capture():
                new = bare.copy()
                new[350:580,430:830] = int(clock.now*200)
                if case=="cap" or (case=="incomplete" and self.e.cap.call_count%2):
                    new[677,782] = 32
                if case=="button":
                    new[:,0:80] = 0
                return new
            self.e.cap = Mock(side_effect=capture)
            with self.subTest(case=case), patch.object(arkflow,"time",clock), patch.object(
                    arkinfo,"ap_read",return_value=("5" if case=="ap" else "4",True,[])):
                last = arkflow._box_pause(NS(e=self.e,breathe=clock.sleep),self.img,.5,
                                          origin=None if case=="other" else origin)
                self.assertAlmostEqual(clock.now,.27 if case=="ok" else .5)
                self.assertEqual(last is not None,case=="ok")

    def test_map_wait_does_not_fall_through_to_generic_shortcut(self):
        for case in ("valid","camera","unreadable","wrong","feedback","loading"):
            clock = Clock()
            e = self.e
            e.frozen, e.dry, e.dp_clock, e.pre_tap = None, False, None, self._map_frame()
            panel = self._map_frame(True)
            panel[155:487,185:895] = 114
            e.cap = Mock(return_value=panel)
            e.widget = Mock(return_value=case=="loading")
            def labels(frame, roi):
                if roi[0]==700:
                    return "正在提交反馈" if case=="feedback" else ""
                if roi[0]==1122:
                    return "" if case=="unreadable" else "行动力"
                return "无法抵达" if case=="wrong" else "步行前往"
            e.ocr_line = labels
            r = arkd.Runner(e)
            r._rogue_terminal = r._fast_ready = True
            r._map_destination = "node"
            r.breathe = clock.sleep
            with self.subTest(case=case), patch.dict(sys.modules,arkinfo=arkinfo), patch.object(
                    arkd,"time",clock), patch.object(arkinfo,"map_wait_key",
                    return_value=None if case=="camera" else ("4",540,250)) as key:
                ms,why = r.wait_ready(max_s=.39)
                if case=="valid":
                    self.assertEqual(why,"ready")
                    self.assertLess(ms,390)
                    self.assertGreaterEqual(key.call_count,3)
                else:
                    self.assertEqual(why,"timeout")

    def test_just_settled_frame_only_reaches_the_immediate_linked_observation(self):
        clock = Clock()
        clock.time = clock.perf_counter
        e = self.e
        e._previous_ui = (self.img, [])
        e.dry, e.frozen, e.dirty = False, None, True
        def capture():
            e.frame = self.img.copy() if clock.now < .1 else self.img + 95
            e.frame_t, e.dirty, e.words = clock.now, False, None
            return e.frame
        e.tap = Mock(side_effect=lambda x, y: setattr(e, "pre_tap", self.img))
        e.cap = Mock(side_effect=capture)
        e.widget, e.ocr_line = Mock(return_value=False), Mock(return_value="")
        r = arkd.Runner(e)
        r._frame_link, r.breathe = "42", clock.sleep
        with patch.object(arkd, "time", clock):
            self.assertIn("ok ready ready", r.run("quiet; tap 640,600; ready 3"))
            offered = e._settled_ui
            self.assertEqual(offered[0], "42")
            for why in ("valid", "different", "late", "clock", "battle", "dirty", "replaced", "other"):
                with self.subTest(why=why):
                    e._settled_ui = offered
                    e.frame = offered[1].copy() if why=="replaced" else offered[1]
                    e.frame_t = offered[2]
                    e.dirty = why == "dirty"
                    e.dp_clock = object() if why == "battle" else None
                    clock.now = e.frame_t + {"clock": -.01, "late": .11}.get(why, .01)
                    if why == "other":
                        arkd.Runner(e).run("quiet")
                    reader = arkd.Runner(e)
                    reader._frame_link = "43" if why == "different" else "42"
                    statuses = []
                    reader.dump = lambda *args: statuses.append(e.dirty)
                    reader.run("see")
                    reader.run("see")
                    self.assertEqual(statuses, [why != "valid", True])
            self.assertEqual(e.stats["ready_frame"], 1)

    def test_identical_new_capture_may_reuse_menu_analysis_once(self):
        e = self.e
        e.dry,e.frozen,e.dirty,e.dp_clock,e.tipped = False,None,True,None,set()
        e.words = None
        e._ocr_raw = Mock(return_value=[dict(t="购买",n="购买",x=1150,y=126,w=45,h=23,s=.98)])
        e.scene = Mock(return_value="rogue_run")
        e.widgets = Mock(return_value=[])
        def capture():
            e.frame,e.dirty,e.words = self.img.copy(),False,None
            return e.frame
        e.cap = Mock(side_effect=capture)
        def read(cmd="see"):
            r = arkd.Runner(e)
            r.atlas = Mock()
            return r.run(cmd)
        with patch.dict(sys.modules,arkinfo=arkinfo), patch.object(
                arkinfo,"info",return_value=["商店=诡意行商"]) as parse:
            self.assertIn("商店=",read())
            self.assertIn("商店=",read())
            self.assertEqual((e.cap.call_count, parse.call_count), (2,1))
            read()
            self.assertEqual(parse.call_count,2)
            self.img[20,243,2] ^= 1
            read()
            self.assertEqual(parse.call_count,3)
            read("quiet")
            read()
            self.assertEqual(parse.call_count,4)
            e.widgets.return_value = ["loading@410,60"]
            read()
            self.assertEqual(parse.call_count,5)
            self.assertEqual(e.stats["menu_recheck"],1)
        for line in ("地图网格:","失与得·交换页","希望=?","右上提示:","正在提交反馈","遮挡"):
            self.assertFalse(arkd.Runner._static_details("rogue_run",["商店=秘境行商",line]))
        self.assertFalse(arkd.Runner._static_details("in_battle",["战利品:"]))

    def test_terminal_tap_preserves_loading_and_feedback_checks(self):
        clock = Clock()
        self.e.tap = Mock(side_effect=lambda x, y: setattr(self.e, "pre_tap", self.img))
        self.e.cap = Mock(side_effect=lambda: self.img if clock.now < .2 else self.img + 90)
        self.e.widget = Mock(side_effect=lambda name, img: clock.now < .85)
        self.e.ocr_line = Mock(side_effect=["反馈", ""])
        self.e.settle = Mock(return_value=100.)
        r = arkd.Runner(self.e)
        r.breathe = clock.sleep
        with patch.object(arkd, "time", clock):
            report = r.run("quiet; tap 640,600; ready 8")
        self.assertIn("ok ready ready", report)
        self.e.tap.assert_called_once_with(640,600)
        self.e.settle.assert_not_called()
        self.assertGreaterEqual(self.e.widget.call_count, 3)
        self.assertEqual(self.e.ocr_line.call_count, 2)
        self.assertGreaterEqual(clock.now, 1.2)

    def test_only_verified_splash_taps_use_the_short_wait(self):
        r = arkd.Runner(self.e)
        self.e.cap = Mock(return_value=self.img)
        calls = []
        r.step = lambda cmd: calls.append(cmd)
        for button in ("确认招募", "雇佣", "招募并增益", "确认购买"):
            calls.clear()
            r.run(f"quiet; expect {button}; tap 1179,676; ready 2")
            self.assertEqual(calls[2], "tap 1179,676" + ("" if button == "确认购买" else " nowait"))
            self.assertEqual(calls[-1], "ready 2")

    def test_single_wait_for_recruit_and_its_verified_splash_only(self):
        r = arkd.Runner(self.e)
        self.e.cap = Mock(return_value=self.img)
        calls = []
        r.step = calls.append
        r.run("quiet; expect 确认招募; tap 1179,676; ready 1")
        self.assertEqual(calls[-2], "tap 1179,676 nowait")
        self.assertEqual(calls[-1], "ready 1")
        self.e._recruit_splash = True
        r.run("quiet; tap 640,600; ready 1")
        self.assertEqual(calls[-2], "tap 640,600 nowait")
        r.run("quiet; tap 640,600; ready 1")
        self.assertEqual(calls[-2], "tap 640,600")

    def test_small_digit_motion_resets_smart_wait(self):
        frame = self.img.copy()
        frame[250:340,600:720] = 216
        shimmer = frame.copy()
        shimmer[35:160,:280] += 7
        self.assertTrue(arkd.Runner._stable_controls(frame, shimmer))
        shimmer[291,647,1] -= 9
        self.assertFalse(arkd.Runner._stable_controls(frame, shimmer))
        shimmer[291,647] = 216
        shimmer[33,333,0] += 48
        self.assertFalse(arkd.Runner._stable_controls(frame, shimmer))

    def test_new_capture_invalidates_grey_image_even_if_buffer_was_reused(self):
        self.e.frozen = None
        self.e.controller = Mock()
        self.e.controller.post_screencap.return_value.get.return_value = self.img
        old = self.e.gray(self.e.cap())
        self.img[65, 224] = 255
        new = self.e.gray(self.e.cap())
        self.assertEqual(old[65,224], 0)
        self.assertEqual(new[65,224], 255)

    def test_trailing_particle_needs_exact_aligned_second_node_name(self):
        w = dict(t="作战：", x=653, y=540, w=55, h=25, s=.86)
        def read(*words):
            return arkinfo._punctuated_node(self.e, self.img, words, 673, 517, 1.713, 1200)
        with patch.object(arkinfo, "_rogue_names", return_value=(set(), {"作战", "紧急作战"})), \
                patch.object(arkinfo, "_cached_ocr", return_value="作战") as line:
            self.assertEqual(read(w), "作战")
            self.assertEqual(line.call_args.args[2], (648,542,50,28))
            for args in [(w,w), (dict(w, s=.6),), (dict(w, x=691),), (dict(w, t="交战："),),
                         (dict(w, t="紧急作战："),), (dict(w, t="作战"),)]:
                self.assertIsNone(read(*args))
            line.return_value = "作战："
            self.assertIsNone(read(w))

    def test_short_line_hint_is_positive_only_and_failure_retries_natively(self):
        r = arkd.Runner(self.e)
        fast = self.e.fast_ocr = Mock()
        fast.label_hint.side_effect = ["确认购买", "购买", RuntimeError("offline")]
        self.e.ocr_line = Mock(return_value="完整读数")
        for expect in ("确认购买", "完整读数", "完整读数", "完整读数"):
            self.assertEqual(r._preview_line(self.img,(926,475,116,35),("确认购买",)), expect)
        self.assertEqual(fast.label_hint.call_count, 3)
        self.assertEqual(self.e.ocr_line.call_count, 3)

    def test_scroll_wait_is_bound_to_the_correct_list(self):
        target = arkd.Runner._scroll_target
        def words(*labels):
            return [dict(t=t,s=.96,x=152,y=491,w=97,h=26) for t in labels]
        wb = words("确认招募","放弃","把券存下来")
        wm = words("指挥等级", "直接耗尽", "选择移动方式")
        we = words("目标生命值","指挥等级","零件箱","桑尼的邀请")
        for w in we[:3]:
            w["y"] = 10
        ws = words("目标生命值","指挥等级","零件箱","出售","购买","售卖")
        for labels in (we, ws):
            labels[2].update(x=746, y=653)
        for cmd,labels,kind in (("swipe 1060,550 1060,300",wm,"movement"),
                                ("drag 1100,380 500,380",wb,"stored"),("drag 500,380 1100,380",wb,"stored"),
                                ("swipe 1040,500 1040,250",we,"options"),("swipe 800,520 800,300",ws,"goods")):
            script = ["quiet",cmd,"ready 2"]
            self.assertEqual(target(labels,script),kind)
            self.assertIsNone(target(labels+words("确定这么做？"),script))
            self.assertIsNone(target(labels,script + ["tap 100,100"]))
            self.assertIsNone(target(labels,script[1:]))
            self.assertIsNone(target(labels[:-1],script))
            if kind in ("options", "goods"):
                moved = [dict(w, x=502) if w["t"] == "零件箱" else w for w in labels]
                self.assertIsNone(target(moved,script))

    def test_scrolled_shop_event_and_roster_must_stop_changing(self):
        for dest, moving in (("stored",(200,230)), ("options",(203,241)), ("goods",(183,110))):
            with self.subTest(dest=dest):
                img = self.img + 70
                img[180:240, 472:813] = 200
                other = img.copy()
                other[moving] = 0
                self.assertTrue(arkd.Runner._opening_still(img, other, dest))
                other[203,770,1] = 163
                self.assertFalse(arkd.Runner._opening_still(img, other, dest))
                other[203,770,1] = 200
                other[657,1145,0] = 95
                self.assertFalse(arkd.Runner._opening_still(img, other, dest))

    def test_movement_ignores_only_background_not_ap_or_uses(self):
        img = self.img.copy()
        other = img.copy()
        other[175,430,2] = 237
        self.assertTrue(arkd.Runner._opening_still(img,other,"movement"))
        for point in ((60,1210), (221,937), (565,1200), (403,895)):
            trial = other.copy()
            trial[point] = 241
            self.assertFalse(arkd.Runner._opening_still(img,trial,"movement"))

    def test_recruit_list_wait_ignores_only_background(self):
        for case in ("fast","wrong","changed_digit","feedback","generic","squads","squads_moving","squads_wrong"):
            with self.subTest(case=case):
                clock = Clock()
                e = self.e
                e.dry, e.frozen, e.pre_tap = False, None, self.img
                e.widget = Mock(return_value=False)
                e.tap = Mock(side_effect=AssertionError("read only"))
                def frame():
                    screen = self.img + 70
                    screen[155:200,540:980] = 210
                    screen[100:560,0:340] = 80 if e.cap.call_count%2 else 160
                    if case.startswith("squads"):
                        screen[396:629,:] = 70
                        screen[457:475,80:1200] = 210
                        if case == "squads_moving":
                            screen[458:468,355:357] = 210 if e.cap.call_count%2 else 70
                    if case == "changed_digit":
                        screen[170:180,650:654] = 210 if e.cap.call_count%2 else 70
                    return screen
                e.cap = Mock(side_effect=frame)
                def line(img,roi):
                    if roi[0]==600:
                        return "选择分队" if case!="squads_wrong" else "选择招募组合"
                    if roi[0]==1070:
                        return "存下来" if case=="wrong" else "选择助战"
                    return "提交反馈" if case=="feedback" else ""
                e.ocr_line = line
                r = arkd.Runner(e)
                r._rogue_terminal = True
                r._opening_destination = None if case=="generic" else "operators"
                if case.startswith("squads"):
                    r._opening_destination = "squads"
                r.breathe = clock.sleep
                with patch.object(arkd,"time",clock):
                    ms, why = r.wait_ready(max_s=1.5)
                self.assertEqual(why, "ready" if case in ("fast","squads") else "timeout")
                if case in ("fast","squads"):
                    self.assertLess(ms, 490)

    def test_intro_only_finishes_on_two_aligned_skip_controls_and_clean_ocr(self):
        for case in ("ok", "existing", "toast", "text", "moving", "loading", "no_intro", "single"):
            with self.subTest(case=case):
                clock = Clock()
                r = arkd.Runner(self.e)
                r.breathe = clock.sleep
                r._intro = case != "no_intro"
                self.e.frozen, self.e.dry, self.e.pre_tap = None, False, self.img
                self.e.cap = lambda: self.img + (120 if round(clock.now * 20) % 2 else 60)
                self.e.tap = Mock(side_effect=AssertionError("wait must not tap"))
                def widget(name, frame):
                    if name == "loading":
                        return case == "loading"
                    if frame is self.img and case != "existing":
                        return None
                    if case == "single" and not .24 <= clock.now < .3:
                        return None
                    return (1220 + (round(clock.now * 20) % 2 if case == "moving" else 0), 44)
                self.e.widget = widget
                def ocr(frame, roi):
                    if roi[0] == 1175:
                        return "SKIP" if case != "text" else "SKIP?"
                    return "正在提交反馈" if case == "toast" else ""
                self.e.ocr_line = ocr
                with patch.object(arkd, "time", clock):
                    ms, reason = r.wait_ready(max_s=.75)
                self.assertEqual(reason, "ready" if case == "ok" else "timeout")
                self.assertGreaterEqual(ms, 295 if case == "ok" else 749)
                self.e.tap.assert_not_called()

    def test_only_a_fresh_substantial_pan_saves_the_unchanged_timeout(self):
        for age, diff, dirty, fast in ((.1, 35, False, True), (.1, 8, False, False),
                                      (1., 35, False, False), (.1, 35, True, False)):
            clock = Clock()
            clock.time = lambda: clock.now + 4.
            self.e.frozen, self.e.dry, self.e.dirty = None, False, dirty
            self.e.frame_t = 4. - age
            self.e.drag = Mock()
            self.e.cap = Mock(return_value=self.img + diff)
            with patch.object(arkd, "time", clock):
                self.e.pan_map(100, -20)
            self.e.drag.assert_called_once_with(640, 380, 740, 360)
            self.assertGreaterEqual(clock.now, .12)
            self.assertEqual(clock.now < .45, fast)

    def test_slow_capture_already_showing_the_next_screen(self):
        from types import SimpleNamespace
        for case in ("still", "feedback", "changed_digit", "unchanged"):
            with self.subTest(case=case):
                clock = Clock()
                dest = self.img + 48
                dest[200:400, 300:420] = 220
                e = SimpleNamespace(dry=False, frozen=None, pre_tap=self.img)
                e.widget = Mock(return_value=None)
                e.ocr_line = Mock(side_effect=["提交反馈", ""] if case == "feedback" else [""])
                def cap():
                    clock.sleep(.19)
                    current = dest.copy()
                    if case == "changed_digit" and e.cap.call_count == 2:
                        current[233, 391, 1] = 0
                    return self.img if case == "unchanged" else current
                e.cap = Mock(side_effect=cap)
                r = arkd.Runner(e)
                r._rogue_terminal = True
                r.breathe = clock.sleep
                with patch.object(arkd, "time", clock):
                    ms, why = r.wait_ready(max_s=1.5)
                if case == "unchanged":
                    self.assertEqual(why, "timeout")
                else:
                    self.assertEqual(why, "ready")
                    if case == "still":
                        self.assertEqual(e.cap.call_count, 3)
                        self.assertLess(ms, 650)
                    else:
                        self.assertGreater(e.cap.call_count, 3)

    def test_fast_plateau_requires_a_stable_native_frame(self):
        for kind in ("static", "flicker", "loading", "feedback", "black", "unchanged"):
            with self.subTest(kind=kind):
                clock = Clock()
                r = arkd.Runner(self.e)
                r.breathe = clock.sleep
                r._fast_ready = True
                start = self.img + 12
                start[::16] = 77
                self.e.frozen, self.e.dry, self.e.pre_tap = None, False, start
                def frame():
                    if kind == "unchanged":
                        return start
                    if kind == "black":
                        return self.img
                    f = start + 94
                    if kind == "flicker":
                        f[231, 391, 2] = round(clock.now * 99) % 180
                    return f
                self.e.cap = frame
                self.e.widget = lambda name, f: kind == "loading" and clock.now < .6
                self.e.ocr_line = lambda f, roi: "提交" if kind == "feedback" and clock.now < .55 else ""
                with patch.object(arkd, "time", clock):
                    ms, reason = r.wait_ready(max_s=1.6)
                if kind == "static":
                    self.assertGreaterEqual(ms, 280)
                    self.assertLess(ms, 400)
                elif kind in ("black", "unchanged"):
                    self.assertEqual(reason, "timeout")
                else:
                    self.assertGreaterEqual(ms, 400 if kind == "flicker" else 600)

    def test_close_move_panel_polls_only_for_ap_then_still_checks_server(self):
        for case in ("toast","server","blocked","plain"):
            clock = Clock()
            r = arkd.Runner(self.e)
            r.breathe = clock.sleep
            r._closing_move = case != "plain"
            after = self.img + 61
            self.e.pre_tap, self.e.dry, self.e.frozen = self.img, False, None
            self.e.cap = lambda: after
            self.e.widget = lambda *a: None
            self.e.ocr_line = lambda *a: "提交" if case=="server" and clock.now<1.18 else ""
            def glyph(image):
                return ("4", True, []) if clock.now >= .87 and case!="blocked" else None
            with self.subTest(case=case), patch.dict(sys.modules, {"arkinfo":arkinfo}), \
                    patch.object(arkinfo, "ap_read",side_effect=glyph) as ap, patch.object(arkd,"time",clock):
                ms, reason = r.wait_ready(3)
                self.assertEqual(reason, "ready")
                if case=="plain":
                    ap.assert_not_called()
                    self.assertLess(ms,600)
                elif case=="blocked":
                    self.assertTrue(1850<=ms<=1950,ms)
                elif case=="toast":
                    self.assertTrue(870<=ms<=1030,ms)
                else:
                    self.assertGreaterEqual(ms,1180)

    def test_small_leave_prompt_requires_two_matches_and_a_quiet_screen(self):
        for case in ("confirmed", "missing", "one_hit", "preexisting"):
            clock = Clock()
            r = arkd.Runner(self.e)
            r.breathe = clock.sleep
            r._leave_prompt = True
            self.e.frozen, self.e.dry = None, False
            before = self.img + 55
            after = before.copy()
            after[532:565, 1111:1201] = 154
            self.e.pre_tap = before
            self.e.cap = lambda: after
            self.e.widget = lambda *a: None
            self.e.ocr_line = lambda *a: ""
            def marker(name, frame):
                self.assertEqual(name, "肉鸽离开确认")
                if case == "preexisting" or (frame is after and (
                        case == "confirmed" or case == "one_hit" and clock.now < .19)):
                    return 1156, 548, name
            self.e.node_hit = marker
            with self.subTest(case=case), patch.object(arkd, "time", clock):
                ms, reason = r.wait_ready(3)
                if case == "confirmed":
                    self.assertEqual(reason, "ready")
                    self.assertTrue(550 <= ms < 850, ms)
                else:
                    self.assertNotEqual(reason, "ready")
                    self.assertGreaterEqual(ms, 2999)

    def test_fused_wait_keeps_the_named_checks_and_skips_no_actions(self):
        r = arkd.Runner(self.e)
        self.e.cap = Mock(return_value=self.img)
        calls = []
        r.step = lambda cmd: calls.append((cmd, r._leave_prompt, r._single_wait))
        r.run("quiet; expect 离开; tap 1219,546; ready 3; tap? @肉鸽离开确认; ready 8")
        self.assertEqual([c[0] for c in calls], ["quiet", "expect 离开", "tap 1219,546 nowait",
                          "ready 3", "tap? @肉鸽离开确认 nowait", "ready 8"])
        self.assertTrue(calls[3][1])
        self.assertFalse(calls[5][1])
        calls.clear()
        r.run("quiet; expect 血橙; tap 713,463; wait 确认购买 3")
        self.assertEqual([c[0] for c in calls][-2:], ["tap 713,463 nowait", "wait 确认购买 3"])
        r.run("quiet; skip; ready 1")
        self.assertTrue(calls[-2][2])
        r.run("quiet; tap 713,463; ready 3; tap? 无关按钮; ready 5")
        self.assertEqual(calls[-4][0], "tap 713,463")
        self.assertEqual(calls[-2][0], "tap? 无关按钮")

    def test_short_or_nonterminal_wait_keeps_original_settle(self):
        self.e.tap = Mock()
        self.e.settle = Mock(return_value=100.)
        r = arkd.Runner(self.e)
        r.wait_ready = Mock(return_value=(550., "ready"))
        r.run("quiet; tap 640,600; ready 1")
        r.run("quiet; tap 640,600; ready 8; quiet")
        self.assertEqual(self.e.settle.call_count, 2)
