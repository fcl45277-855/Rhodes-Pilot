from types import SimpleNamespace as NS
from unittest import TestCase, mock
from bfpilot import engine, source_ring as ring, types as T


class RingTest(TestCase):
    @mock.patch.object(engine.time, "sleep")
    def test_recruit_fade_reads_first_page_without_dragging(self, sleep):
        fade = NS(see=NS(raw="# scene=rogue_recruit texts=16\n# info: 可招募: 直接离开 Lv?\n直接离开@439,412"))
        clean = NS(see=NS(raw="# scene=rogue_recruit texts=20\n# info: 可招募: 卡达 Lv60"))
        observe = mock.Mock(side_effect=[fade, clean, fade, fade, fade, clean])
        env = NS(mode="live", client=NS(observe=observe))
        self.assertIs(engine._settled_observation(env), clean)
        self.assertEqual(observe.call_count, 2)
        self.assertIs(engine._settled_observation(env), fade)
        self.assertEqual(observe.call_count, 5)
        self.assertIs(engine._settled_observation(env), clean)
        self.assertEqual(sleep.call_count, 3)

    def test_panel_warning_does_not_require_hidden_cash(self):
        panel = NS(see=NS(raw="移动方式面板开着 地图网格: 行动力耗尽将强制触发追猎"))
        missing = NS(see=NS(raw="地图网格: 行动力8"))
        complete = NS(see=NS(raw="地图网格: 行动力8 源石锭7"))
        env = NS(mode="live", client=NS(observe=mock.Mock(side_effect=[panel, missing, complete])))
        self.assertIs(engine._settled_observation(env), panel)
        self.assertEqual(env.client.observe.call_count, 1)
        self.assertIs(engine._settled_observation(env), complete)

    def test_single_frame_and_conflict_do_not_count(self):
        import numpy as np
        frames = [np.full((720, 1280, 3), i, dtype=np.uint8) for i in range(3)]
        nodes = [NS(xy=(250, 200), rel=(0, -1)), NS(xy=(350, 200), rel=(1, -1))]
        def scores(img, x, y):
            return 55 if (img[0, 0, 0] == 2) == (x == 350) else 0
        with mock.patch.object(ring, "strength", scores):
            self.assertIsNone(ring.match(frames, nodes))
            self.assertIsNone(ring.match([frames[0]]*3, nodes))
            self.assertEqual(ring.match(frames[:2], nodes), (0, -1))

    def test_panel_evidence_veto(self):
        v = T.MapView(template_me=(2, 2), template_fit="吻合", offscreen_count=0, spacing_px=101,
                      nodes=[NS(kind=T.NodeKind.UNKNOWN_OMINOUS, source="view", xy=(640, 295))])
        s = NS(floor=2, difficulty=12, flags={"utopia_present_f2": True, "utopia_range_f2": ["0,3"]})
        with mock.patch.object(ring, "match", return_value=(0, -1)):
            self.assertIsNone(ring.verify(None, s, v))
            s.flags["utopia_range_f2"] = ["0,2"]
            self.assertTrue(ring.verify(None, s, v))
            self.assertEqual(v.utopia_outline, (0, -1, 3))

    def test_loaded_part_briefly_reads_walk_without_toast(self):
        pending = NS(kind="move_mode", data={"stage":"closing","loaded_name":"试作外骨骼"})
        a = NS(see=NS(raw="地图网格: 源石锭34 行动力7 移动方式=徒步"))
        b = NS(see=NS(raw="地图网格: 源石锭34 行动力7 移动方式=加工品"))
        env = NS(mode="live",state=NS(pending=pending),client=NS(observe=mock.Mock(side_effect=[a,b])))
        self.assertIs(engine._settled_observation(env), b)
        env.client.observe = mock.Mock(return_value=a)
        self.assertIs(engine._settled_observation(env), a)
        self.assertEqual(env.client.observe.call_count, 2)
        pending.data["reverified"] = True
        self.assertIs(engine._settled_observation(env), a)
        self.assertEqual(env.client.observe.call_count, 3)

    def test_retry_unread_dot_only(self):
        a = NS(see=NS(raw="地图网格: 未知节点@539,496"))
        b = NS(see=NS(raw="地图网格: 空节点"))
        env = NS(mode="live", client=NS(observe=mock.Mock(side_effect=[a,b])))
        self.assertIs(engine._settled_observation(env), b)
        env.client.observe = mock.Mock(return_value=a)
        self.assertIs(engine._settled_observation(env), a)
        self.assertEqual(env.client.observe.call_count, 5)
        c = NS(see=NS(raw="地图网格: 最接近的版型也有3处对不上"))
        merged = NS(see=NS(raw="地图网格: 未知的诡秘未知的凶戾@588,315"))
        env.client.observe = mock.Mock(side_effect=[c, merged, b])
        self.assertIs(engine._settled_observation(env), b)
