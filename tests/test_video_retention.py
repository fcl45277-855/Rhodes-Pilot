import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from blackflow.battlerec import retention
from blackflow.battlerec.battle_video import BattleVideo


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class VideoRetention(unittest.TestCase):
    def test_reviewed_tail_requires_transition_three_matches_and_settlement(self):
        import io
        import hashlib
        from PIL import Image, ImageDraw
        raw = self.folder.parent.parent / "raw"
        raw.mkdir()
        page = raw / "10_trivial.txt"
        page.write_text("关卡(成功通过) 本次作战生命变化0 完美的战术", encoding="utf8")
        def frame(match, wide):
            im = Image.new("L", (1280, 720))
            draw = ImageDraw.Draw(im)
            for x in ((543, 557, 586, 600) if wide else (545, 559, 584, 598)):
                top = 32 if not match and (x < 570 if wide else x == 559) else 22
                draw.rectangle((x+2, top, x+11, top+6), fill=255)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=95)
            return buf.getvalue()
        def check(flags, corrupt=False, wide=False):
            chunks = [frame(x, wide) for x in flags]
            self.movie.write_bytes(b"".join(chunks))
            self.index.write_text("".join(json.dumps([i, sum(map(len, chunks[:i])), len(b)])+"\n"
                                          for i, b in enumerate(chunks)), encoding="utf8")
            hashes = [hashlib.sha256(b).hexdigest() for b in chunks]
            if corrupt:
                hashes[-1] = ""
            proof = dict(recording=self.folder.name, final_video_kills=16, tail_sha256=hashes,
                         settlement="raw/10_trivial.txt")
            report = dict(stage="关卡", verification=proof, authorization="standing",
                          verified_by="agent", replay_status="learning_only")
            result = dict(self.result, kills=15)
            if wide:
                proof.update(final_video_kills=40, mission_complete_frame=1)
                result.update(kills=37, total=40)
            return retention._reviewed_tail(self.folder, result, report,
                                            dict(frames=len(chunks), bytes=self.movie.stat().st_size))
        self.assertTrue(check([0,1,1,1]))
        self.assertFalse(check([0,1,0,1]))
        self.assertFalse(check([1,1,1,1]))
        self.assertFalse(check([0,1,1,1], True))
        snapshots = self.folder / "snapshots.jsonl"
        self.assertFalse(check([0,1,1,1,1], wide=True))
        save(snapshots, dict(t=0, raw="击杀=37/40 生命=7 费用=99"))
        self.assertTrue(check([0,1,1,1,1], wide=True))
        self.assertFalse(check([0,1,0,1,1], wide=True))
        self.assertFalse(check([0,1,1,1,1], True, wide=True))
        save(snapshots, dict(t=1, raw="击杀=37/40 生命=7 费用=99"))
        self.assertFalse(check([0,1,1,1,1], wide=True))
        page.unlink()
        self.assertFalse(check([0,1,1,1]))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.sessions, self.packet = base / "sessions", base / "handoffs" / "this"
        self.folder = f = self.sessions / "20260101-170010/pilot/battles/20260101-171717_关卡"
        self.evidence, self.plan = base / "confirmed.json", base / "plans" / "verified.json"
        for p in (self.packet, self.plan.parent, f / "frames"):
            p.mkdir(parents=True)
        self.ready = (self.sessions, self.evidence, self.packet.parent, self.plan.parent)
        self.movie, self.index = f / "battle.mjpeg", f / "battle.index.jsonl"
        self.frame = f / "frames/0001_171717.000_deploy_key.jpg"
        self.preview = self.packet / "preview-4.jpg"
        self.receipt = self.packet / "video-cleaned.json"
        self.movie.write_bytes(b"\xff\xd8data\xff\xd9" * 2)
        self.index.write_text("[1,0,8]\n[2,8,8]\n", encoding="utf-8")
        save(f / "battle.video.json", dict(format="mjpeg", frames=2, bytes=16, error="", source="MuMu", manual=True))
        save(f / "meta.json", dict(args=dict(cmd="record", out=str(f.parent))))
        save(f / "frames.jsonl", dict(n=1, file="frames/" + self.frame.name))
        for p in (self.preview, self.frame, f / "summary.txt", f / "snapshots.jsonl"):
            p.write_bytes(b"{}\n")
        (f / "touches.jsonl").write_text("".join(
            json.dumps(dict(t0=i, t1=i+0.2, x0=3, x1=5, y0=1, y1=4), separators=(",", ":")) + "\n"
            for i in range(1, 9)), encoding="utf-8")
        self.result = dict(outcome="win", win_confirmed="result_page", leaks=0, kills=16,
                           total=16, life_start=7, life_end=7)
        info = dict(variant="normal", stage_id="ro6", floor=2)
        save(f / "plan.json", dict(info, stage_name="关卡", result=self.result,
                                   touches=dict(source="touches.jsonl", gestures=8),
                                   recording=dict(rec_dirs=[f.as_posix()])))
        info.update(stage="关卡", box_layout="empty")
        user = dict(by="user", leaks=0, quote="测试用手打无漏确认")
        save(self.packet / "handoff.json", dict(info, **user, recording=str(f)))
        save(self.evidence, dict(entries=[dict(user, recording=f.name, uc=self.plan.name)]))
        actions = [dict(type=t, operator="召唤" if t == "summon" else "机械师", n=i, gestures=[i+2], frames=[0,1],
                        tile=[2, 1] if t == "summon" else [2, 3], direction="left", trigger={"time": i})
                   for i, t in enumerate(("deploy", "summon", "skill", "stop_skill", "retreat"), 1)]
        actions[1]["owner"] = "机械师"
        saved = dict(info, result_outcome="win", steps=actions, skills={"机械师": 2}, elite={"机械师": 2})
        saved.update(preparation=dict(gestures=[1], frames=[0]), speed_change=dict(gestures=[2], frames=[0]),
                     ui_actions=[dict(gestures=[8], frames=[1], reason="点击空地取消选择")])
        save(self.plan, saved)
        self.report = dict(info, recording=f.name, recognized=True, unresolved=[], frames=2, gestures=8,
                           required=saved["skills"], elite=saved["elite"], steps=5, skills=2, deploys=2,
                           retreats=1, skill_stops=1, summons=1, skill_activations=1, summon_owner={"召唤": "机械师"})
        self.recognition = self.packet / "recognition.json"
        save(self.recognition, self.report)

    def sweep(self):
        return list(retention.release_ready(*self.ready))

    def test_timed_duel_is_not_an_ordinary_missing_kill_count(self):
        result = dict(life_start=5, life_end=5, kills=None, total=None)
        proof = dict(kills=None, opponents=1, perfect=True, life_delta=0, before="map",
                     after="loot", settlement="result", life_plus_shield=[5,5], opponent_exit_frames=[65,66])
        report = dict(stage="搏杀", stage_id="ro6_duel_1", variant="duel", replay_status="learning_only",
                      frames=73, verification=proof, authorization="standing", verified_by="agent")
        self.assertTrue(retention._duel_result(report, result))
        for bad in (dict(stage_id="ro6"), dict(variant="normal"), dict(frames=66),
                    dict(verification=dict(proof, perfect=False)), dict(verification=dict(proof, life_delta=-1)),
                    dict(verification=dict(proof, opponent_exit_frames=[]))):
            self.assertFalse(retention._duel_result({**report, **bad}, result))
        pair = dict(report, stage="共斗", stage_id="ro6_duel_2", required={"甲":3, "乙":2},
                    preparation=dict(gestures=[1,2,3,4,5], operators=["甲","乙"]),
                    verification=dict(proof, opponents=2, opponent_exit_windows=[[45,47],[52,54]],
                                      opponent_exit_frames=[45,47,52,54]))
        self.assertTrue(retention._duel_result(pair, result))
        for bad in (dict(preparation=None), dict(stage_id="ro6_duel_1"), dict(required={"甲":3}),
                    dict(verification=proof), dict(verification=dict(pair["verification"], opponents=1)),
                    dict(verification=dict(pair["verification"], opponent_exit_windows=[[45,47]]))):
            self.assertFalse(retention._duel_result({**pair, **bad}, result))

    def test_standing_permission_needs_same_battle_evidence(self):
        handoff = self.packet / "handoff.json"
        proof = dict(recording=self.folder.name, manual=True, handover="manual", kills="16/16",
                     life_plus_shield=[7, 7], settlement="result.txt", result="成功通过")
        auth = dict(authorization="standing", by="user", verified_by="agent", quote="长期授权", verification=proof)
        save(handoff, {**retention._json(handoff), **auth})
        save(self.recognition, dict(self.report, **auth))
        self.assertFalse(self.sweep())
        row = dict(auth, recording=self.folder.name, leaks=0, uc=self.plan.name)
        save(self.evidence, dict(entries=[row]))
        flagged = dict(self.result, leaks_note="出现×-1掉血标记")
        self.assertIsNotNone(retention.leak_reason(self.folder, flagged, self.evidence))
        for bad in (dict(manual=False), dict(recording="other"), dict(kills="15/16"),
                    dict(life_plus_shield=[8,7]), dict(settlement="")):
            self.assertFalse(retention._same_authorization(
                dict(row, verification={**proof, **bad}), dict(auth, recording=self.folder.name,
                verification={**proof, **bad}), self.result))
        self.assertTrue(self.sweep())

    def test_tree_worker_after_retreating_wisadel_shadow(self):
        f = self.folder
        stage = dict(stage="送别仪式", stage_id="ro6_n_5_4", floor=5, variant="normal")
        save(f / "plan.json", dict(retention._json(f / "plan.json"), stage_name=stage["stage"],
                                    stage_id=stage["stage_id"], floor=5))
        save(self.packet / "handoff.json", dict(retention._json(self.packet / "handoff.json"), **stage))
        saved = retention._json(self.plan)
        saved.update(stage, replay_status="learning_only", skills={"维什戴尔": 3}, elite={"维什戴尔": 2})
        saved.pop("ui_actions")
        saved["steps"] = [
            dict(n=1, type="deploy", operator="维什戴尔", tile=[4,4], gestures=[3,4], frames=[0,1],
                 trigger={"kills": 0}, direction="right"),
            dict(n=2, type="retreat", operator="魂灵之影", owner="维什戴尔", tile=[3,5],
                 gestures=[5,6], frames=[0,1], trigger={"kills": 6}, origin="automatic_summon"),
            dict(n=3, type="stage_device", operator="罗德岛临时雇员", tile=[3,5], gestures=[7,8],
                 frames=[0,1], direction="up", min_dp=5, charges_before=1, charges_after=0,
                 target_tile=[4,5], trigger={"kills": 6})]
        saved["observed_events"] = [dict(kind="automatic_summon", operator="魂灵之影",
                                         owner="维什戴尔", tile=[3,5], frames=[0])]
        self.report.update(stage, required=saved["skills"], elite=saved["elite"], steps=3, skills=0,
                           summons=0, stage_devices=1, skill_stops=0, skill_activations=0,
                           summon_owner={"魂灵之影":"维什戴尔"})
        save(self.recognition, self.report)
        for index, key, bad in [(1,"owner","别人"), (1,"tile",[3,4]), (2,"direction","left"),
                                (2,"charges_after",1), (2,"target_tile",[4,6]), (2,"operator","其他")]:
            broken = json.loads(json.dumps(saved))
            broken["steps"][index][key] = bad
            save(self.plan, broken)
            self.assertEqual(self.sweep(), [])
        save(self.plan, dict(saved, observed_events=[]))
        self.assertEqual(self.sweep(), [])
        save(self.plan, saved)
        self.assertEqual(len(self.sweep()), 1)

    def test_two_shadows_need_distinct_tiles_and_independent_evidence(self):
        saved = retention._json(self.plan)
        saved.pop("ui_actions")
        saved.update(replay_status="learning_only", skills={"维什戴尔": 3}, elite={"维什戴尔": 2})
        saved["steps"] = [dict(n=1, type="deploy", operator="维什戴尔", tile=[4,6],
                               gestures=[3,4], frames=[0,1], trigger={"kills": 2}, direction="down")]
        events = saved["observed_events"] = []
        for n, row in [(2,3), (3,2)]:
            unit = dict(operator="魂灵之影", owner="维什戴尔", tile=[row,6])
            events.append(dict(unit, kind="automatic_summon", frames=[0]))
            saved["steps"].append(dict(unit, n=n, type="retreat", origin="automatic_summon",
                                       gestures=[2*n+1,2*n+2], frames=[0,1], trigger={"kills": n*4}))
        self.report.update(required=saved["skills"], elite=saved["elite"], steps=3, skills=0,
                           deploys=1, summons=0, retreats=2, skill_stops=0, skill_activations=0,
                           summon_owner={"魂灵之影":"维什戴尔"})
        save(self.recognition, self.report)
        for bad in (dict(saved, observed_events=events[:1]), dict(saved, observed_events=events[1:]),
                    dict(saved, observed_events=[events[0],dict(events[1],frames=[1])]),
                    dict(saved, replay_status="approved")):
            save(self.plan, bad)
            self.assertEqual(self.sweep(), [])
        for change in (dict(tile=[3,6]), dict(origin=None), dict(owner="卡达")):
            save(self.plan, dict(saved, steps=saved["steps"][:2]+[dict(saved["steps"][2],**change)]))
            self.assertEqual(self.sweep(), [])
        self.assertTrue(self.movie.exists())
        save(self.plan, saved)
        self.assertEqual(len(self.sweep()), 1)

    def test_emergency_barriers_require_both_charges_and_separate_frames(self):
        saved = dict(stage="焦土之家", stage_id="ro6_e_3_5", variant="emergency", floor=3,
                     replay_status="learning_only")
        obstacles = [dict(n=i, type="stage_device", operator="障碍物", tile=pos, direction="none",
                          placement="single_drag", charges_before=6-i, charges_after=5-i,
                          min_dp=5, trigger={"kills": 0}, gestures=[i], frames=[i*3,i*3+1])
                     for i, pos in enumerate(([5,6], [3,4]), 1)]
        def valid(items, **changes):
            return (all(retention._action_complete(d, i) for i, d in enumerate(items, 1))
                    and retention._devices_verified(dict(saved, **changes), items, dict(stage_devices=len(items))))
        self.assertTrue(valid(obstacles))
        self.assertFalse(valid(obstacles[:1]))
        self.assertFalse(valid(obstacles, variant="normal"))
        self.assertFalse(valid(obstacles, replay_status="approved"))
        for change in [dict(charges_before=5), dict(frames=[4,5]), dict(tile=[5,6]), dict(min_dp=0)]:
            self.assertFalse(valid([obstacles[0], dict(obstacles[1], **change)]))

    def test_repeated_shadow_removal_requires_a_new_spawn_after_first_retreat(self):
        saved = retention._json(self.plan)
        saved.pop("ui_actions")
        saved.update(replay_status="learning_only", skills={"维什戴尔": 3}, elite={"维什戴尔": 2})
        who = dict(operator="魂灵之影", owner="维什戴尔", tile=[4,6])
        shadow = dict(who, type="retreat", origin="automatic_summon", trigger={"kills": 2})
        saved["steps"] = [
            dict(n=1, type="deploy", operator="维什戴尔", tile=[3,6], direction="left",
                 gestures=[3], frames=[0], trigger={"kills": 0}),
            dict(shadow, n=2, gestures=[4,5], frames=[1,2]),
            dict(n=3, type="skill", operator="维什戴尔", tile=[3,6], gestures=[6],
                 frames=[3,4], trigger={"kills": 2}),
            dict(shadow, n=4, gestures=[7,8], frames=[5,6])]
        first = dict(who, kind="automatic_summon", frames=[1])
        report = dict(self.report, required=saved["skills"], elite=saved["elite"], steps=4, skills=1,
                      frames=7, deploys=1, summons=0, retreats=2, skill_stops=0, skill_activations=1,
                      summon_owner={"魂灵之影":"维什戴尔"})
        def valid(*events):
            save(self.plan, dict(saved, observed_events=list(events)))
            return retention._recognized(self.folder, retention._json(self.folder / "plan.json"), report,
                                          dict(retention._json(self.folder / "battle.video.json"), frames=7),
                                          self.evidence, self.plan.parent)
        second = dict(first, frames=[4])
        self.assertTrue(valid(first, second))
        self.assertFalse(valid(first))
        self.assertFalse(valid(second))
        self.assertFalse(valid(first, dict(second, frames=[2])))
        self.assertFalse(valid(first, dict(second, tile=[3,5])))

    def test_deletes_only_generated_media_once(self):
        keep = [self.frame.with_name("0002_171717.000_start.jpg"), self.packet / "notes.jpg"]
        for path in keep:
            path.write_bytes(b"user")
        self.assertEqual(len(self.sweep()), 1)
        for path in self.movie, self.index, self.frame, self.preview:
            self.assertFalse(path.exists())
        for path in [*keep, self.plan, self.evidence, self.recognition, self.folder / "plan.json"]:
            self.assertTrue(path.exists())
        self.assertEqual(retention._json(self.receipt)["phase"], "deleted")
        self.assertEqual(self.sweep(), [])

    def test_facing_copy_only_in_this_recording(self):
        name = "关卡_3_6_171717.jpg"
        copy = self.folder / "facing_ask" / name
        copy.parent.mkdir()
        external = self.folder.parent / name
        unrelated = copy.with_name("关卡_3_6_171718.jpg")
        for path in (copy, external, unrelated):
            path.write_bytes(b"image")
        plan = self.folder / "plan.json"
        save(plan, dict(retention._json(plan), actions=[
            dict(facing_ask_copy="old_pending/facing_ask/" + name, facing_ask=str(external))]))
        self.assertEqual(len(self.sweep()), 1)
        self.assertFalse(copy.exists())
        self.assertTrue(external.exists() and unrelated.exists())
        self.assertEqual(retention._json(self.receipt)["facing_copies"], 1)

    def test_holds_unresolved_wrong_stage_or_partial_actions(self):
        for change in (dict(unresolved=["技能"]), dict(recognized=False), dict(skills=1), dict(skill_stops=0),
                       dict(deploys=1), dict(summons=0), dict(summon_owner={}), dict(steps=2), dict(frames=1),
                       dict(retreats=0), dict(gestures=2), dict(floor=1), dict(variant="emergency"), dict(elite={}),
                       dict(recording="another"), dict(box_layout="other"), dict(user_confirmed="other.json")):
            with self.subTest(**change):
                save(self.recognition, dict(self.report, **change))
                self.assertEqual(self.sweep(), [])
                self.assertTrue(self.movie.exists())
        self.assertFalse(self.receipt.exists())

    def test_battle_must_have_confirmed_evidence_and_a_saved_plan(self):
        saved = self.plan.read_bytes()
        self.plan.unlink()
        self.assertEqual(self.sweep(), [])
        self.plan.write_bytes(saved)
        self.evidence.unlink()
        self.assertEqual(self.sweep(), [])
        self.assertTrue(self.movie.exists())

    def test_equal_counts_cannot_mask_missing_action_details(self):
        for field, value in (("tile", None), ("direction", "?"), ("trigger", {}), ("operator", "未识别"),
                             ("trigger", {"time": -1}), ("tile", [2, -1])):
            with self.subTest(field=field):
                original = self.plan.read_bytes()
                saved = retention._json(self.plan)
                saved["steps"][0][field] = value
                save(self.plan, saved)
                self.assertEqual(self.sweep(), [])
                self.assertTrue(self.movie.exists())
                self.plan.write_bytes(original)

    def test_every_touch_needs_a_unique_explanation_and_real_frame(self):
        original = self.plan.read_bytes()
        for field, value in (("gestures", [4]), ("gestures", []), ("gestures", [3, 3]),
                             ("gestures", [9]), ("frames", []), ("frames", [-1]), ("frames", [2])):
            with self.subTest(field=field, value=value):
                saved = json.loads(original)
                saved["steps"][0][field] = value
                save(self.plan, saved)
                self.assertEqual(self.sweep(), [])
        for key in ("preparation", "speed_change", "ui_actions"):
            saved = json.loads(original)
            del saved[key]
            save(self.plan, saved)
            self.assertEqual(self.sweep(), [])
        saved = json.loads(original)
        saved["ui_actions"][0]["reason"] = ""
        save(self.plan, saved)
        self.assertEqual(self.sweep(), [])
        self.assertTrue(self.movie.exists())
        self.plan.write_bytes(original)
        self.assertEqual(len(self.sweep()), 1)

    def test_holds_partial_gestures_even_when_the_line_count_matches(self):
        path = self.folder / "touches.jsonl"
        original = path.read_bytes()
        for raw in (b'{"t0":3,', b'{}', original.replace(b'"t0":1', b'"t0":3')):
            path.write_bytes(raw)
            self.assertEqual(self.sweep(), [])
            self.assertTrue(self.movie.exists())
        path.write_bytes(original)
        plan = retention._json(self.folder / "plan.json")
        plan["touches"]["gestures"] = 2
        save(self.folder / "plan.json", plan)
        self.assertEqual(self.sweep(), [])
        self.assertTrue(self.movie.exists())

    def test_matching_unknown_skill_or_elite_does_not_count_as_identification(self):
        original = self.plan.read_bytes()
        for field, key, value in (("required", "skills", None), ("elite", "elite", "?"),
                                  ("required", "skills", 4), ("elite", "elite", False)):
            saved = json.loads(original)
            saved[key]["机械师"] = value
            save(self.plan, saved)
            save(self.recognition, dict(self.report, **{field: saved[key]}))
            self.assertEqual(self.sweep(), [])
            self.assertTrue(self.movie.exists())

    def test_unrelated_recording_directory_does_not_match(self):
        plan = retention._json(self.folder / "plan.json")
        plan["recording"]["rec_dirs"] = ["unrelated"]
        save(self.folder / "plan.json", plan)
        self.assertEqual(self.sweep(), [])
        self.assertTrue(self.movie.exists())

    def test_rejects_incomplete_stream_or_unsafe_manifest(self):
        self.index.write_text("[1,0,8]\n", encoding="utf-8")
        self.assertEqual(self.sweep(), [])
        self.index.write_text("[1,0,8]\n[2,8,8]\n", encoding="utf-8")
        save(self.folder / "frames.jsonl", dict(n=1, file="../one.jpg"))
        self.assertEqual(self.sweep(), [])
        self.assertTrue(self.movie.exists())

    def test_retry_after_locked_index(self):
        original = Path.unlink
        def locked(p, *args, **kwargs):
            if p == self.index:
                raise PermissionError("locked")
            return original(p, *args, **kwargs)
        with patch.object(Path, "unlink", locked):
            self.assertIn("重试", self.sweep()[0])
        self.assertEqual(retention._json(self.receipt)["phase"], "verified")
        self.assertFalse(self.movie.exists())
        self.assertTrue(self.index.exists())
        self.assertEqual(len(self.sweep()), 1)
        self.assertEqual(retention._json(self.receipt)["phase"], "deleted")
        self.assertFalse(self.index.exists())

    def test_leak_discard_cannot_delete_shared_recorder_log(self):
        self.evidence.unlink()
        save(self.folder / "plan.json", dict(result=dict(self.result, leaks=1, life_end=6)))
        one = self.folder.parent / "03_关卡_recorder.txt"
        two = one.with_name("04_关卡_recorder.txt")
        line = f"recording to {self.folder}  (Ctrl+C to stop)\n"
        one.write_text(line, encoding="utf-8")
        two.write_text(line * 2, encoding="utf-8")
        self.assertIn("漏怪", retention.discard_completed(self.folder, self.sessions, self.evidence))
        self.assertFalse(self.folder.exists())
        self.assertFalse(one.exists())
        self.assertTrue(two.exists())

    def test_automatic_camera_data_outside_sessions_must_survive(self):
        self.assertIsNone(retention.release_video(self.folder, self.sessions.parent, *self.ready[1:]))
        self.assertTrue(self.movie.exists())

    def test_formation_is_separate_from_battle_and_only_exact_copy_is_released(self):
        photos = self.sessions.parent / "shots"
        photos.mkdir()
        photo = photos / "130212_009.jpg"
        self.movie.unlink()
        self.index.unlink()
        with patch.dict(os.environ, ARKFAST_HOME=str(self.sessions.parent)):
            video = BattleVideo(self.folder)
        photo.write_bytes(b"\xff\xd8old\xff\xd9")
        video.remember_formation(photo, .1)
        photo.write_bytes(b"\xff\xd8final\xff\xd9")
        video.remember_formation(photo, .4)
        photo.write_bytes(b"\xff\xd8data\xff\xd9")
        video.add(photo, 1)
        video.add(photo, 2)
        info = video.close()
        self.assertEqual(info["formation"]["t"], .4)
        self.assertEqual((info["frames"], info["bytes"]), (2, 16))
        save(self.folder / "battle.video.json", info)
        squad = self.folder / "opening-formation.jpg"
        self.assertEqual(squad.read_bytes(), b"\xff\xd8final\xff\xd9")
        squad.write_bytes(b"\xff\xd8other\xff\xd9")
        self.assertFalse(self.sweep())
        self.assertTrue(self.movie.exists())
        squad.write_bytes(b"\xff\xd8final\xff\xd9")
        self.assertTrue(self.sweep())
        self.assertFalse(squad.exists())
        self.assertTrue(photo.exists())

    def test_only_own_duplicate_camera_files_are_released_after_video_is_closed(self):
        photos = self.sessions.parent / "shots"
        target = self.sessions.parent / "test_capture"
        target.mkdir()
        photos.mkdir()
        with patch.dict(os.environ, ARKFAST_HOME=str(self.sessions.parent)):
            video = BattleVideo(target, release_copies=True)
        data = b"\xff\xd8abcd\xff\xd9"
        paths = [photos / name for name in ("173200_123.jpg", "173200_234.jpg", "my.jpg",
                                             "173200_345.jpg", "173200_456.jpg")]
        for p in paths:
            p.write_bytes(data)
        for p in paths[:3]:
            video.add(p, p.stat().st_mtime)
        video.add(paths[3], paths[3].stat().st_mtime - 100)
        # A different frame can reuse the name on another day.
        stamp = paths[1].stat().st_mtime_ns
        paths[1].write_bytes(b"\xff\xd8efgh\xff\xd9")
        os.utime(paths[1], ns=(stamp, stamp))
        self.assertTrue(paths[0].exists())
        self.assertEqual(video.close()["frames"], 4)
        self.assertTrue(all(p.exists() for p in paths[1:]))
        self.assertFalse(paths[0].exists())
        self.assertEqual((target / "battle.mjpeg").read_bytes(), data * 4)

    def test_loss_card_requires_centered_title_and_forest_hint(self):
        folder = Path(__file__).resolve().parents[1] / "blackflow/battlerec"
        with patch.object(sys, "path", [str(folder), *sys.path]):
            from blackflow.battlerec.snapshot import from_see
        raw = "# scene=unknown texts=2\n信息丢夫?@641,383\n黑流树海中的道路危机四伏，适时消耗希望@610,477"
        self.assertEqual(from_see(raw, 1)["scene"], "battle_failed")
        for changed in (raw.replace("信息丢夫?", "作战结算"), raw.replace("641,383","31,383"),
                        raw.replace("危机四伏",""), raw.replace("scene=unknown","scene=in_battle")):
            self.assertNotEqual(from_see(changed, 1)["scene"], "battle_failed")

    def test_still_frames_use_wall_time_and_preserve_every_change(self):
        root = self.sessions.parent
        photos = root / "shots"
        photos.mkdir()
        with patch.dict(os.environ, ARKFAST_HOME=str(root)):
            video = BattleVideo(root, release_copies=True, still_interval=3, limit=32)
        a, b = b"\xff\xd8abcd\xff\xd9", b"\xff\xd8abce\xff\xd9"
        start = time.time()
        for n, (second, data) in enumerate([(0,a),(.1,a),(2.9,a),(3,a),(3.1,b),(3.2,a),(3.3,a)]):
            path = photos / f"120000_{n:03d}.jpg"
            path.write_bytes(data)
            os.utime(path,(start+second,start+second))
            video.add(path, start+second)
        info = video.close()
        self.assertEqual((info["frames"],info["error"]), (4,""))
        self.assertTrue(retention._complete_video(root, info))
        self.assertEqual((root / "battle.mjpeg").read_bytes(), a+a+b+a)
        self.assertEqual(list(photos.iterdir()), [])

    def test_incomplete_capture_keeps_its_source_copy(self):
        photos = self.sessions.parent / "shots"
        photos.mkdir()
        p = photos / "173200_123.jpg"
        p.write_bytes(b"\xff\xd8abcd\xff\xd9")
        with patch.dict(os.environ, ARKFAST_HOME=str(self.sessions.parent)):
            video = BattleVideo(self.sessions.parent, release_copies=True)
        video.add(p, p.stat().st_mtime)
        video.error = "中途停止"
        video.close()
        self.assertTrue(p.exists())
