"""Offline checks. The optional recording tests read only the original input streams."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from blackflow.battlerec import recorder as rec


class Opening(unittest.TestCase):
    def test_lake_skill_candidates_follow_camera_and_measurement_time(self):
        def tap(t, x, y):
            return dict(t0=t, t1=t+.06, x0=x, x1=x, y0=y, y1=y)
        touches = [tap(23.4,604,304), tap(23.92,869,418),
                   tap(38.74,488,301), tap(40.05,720,584),
                   tap(107.02,759,300), tap(110.81,899,408),
                   tap(140.73,585,297), tap(141.3,884,396)]
        reads = [dict(t=112.38, raw="# total 1892ms\n"), dict(t=114.686, raw="# total 2291ms\n")]
        candidates = rec.skillpress.review_presses("湖中魇", touches, reads)
        self.assertEqual([s["gestures"] for s in candidates], [[1,2],[5,6],[7,8]])
        self.assertEqual([s.get("device") for s in candidates], ["侦测器",None,"侦测器"])
        self.assertEqual(candidates[1]["side"], (3,5))
        self.assertEqual(candidates[1]["panel_reads"], [0])
        self.assertEqual(candidates[1]["after_reads"], [1])
        self.assertFalse(any(s["confirmed"] for s in candidates))

    def test_detector_is_not_a_deployment_or_an_auto_entry(self):
        import sys
        pilot = Path(__file__).resolve().parents[1] / "blackflow" / "pilot_live"
        with patch.object(sys, "path", [str(pilot), *sys.path]):
            from bfpilot import autoreplay as ar
        cast = dict(type="device_skill", n=1, operator="侦测器", tile=[3,4],
                    skill_name="反隐", trigger={"kills":0}, frames=[23,24], gestures=[14,15])
        plan = dict(stage="湖中魇", stage_id="ro6_e_t_5", variant="emergency",
                    replay_status="learning_only", steps=[cast])
        steps, errors = ar.steps_from_user_confirmed(plan, {}, review_only=True)
        self.assertFalse(errors)
        self.assertEqual(steps[0].note, "关卡装置")
        self.assertEqual(ar.ark_script(steps[0]), "skill 3,4")
        self.assertTrue(ar.steps_from_user_confirmed(plan, {})[1])
        self.assertTrue(rec.retention._action_complete(cast, 1))
        for changes in (dict(tile=[4,3]),dict(owner="褐果"),dict(skill_name="积微成著")):
            invalid = {**cast, **changes}
            self.assertFalse(rec.retention._action_complete(invalid, 1))
            self.assertTrue(ar.steps_from_user_confirmed(dict(plan,steps=[invalid]), {}, review_only=True)[1])

    def test_full_width_bar(self):
        for xs in ((66,182,299,415,532,648,764,880,997,1113,1229),
                   (64,178,291,405,519,636,754,872,991,1109,1229),
                   tuple(round(66 + i * 1163 / 11) for i in range(12))):
            cards = [dict(x=x, y=660) for x in xs]
            self.assertEqual(rec.S.clean_bar(cards), (cards, []))
            for bad in (cards[:4] + cards[5:], cards + [dict(x=508,y=666)],
                        [*cards[:3],dict(x=413,y=601),*cards[4:]]):
                self.assertTrue(rec.S.clean_bar(bad)[1])

    def test_squad_choice_invalidates_previous_formation(self):
        ark, rd, video = Mock(last_ms=1), Mock(), Mock()
        tr = rec.BattleTracker(stage="趁火打劫")
        args = SimpleNamespace(see_every=1.5, pre_see_every=.7, cards_every=.45)
        st = dict(cap=None, video=video, next_cards=float("inf"), stage_q_done=True, bg=None, vw=None)
        for i, scene in enumerate(("formation", "rogue_squad_pick", "formation")):
            st["next_see"] = 0
            path = f"{i}.jpg"
            ark.see_shot.return_value = (scene, path)
            with patch.object(rec.S, "from_see", return_value=dict(
                    src="see", scene=scene, t=i+1, frame=str(i), field=[], bar=[])):
                rec._poll_once(args, ark, tr, rd, st)
            video.remember_formation.assert_called_with(path if i != 1 else None, i+1)
        video.add.assert_not_called()
        self.assertEqual(ark.see_shot.call_count, 3)

    def test_first_battle_read_is_recorded(self):
        ark, rd, video = Mock(last_ms=1), Mock(), Mock()
        ark.see_shot.return_value = ("first", "first.jpg")
        ark.see.return_value = "first"
        tr = rec.BattleTracker(stage="败叶")
        args = SimpleNamespace(see_every=1.5, pre_see_every=.7, cards_every=.45)
        st = dict(cap=rec.Capture(90,25), video=video, next_see=0, next_cards=float("inf"),
                  stage_q_done=True, bg=None, vw=None)
        with patch.object(rec.S,"from_see",side_effect=lambda raw,t,h:
                          dict(src="see", scene="in_battle", t=t, frame=h, field=[], bar=[])), \
                patch.object(rec,"_take_frame",side_effect=lambda *a: a[4].update(frame_file="start.jpg")) as take, \
                patch.object(rec,"_print_events"):
            rec._poll_once(args, ark, tr, rd, st)
        video.add.assert_called_once_with("first.jpg",tr.battle_start_t)
        self.assertEqual(take.call_args.args[-2:],("first.jpg","start"))
        self.assertTrue(st["cap"].started)
        self.assertNotIn("start",[x[2] for x in st["cap"].q])

    def test_recorded_deployments(self):
        root = Path(rec.HERE).parent / "desktop_app/userdata/sessions/20261227-081252/pilot/battles"
        cases = {
            "20261227-105455_送别仪式": (114, [
                ("维什戴尔",4,4,"right"), ("酒神",4,6,"left"), ("凛御银灰",3,6,"up"),
                ("凯尔希·思衡托",4,5,"right"), ("冻河",1,6,"up"), ("机械师",5,6,"left"), ("酒神",4,6,"left")]),
            "20261227-105939_败叶": (150, [
                ("机械师",4,8,"left"), ("凛御银灰",7,7,"down"), ("凯尔希·思衡托",6,8,"left"),
                ("冻河",5,9,"left"), ("酒神",6,6,"left"), ("凛御银灰",7,7,"left"), ("维什戴尔",5,7,"up")])}
        if not root.exists():
            self.skipTest("local battle recordings unavailable")
        for name,(spent,expected) in cases.items():
            path = root / name
            for vision in (False,True):
                with self.subTest(battle=name, vision=vision):
                    snaps,meta,bm = rec.load_recording(str(path))
                    stage = meta["args"]["stage"]
                    tr = rec.BattleTracker(stage=None if stage=="auto" else stage)
                    tr.battlemap = bm
                    for s in snaps:
                        tr.feed(s)
                    tr.finalize()
                    if vision:
                        v = rec.load_vision(str(path))
                        self.assertTrue(v)
                        tr = rec.rerun(tr, v)
                        rec.apply_facing(tr, rec.vision_records(tr.snaps, v))
                    rec.apply_recorded_touches(tr, rec.dragface.load_touches(str(path/"touches.jsonl")))
                    plan = rec.planner.build_plan(tr,rec_dir=str(path),battlemap=bm,autopilot_dir=rec.DEST["autopilot"])
                    deployments = [a for a in plan["actions"] if a["type"] == "deploy"]
                    actions = [a for a in deployments if a.get("role") != "召唤物"]
                    # The worker occupies the fourth deployment slot and costs
                    # 5 DP. It is a stage device, never a seventh required operator.
                    expected_all = list(expected)
                    has_worker = name.endswith("_送别仪式")
                    if has_worker:
                        expected_all.insert(3, ("罗德岛临时雇员",3,5,"up"))
                        self.assertEqual((deployments[3]["role"], deployments[3]["cost_paid"]), ("召唤物",5))
                        self.assertNotIn("罗德岛临时雇员",[r["name"] for r in plan["squad"]])
                    self.assertEqual([(a["operator"], *a["tile"], a["direction"]) for a in deployments],
                                     expected_all)
                    devices = [(a["name"], a["tile"], a["direction"])
                               for a in plan.get("token_cards", []) if a.get("stage_device")]
                    self.assertEqual(devices, [("罗德岛临时雇员",[3,5],"up")] if has_worker else [])
                    self.assertEqual(len(deployments), len(expected) + len(devices))
                    self.assertEqual(sum(a["cost_paid"] for a in deployments), spent)
                    times = [a["drag"]["wall_seconds"][0] for a in actions]
                    self.assertEqual(times, sorted(times))
                    self.assertEqual(len(set(times)), len(actions))
                    self.assertIn("开战后拖动", rec.summary_text(tr,plan))
                    self.assertEqual([(a["operator"], *a["tile"], a["direction"]) for a in actions], expected)
                    self.assertTrue(all(a["direction_source"]=="drag" for a in deployments))
                    clock = plan["run"]["dp_clock"]
                    self.assertEqual((clock["dp0"],clock["spent"]),(40,spent))
                    self.assertFalse(any("没对上部署" in s for s in plan["notes"]))
