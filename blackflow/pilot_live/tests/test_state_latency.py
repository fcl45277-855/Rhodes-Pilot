"""Compaction saves the same state, with no mutable state in the cached schema."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from bfpilot import state, types as T


class StateFormat(unittest.TestCase):
    def test_round_trip_previous_copy_and_annotation_cache(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "offline.json"
            st = T.RunState(run_id="offline", mode="fixture", floor=3)
            st.decisions = [T.DecisionRecord(i, "", "map", "act", "右移", outcome="ok") for i in range(7)]
            st.floors["3"] = m = T.FloorMemory(3, player_cell=(1, 2))
            m.nodes["0,2"] = T.NodeMemo((0,2), "未知的诡秘", T.NodeKind.UNKNOWN_SECRET,
                                       visited_as="不期而遇")
            state.save_state(st, str(f))
            first = json.loads(f.read_text("utf-8"))
            self.assertEqual(T.to_jsonable(st), first)
            self.assertEqual(first["floors"]["3"]["nodes"]["0,2"]["kind"], "未知的诡秘")
            a = state.load_state(str(f), mode="fixture")
            hits = T._schema.cache_info().hits
            b = state.load_state(str(f), mode="fixture")
            self.assertEqual(a, b)
            self.assertGreaterEqual(T._schema.cache_info().hits - hits, 7)
            self.assertIs(a.floors["3"].nodes["0,2"].kind, T.NodeKind.UNKNOWN_SECRET)
            self.assertEqual(a.floors["3"].player_cell, (1,2))
            a.decisions.pop()
            a.floors["3"].nodes["0,2"].label = "不期而遇"
            self.assertEqual(len(b.decisions), 7)
            self.assertEqual(b.floors["3"].nodes["0,2"].label, "未知的诡秘")
            state.save_state(a, str(f))
            self.assertEqual(first, json.loads(f.with_name("offline.prev.json").read_text("utf-8")))
            self.assertEqual(a, state.load_state(str(f), mode="fixture"))
            self.assertFalse(f.with_suffix(".json.tmp").exists())

    def test_clock_header_is_diagnostic_and_must_belong_to_the_same_request(self):
        from contextlib import nullcontext
        from unittest.mock import Mock, patch
        from bfpilot import arkclient
        client = arkclient.ArkClient("live", T.LIVE_PORT, live_flag=True)
        reply = Mock()
        reply.read.return_value = b"ok tap some text [19ms]\\n# total 44ms"
        script = "quiet; tap 640,600"
        with patch.object(client, "_opener") as transport:
            transport.open.return_value = nullcontext(reply)
            for mark, valid in [("1234567890", True), ("99999", False), (None,False),
                                ("-2", False), ("99999999999999999", False), ("bad", False)]:
                reply.headers = {} if mark is None else {"X-Rhodes-Input-Ns": mark}
                with patch.object(arkclient.time, "perf_counter_ns", side_effect=[1230000000, 1240000000]):
                    result = client.run(script)
                self.assertEqual(result.first_input_at, 1.23456789 if valid else None)
                self.assertTrue(result.ok)
                self.assertEqual(transport.open.call_args.args[0].data, script.encode("utf-8"))

    def test_read_breakdown_cannot_survive_a_missing_or_invalid_header(self):
        from contextlib import nullcontext
        from unittest.mock import Mock, patch
        from bfpilot import arkclient
        client = arkclient.ArkClient("live", T.LIVE_PORT, live_flag=True)
        reply = Mock()
        reply.read.return_value = b"# scene=unknown texts=0\n# total 44ms"
        with patch.object(client,"_opener") as transport:
            transport.open.return_value = nullcontext(reply)
            reply.headers = {"X-Rhodes-Read-Us": "12123,20000,4000,80,2,99"}
            self.assertEqual(client.observe().read_ms,
                             dict(grab=12.123,ocr=20.,info=4.,widgets=.08,scene=.002,atlas=.099))
            for bad in (None,"1,12","1,2,3,4,5,6,7","-1,2,3,4,5,6","1,2,3,4,5,999999999",True):
                reply.headers = {} if bad is None else {"X-Rhodes-Read-Us":bad}
                self.assertIsNone(client.observe().read_ms)

    def test_visible_dispatch_labels_do_not_create_selectable_cards(self):
        from bfpilot import parse
        sp = parse.parse_squad_pick([
            "肉鸽选人: 还没选中干员 | 右侧干员: 梅(临时)@1024,184 W@677,320 "
            "IN SCOUTING@988,550 浊心斯卡蒂@981,594 | 探查中不可选: 浊心斯卡蒂"])
        self.assertEqual([(c.name,c.temp) for c in sp.candidates], [("梅",True), ("W",False)])
        self.assertEqual(sp.scouting, ["浊心斯卡蒂"])

    def test_legacy_unknown_fields_missing_defaults_and_scalar_types(self):
        old = {"cell":[3,"-1"], "kind":"○", "label":"○", "old_key":1}
        self.assertEqual(T.from_jsonable(T.NodeMemo, old), T.NodeMemo((3,-1), "○", T.NodeKind.EMPTY))
        self.assertEqual(T.to_jsonable({(3,2):{T.PageKind.MAP}}), {"3,2":["map"]})
        self.assertIs(type(T.to_jsonable(T.PageKind.MAP)), str)
        self.assertIs(T.from_jsonable(bool, True), True)
        self.assertEqual(T.from_jsonable(int, "-10"), -10)
