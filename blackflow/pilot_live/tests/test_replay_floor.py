"""Offline tests of first-floor replay permissions and manual battle hand-offs."""
from dataclasses import replace
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bfpilot import autoreplay, battleflow, engine, types as T
from guide import session_state


class ManualBattleWait(unittest.TestCase):
    def setUp(self):
        marker = patch.dict(os.environ, RHODES_LLM_MODE="agent", RHODES_LLM_STOP="mock-stop",
                            CODEX_THREAD_ID="offline-host")
        marker.start()
        self.addCleanup(marker.stop)
        state = T.RunState(floor=2, run_id="offline-run")
        state.flags[session_state.KEY] = session_state.create(state.run_id, "agent")
        self.formation = T.Page(T.PageKind.FORMATION, payload=T.FormationPage())
        self.env = engine.Env(client=Mock(), state=state, config=T.PilotConfig(), mode="live",
                              save=False, last_page=self.formation)
        self.settings = battleflow.BattleSettings(mode="user", manual_battles_only=True, recorder=False)

    def drive(self, *pages, **kwargs):
        # Each simulated poll advances by more than the former one-hour deadline.
        now = 0
        def sleep(_):
            nonlocal now
            now += 3601

        reads = [(None, p) if isinstance(p, T.Page) else p for p in pages]
        with patch.object(engine, "observe_and_classify", side_effect=reads) as observed, \
                patch.object(engine, "step", side_effect=[T.StepOutcome(1, "handover"),
                                                         T.StepOutcome(2, "done")]) as step, \
                patch.object(battleflow, "_save"):
            try:
                return battleflow.drive(self.env, settings=self.settings, clock=lambda: now,
                                        sleep=sleep, **kwargs)
            finally:
                self.assertEqual(observed.call_count, len(pages))
                self.assertEqual(step.call_count, 1 + int(bool(self.env.state.counters.get("battles_waited"))))
                self.assertFalse(self.env.client.mock_calls, "waiting must never send game input")

    def test_local_continuous_desktop_recorder_follows_pause_aware_agent(self):
        from pathlib import Path
        s = self.env.state.flags[session_state.KEY]
        s["host"] = None
        self.env.client.continuous_recording = True
        settings = replace(self.settings, recorder=True,
                           recorder_dir=str(Path(__file__).resolve().parents[2]/"battlerec"))
        self.assertTrue(battleflow._wait_for_player_until_end(self.env,settings))
        cmd = battleflow.recorder_command(replace(settings,timeout_s=None),"搏杀","tmp",mode="live")
        self.assertIsNone(battleflow.check_recorder_argv(cmd,mode="live"))
        for flag in ("--max-wait","--max-minutes"):
            self.assertEqual(cmd[cmd.index(flag)+1],"0")
        self.env.client.check = None
        self.assertFalse(battleflow._wait_for_player_until_end(self.env,settings))
        self.env.client.check = Mock()
        s["host"] = "different"
        self.assertFalse(battleflow._wait_for_player_until_end(self.env,settings))

    def test_agent_waits_past_deadline_and_resumes_after_result(self):
        result = T.Page(T.PageKind.TRIVIAL, payload=T.TrivialPage(T.TrivialKind.BATTLE_RESULT))
        out = self.drive(self.formation, T.Page(T.PageKind.BATTLE), T.Page(T.PageKind.BATTLE, scene="battle_menu"),
                         T.Page(T.PageKind.UNKNOWN), result, until="run-end")
        self.assertEqual(out.kind, "done")
        self.assertEqual(self.env.state.counters["battles_waited"], 1)
        self.assertEqual(self.settings.timeout_s, 3600)

    def test_pause_and_manual_exit_still_interrupt(self):
        with self.assertRaises(KeyboardInterrupt):
            self.drive(self.formation, KeyboardInterrupt())
        out = self.drive(T.Page(T.PageKind.MAP), T.Page(T.PageKind.MAP))
        self.assertEqual(out.kind, "stop")
        self.assertIn("离开了编队", out.message)

    def test_other_modes_keep_timeout(self):
        for opts in ({"until": "battle"}, {"forever": True}):
            with self.subTest(opts=opts):
                self.assertIn("3600", self.drive(self.formation, **opts).message)
        for marker in ({"RHODES_LLM_MODE": "rules"}, {"CODEX_THREAD_ID": "other"}, {"RHODES_LLM_STOP": ""}):
            with self.subTest(marker=marker), patch.dict(os.environ, **marker):
                self.assertIn("3600", self.drive(self.formation).message)
        for opts in ({"recorder": True}, {"manual_battles_only": False}, {"mode": "fighter"}, {"timeout_s": 30}):
            with self.subTest(opts=opts):
                self.assertFalse(battleflow._wait_for_player_until_end(self.env, replace(self.settings, **opts)))


class ReplayFloor(unittest.TestCase):
    def test_mechanic_e2_only_new_empty_normal_forgotten_time(self):
        ar = autoreplay
        st = T.RunState(floor=1, life=4, squad=[T.OperatorEntry(n, promoted=n != "褐果")
                                               for n in ("机械师", "卡达", "褐果")])
        st.flags.update(battle_stage="遗忘时间", battle_stage_floor=1, battle_emergency=False,
                        battle_kind_text="作战")
        page = T.Page(T.PageKind.FORMATION, payload=T.FormationPage(
            members=[T.Member(m.name, level=80 if m.name=="机械师" else 60) for m in st.squad],
            start_xy=(1082, 667)))
        env = SimpleNamespace(state=st, pd=engine.load_pd(), last_page=page, client=Mock())
        bc = battleflow.battle_context(st, page)
        self.assertTrue(ar.enabled(env)[0])
        opts, why = ar.opening_candidates(env, page, bc, "normal")
        self.assertEqual([e["plan_file"] for e in opts], [ar.YIWANG_E2_PLAN], why)
        rp, why = ar.match(env.pd, page, bc, "normal", features=frozenset(), candidates=opts)
        self.assertIsNotNone(rp, why)
        self.assertEqual(set(rp.required), {"机械师", "卡达", "褐果"})
        self.assertEqual(rp.plan["user_confirmed"]["skills"], {"机械师":2,"卡达":2,"褐果":1})
        self.assertEqual([(s.card, s.tile, s.direction, s.min_dp) for s in rp.steps if s.kind=="deploy"], [
            ("机械师",(5,1),"右",25), ("结构性原理",(2,7),"上",8),
            ("卡达",(4,2),"右",21), ("褐果",(3,2),"上",15)])
        self.assertEqual([s.operator for s in rp.steps if s.kind=="skill"], ["机械师"])
        for layout in ([ar.YIWANG_SLOTS[0]], [ar.YIWANG_SLOTS[1]], ar.YIWANG_SLOTS, ["刺箱子"], ["未知"]):
            self.assertIsNone(ar.match(env.pd, page, bc, "normal", features=frozenset(layout), candidates=opts)[0])
        page.payload.members.pop()
        self.assertTrue(ar.enabled(env)[0])  # recruited, not yet in the formation
        for i in range(3):
            op = st.squad.pop(i)
            self.assertIsNone(ar.personal_playbook(env, page))
            st.squad.insert(i, op)
        for promoted in (False, None):
            st.squad[1].promoted = promoted
            self.assertFalse(ar.enabled(env)[0])
        st.squad[1].promoted = True
        st.floor = 2
        self.assertFalse(ar.enabled(env)[0])
        st.floor = 1
        st.flags.update(battle_emergency=True, battle_kind_text="紧急作战")
        self.assertFalse(ar.enabled(env)[0])
        self.assertFalse(env.client.mock_calls)

    def test_promoted_mechanic_hands_off_before_selection_or_taps(self):
        stage = "灌水贤者"
        st = T.RunState(floor=1, life=4, squad=[T.OperatorEntry("机械师", promoted=True, level=80)])
        st.flags.update(battle_stage=stage, battle_stage_floor=1, battle_emergency=False,
                        battle_kind_text="作战")
        page = T.Page(T.PageKind.FORMATION, payload=T.FormationPage())
        env = SimpleNamespace(state=st, pd=engine.load_pd(), mode="live", client=Mock(), last_page=page)
        settings = battleflow.BattleSettings(manual_battles_only=True, angelina_f1_auto=True)
        with patch.object(autoreplay, "_emit"), patch.object(autoreplay, "personal_playbook") as plans:
            for member, cards in [
                (T.OperatorEntry("机械师", promoted=True, level=80), []),
                (T.OperatorEntry("机械师", promoted=None, level=90), []),
                (T.OperatorEntry("机械师", promoted=False), [T.Member("机械师", level=90)]),
            ]:
                st.squad = [member]
                page.payload.members = cards
                out = SimpleNamespace(message="")
                self.assertFalse(autoreplay.enabled(env)[0])
                self.assertIsNone(autoreplay.maybe_replay(env, out, settings))
                self.assertIn("机械师已精二", out.message)
            plans.assert_not_called()
            self.assertFalse(env.client.mock_calls)
        page.payload.members = [T.Member("机械师", level=80)]
        st.squad = [T.OperatorEntry("机械师", promoted=False, level=80), T.OperatorEntry("卡达", promoted=True)]
        self.assertTrue(autoreplay.enabled(env)[0])

    def test_first_floor_requires_all_box_checks_before_start(self):
        from bfpilot import policy_common
        pd = policy_common.PolicyData()
        for stage in ("遗忘时间", "灌水贤者", "急不可耐", "枝头陷阱", "无主地"):
            checks = autoreplay.stage_feature_checks(pd, stage)
            self.assertTrue(autoreplay.floor_one_probes_ready(stage, checks), stage)
            self.assertFalse(autoreplay.floor_one_probes_ready(stage, []), stage)
        self.assertFalse(autoreplay.floor_one_probes_ready("猎犬病原", []))
        self.assertTrue(autoreplay.floor_one_probes_ready("陌生旅伴", []))

    def test_stranger_event_manual_before_formation_changes(self):
        st = T.RunState(floor=1, life=4, squad=[T.OperatorEntry(n) for n in ("机械师", "卡达", "褐果")])
        st.flags.update(battle_stage="陌生旅伴",battle_stage_floor=1,battle_emergency=False,
                        battle_kind_text="作战",event_battle_commit={"event":"思乡心切","option":"强行驱赶"})
        env = SimpleNamespace(state=st, pd=engine.load_pd(), mode="live", client=Mock(),
                              last_page=T.Page(T.PageKind.FORMATION,payload=T.FormationPage()))
        self.assertTrue(autoreplay.manual_variant(env, "陌生旅伴", "event_battle"))
        self.assertFalse(autoreplay.manual_variant(env, "猎犬病原", "normal"))
        self.assertIsNone(autoreplay.personal_playbook(env,env.last_page))
        out = SimpleNamespace(message="")
        with patch.object(autoreplay,"_emit"), patch.object(autoreplay,"opening_skills") as skills:
            autoreplay.maybe_replay(env,out,battleflow.BattleSettings(manual_battles_only=True,angelina_f1_auto=True))
            self.assertIn("已设为手打",out.message)
            skills.assert_not_called()
        env.client.post_replay.assert_not_called()

    def test_forgotten_time_emergency_is_manual_before_formation_changes(self):
        pd = engine.load_pd()
        state = T.RunState(floor=1, life=4, squad=[T.OperatorEntry(n) for n in ("机械师", "卡达", "褐果")])
        state.flags.update(battle_stage="遗忘时间",battle_stage_floor=1,battle_emergency=True,battle_kind_text="紧急作战")
        env = SimpleNamespace(state=state, pd=pd, mode="live", client=Mock(),
                              last_page=T.Page(T.PageKind.FORMATION, payload=T.FormationPage()))
        out = SimpleNamespace(message="")
        self.assertTrue(autoreplay.manual_variant(env, "遗忘时间", "emergency"))
        self.assertFalse(autoreplay.manual_variant(env, "遗忘时间", "normal"))
        self.assertFalse(autoreplay.manual_variant(env, "急不可耐", "emergency"))
        self.assertIsNone(autoreplay.personal_playbook(env,env.last_page))
        with patch.object(autoreplay,"_emit"), patch.object(autoreplay,"opening_skills") as skills:
            result = autoreplay.maybe_replay(env, out, battleflow.BattleSettings(
                manual_battles_only=True,angelina_f1_auto=True))
            self.assertIsNone(result)
            self.assertIn("已设为手打",out.message)
            skills.assert_not_called()
        env.client.post_replay.assert_not_called()

    def test_first_floor_excludes_recorded_box_even_when_matching(self):
        refs = ["baselines/急不可耐_无箱.jpg.npz", "baselines/急不可耐_箱1-4.jpg.npz"]
        check = dict(approved_layouts=refs)
        self.assertEqual(autoreplay.allowed_layouts(check, 1), refs[:1])
        self.assertEqual(autoreplay.allowed_layouts(check, 2), refs)
        self.assertEqual(autoreplay.allowed_layouts(dict(approved_layouts=refs[1:]), 1), [])

    def test_upper_box_is_specific_to_one_first_floor_play(self):
        from bfpilot import policy_common
        angel, check, norwell, emergency = autoreplay.stage_feature_checks(policy_common.PolicyData(), "急不可耐")
        self.assertEqual(norwell["for_plans"], [autoreplay.JIBU_NORWELL_PLAN])
        self.assertEqual(norwell["approved_layouts"], ["baselines/急不可耐_无箱.jpg.npz"])
        self.assertEqual(emergency["for_plans"], [autoreplay.JIBU_EMERGENCY_PLAN])
        self.assertEqual(emergency["approved_layouts"], angel["approved_layouts"])
        rec = dict(stage="急不可耐", variant="normal", plan="急不可耐_20261204.json")
        upper = ["baselines/急不可耐_箱5-3a.jpg.npz", "baselines/急不可耐_箱5-3b.jpg.npz"]
        for ref in upper:
            self.assertTrue(os.path.isfile(os.path.join(autoreplay.PLANS_DIR, ref)))
        empty = ["baselines/急不可耐_无箱.jpg.npz"]
        self.assertEqual(autoreplay.allowed_layouts(check, 1, receipt=rec), empty + upper)
        self.assertEqual(autoreplay.allowed_layouts(check, 2, receipt=rec), check["approved_layouts"])
        self.assertEqual(autoreplay.allowed_layouts(angel, 1, receipt=rec), empty)
        for change in (dict(stage="遗忘时间"), dict(variant="emergency"), dict(plan="急不可耐.json")):
            self.assertEqual(autoreplay.allowed_layouts(check, 1, receipt=dict(rec, **change)), empty)
        for change in (dict(layout_points=[[510, 169]] * 3), dict(layout_limits=[10, 17, 5])):
            self.assertFalse(autoreplay.floor_one_probes_ready("急不可耐", [dict(check, **change)]))

    def test_norwell_replay_scope_and_clock(self):
        ar = autoreplay
        st = T.RunState(floor=1, squad_name="文明开化分队")
        st.flags.update(battle_stage_floor=1, battle_stage="急不可耐", battle_emergency=False,
                        battle_kind_text="普通作战")
        team = [T.OperatorEntry(name, False, level) for name, level in ar.JIBU_LEVELS.items()]
        members = [T.Member(o.name,False,o.level,(280,200+i*120)) for i,o in enumerate(team)]
        page = T.Page(T.PageKind.FORMATION, payload=T.FormationPage(count=3,cap=7,members=members))
        env = SimpleNamespace(state=st,pd=engine.load_pd(),mode="live",last_page=page)
        st.squad = team
        self.assertEqual(ar.personal_playbook(env,page)["plan_file"], ar.JIBU_NORWELL_PLAN)
        bc = battleflow.battle_context(st,page)
        opts,_ = ar.opening_candidates(env,page,bc,"normal")
        rp,why = ar.match(env.pd,page,bc,"normal",st.squad_name,candidates=opts)
        self.assertTrue(rp,why)
        self.assertEqual(len(rp.steps),8)
        self.assertEqual(ar.plan_commands(rp)[:4],["deployat 0:02.0 机械师 3,4 右",
                         "deployat 0:11.0 结构性原理 4,6 下","waitclock 0:26.0","skill 3,4"])
        for op in team:
            for change in ([],[replace(op,promoted=True)],[replace(op,promoted=None)],
                           [replace(op,level=op.level-1)]):
                st.squad = [o for o in team if o!=op]+change
                self.assertIsNone(ar.personal_playbook(env,page))
        st.squad = team
        st.floor = 2
        self.assertIsNone(ar.personal_playbook(env,page))
        st.floor = 1
        st.flags.update(battle_emergency=True,battle_kind_text="紧急作战")
        self.assertNotEqual((ar.personal_playbook(env,page) or {}).get("plan_file"),ar.JIBU_NORWELL_PLAN)

    def test_norwell_rejects_box_or_uncertain(self):
        ar = autoreplay
        check, = [c for c in ar.stage_feature_checks(engine.load_pd(),"急不可耐")
                  if ar.JIBU_NORWELL_PLAN in c.get("for_plans",[])]
        env = SimpleNamespace(state=T.RunState(floor=1),client=SimpleNamespace(post=Mock(return_value="shot frame.jpg")))
        for row in ([0,0,0],[71,0,0],[0,63,0],[71,63,0],[0,0,8],[0,0],[]):
            rec = dict(stage="急不可耐",variant="normal",plan=ar.JIBU_NORWELL_PLAN)
            with patch("subprocess.run",return_value=SimpleNamespace(stdout=json.dumps([row]))):
                feats,_,unsure = ar.probe_features(env,[check],sleep=lambda _:None,receipt=rec)
                self.assertEqual(rec.get("verified_layout"), "empty" if row==[0,0,0] else None)
                self.assertEqual(bool(feats or unsure),row!=[0,0,0])

    def test_upper_box_needs_one_complete_unambiguous_layout(self):
        from bfpilot import policy_common
        check = autoreplay.stage_feature_checks(policy_common.PolicyData(), "急不可耐")[1]
        env = SimpleNamespace(state=T.RunState(floor=1), client=SimpleNamespace(post=Mock(return_value="shot frame.jpg")))
        empty, upper_a, upper_b = [0, 63.59, 0], [0, 6.80, 0], [0, 8.20, 0]
        for scores, expected in [
            ([empty, upper_a, upper_b], autoreplay.UPPER_BOX_LAYOUT),
            ([empty, upper_b, upper_a], autoreplay.UPPER_BOX_LAYOUT),
            ([[0, 0, 0], empty, empty], "empty"),
            ([[71, 0, 0], [71, 63, 0], [71, 63, 0]], None),  # lower
            ([[71, 63, 0], [71, 0, 0], [71, 0, 0]], None),  # both
            ([empty, [0, 0, 6], [0, 9, 0]], None),  # no single row fits
            ([empty, upper_b, upper_b], None),
            ([[0, 0, 0], upper_a, upper_b], None),
            ([empty, upper_a], None),
            ([empty, [0, 0], upper_b], None),
        ]:
            rec = dict(stage="急不可耐", variant="normal", plan="急不可耐_20261204.json")
            with self.subTest(scores=scores), patch("subprocess.run", return_value=SimpleNamespace(stdout=json.dumps(scores))):
                feats, _, unsure = autoreplay.probe_features(env, [check], sleep=lambda _: None, receipt=rec)
                self.assertFalse(feats)
                self.assertEqual(unsure, [check["name"]] if expected is None else [])
                self.assertEqual(rec.get("verified_layout"), expected)
                self.assertNotIn("empty_layout_verified", rec)

    def test_original_openings_reach_matching_without_sharing_box_permissions(self):
        from bfpilot import policy_common
        pd = policy_common.PolicyData()
        team = ["予愿安洁莉娜", "冬时", "深海色"]
        page = T.Page(T.PageKind.FORMATION, payload=T.FormationPage(
            members=[T.Member(n, level=60, xy=(280,200+120*i)) for i,n in enumerate(team)]))
        st = T.RunState(floor=1, life=4, squad=[T.OperatorEntry(n,source="initial") for n in team])
        env = SimpleNamespace(state=st, pd=pd, last_page=page, mode="offline", client=None)
        settings = battleflow.BattleSettings(manual_battles_only=True, angelina_f1_auto=True)
        for stage in autoreplay.OPENING_RECORDINGS:
            st.flags.update(battle_stage=stage, battle_stage_floor=1, battle_emergency=False,
                            battle_kind_text="作战")
            with self.subTest(stage=stage), patch.object(autoreplay, "_emit"), \
                    patch.object(autoreplay, "enabled", return_value=(False, "offline")) as gate:
                autoreplay.maybe_replay(env, SimpleNamespace(message=""), settings)
                gate.assert_called_once()
        checks = autoreplay.stage_feature_checks(pd, "急不可耐")
        for plan, count in [("急不可耐.json",1), ("急不可耐_20261204.json",2)]:
            layouts = [c["approved_layouts"] for c in checks if plan in c.get("for_plans", [])]
            self.assertEqual(len(layouts),1)
            self.assertEqual(len(layouts[0]),count)
            self.assertIn("无箱",layouts[0][0])

    def attempt(self, floor, enabled, *, desktop=True, matched=True):
        env = SimpleNamespace(state=SimpleNamespace(floor=floor), mode="offline",
                              client=SimpleNamespace(opening_replay_enabled=enabled))
        settings = battleflow.BattleSettings(manual_battles_only=desktop, angelina_f1_auto=enabled,
                                              mode="user", recorder=False)
        out = SimpleNamespace(message="交给玩家")
        success = battleflow.WaitResult("ended") if matched else None
        with patch.object(autoreplay, "confirmed_personal", return_value=True), \
             patch.object(autoreplay, "maybe_replay", return_value=success) as replay, \
             patch.object(battleflow, "skill_check") as skills, \
             patch.object(battleflow, "on_handover", return_value=(None, "")) as handover:
            result = battleflow.through_battle(env, out, settings)
        self.assertIs(env.client.opening_replay_enabled, enabled)
        self.assertEqual(skills.call_count, int(not desktop))
        self.assertEqual(handover.call_count, int(result.kind == "not_waited"))
        return result.kind, replay.call_count

    def test_personal_recording_cannot_bypass_switch_or_floor(self):
        for floor, enabled in [(1, False), (2, True), (2, False), (5, True), (None, True)]:
            with self.subTest(floor=floor, enabled=enabled):
                self.assertEqual(self.attempt(floor, enabled), ("not_waited", 0))

    def test_first_floor_still_requires_a_matching_plan(self):
        self.assertEqual(self.attempt(1, True, matched=False), ("not_waited", 1))
        self.assertEqual(self.attempt(1, True), ("ended", 1))

    def test_non_desktop_replay_policy_is_unchanged(self):
        self.assertEqual(self.attempt(2, False, desktop=False), ("ended", 1))

    def test_normal_guanshui_uses_the_verified_opening_roster_gate(self):
        page = T.Page(T.PageKind.FORMATION, payload=T.FormationPage())
        st = T.RunState(floor=1, squad=[T.OperatorEntry("机械师")])
        st.flags.update(battle_stage="灌水贤者", battle_stage_floor=1,
                        battle_emergency=False, battle_kind_text="作战")
        env = SimpleNamespace(state=st, last_page=page, client=None)
        settings = battleflow.BattleSettings(manual_battles_only=True, angelina_f1_auto=True)
        out = SimpleNamespace(message="")
        with patch.object(autoreplay, "_emit"), patch.object(autoreplay, "Runner") as runner, \
             patch.object(autoreplay, "_verified_plans", return_value={autoreplay.OPENING_RECORDINGS["灌水贤者"]}):
            self.assertIsNone(autoreplay.maybe_replay(env, out, settings))
            self.assertIn("予愿安洁莉娜", out.message)
            st.flags["auto_replay_only_stage"] = "遗忘时间"
            self.assertIsNone(autoreplay.maybe_replay(env, out, settings))
            self.assertIn("范围为遗忘时间", out.message)
            runner.assert_not_called()
