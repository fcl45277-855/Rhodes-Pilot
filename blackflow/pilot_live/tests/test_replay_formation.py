"""bfpilot.replay_formation: put the operators a replayed recording uses onto the formation before the battle.

Offline only: a small stateful fake of the formation / battle-side squad-pick pages that prints ark-format `# info`
lines (the formats of live run 25 / fighter fake_ark), classified by the real parse.classify; taps go through
AR.replay_check exactly like ArkClient.post_replay.  No daemon, no ports, no game."""
import os
import re
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bfpilot import autoreplay as AR  # noqa: E402
from bfpilot import engine as E  # noqa: E402
from bfpilot import parse as PARSE  # noqa: E402
from bfpilot import replay_formation as RF  # noqa: E402
from bfpilot import types as T  # noqa: E402
from bfpilot.types import Observation, PageKind, PilotConfig, RunState, SeeDump  # noqa: E402

START = (1081, 667)
CONFIRM = (1182, 676)
GRID = [(280, 214 + 125 * i) if i < 4 else (680, 149 + 125 * (i - 4)) for i in range(12)]
PICK_GRID = [(650 if i < 4 else 1040, 183 + 138 * (i % 4)) for i in range(8)]     # 2 columns x 4 rows visible


class FakeGame:
    """formation <-> squad-pick.  Squad-pick lists the recruited roster (members selected, not printed: ark has no
    selection read); a card tap toggles selection (adds only below the cap) and shows him on the left; 确认 applies."""

    def __init__(self, roster, formation, cap=7, *, temps=(), list_members=True, page_size=8, **faults):
        self.roster, self.formation, self.cap = list(roster), list(formation), cap
        self.temps = set(temps)
        self.list_members, self.page_size = list_members, page_size
        self.faults = dict(faults)
        self.scene, self.pick = "formation", None
        self.replayed, self.violations, self.sent = [], [], []
        self.port = 0
        self.observes = 0

    # -- pages ---------------------------------------------------------------------------------------------------
    def formation_info(self):
        n = len(self.formation)
        mem = " | ".join(f"{nm}{'(临时)' if nm in self.temps else ''} Lv60@{GRID[i][0]},{GRID[i][1]}"
                         for i, nm in enumerate(self.formation))
        if self.faults.get("drop_card_read"):
            mem = " | ".join(mem.split(" | ")[:-1])
        size = "" if self.faults.get("hide_count") else f"{n}/{self.cap}"
        info = [f"肉鸽编队 {size}: {mem}"]
        if n < self.cap and not self.faults.get("hide_slots"):
            sx, sy = GRID[n]
            info.append(f"开始行动@{START[0]},{START[1]} | 加人: 空位(+)@{sx},{sy} (点哪个都打开选人列表) | "
                        "快捷编队@1003,35 | 点成员卡可换技能/移出")
        else:
            info.append(f"开始行动@{START[0]},{START[1]} | 没有空位(+): 满员或已到编队上限 | 快捷编队@1003,35 | "
                        "点成员卡可换技能/移出")
        return info

    def visible(self):
        names = [n for n in self.roster if self.list_members or n not in self.formation]
        off = self.pick["offset"]
        return names[off:off + self.page_size]

    def pick_info(self):
        names = self.visible()
        self.pick["xy"] = {nm: PICK_GRID[i] for i, nm in enumerate(names)}
        right = " ".join(f"{nm}{'(临时)' if nm in self.temps else ''}@{x},{y}" for nm, (x, y) in self.pick["xy"].items())
        v = self.pick["viewing"]
        head = (f"肉鸽选人/选技能: 查看中={v}" if v else "肉鸽选人: 还没选中干员(点右侧干员卡选中, 可多选)")
        if self.faults.get("pick_variant") == "temp_recruit":
            head = "临时招募页 | " + head
        ok = "" if self.faults.get("hide_confirm") else f"@{CONFIRM[0]},{CONFIRM[1]}"
        return [f"{head} | 右侧干员: {right}",
                "换技能: tap 技能名(选中的会出现蓝框); 第3个技能在下面: swipe 180,600 180,420 后再 see | "
                f"换人/加人: tap 右侧名字 | 完成: tap 确认{ok}"]

    def observe(self):
        self.observes += 1
        if self.scene == "formation":
            see = SeeDump(scene="formation", info=self.formation_info(), raw="# fake")
        elif self.scene == "pick":
            see = SeeDump(scene="rogue_squad_pick", info=self.pick_info(), raw="# fake")
        else:
            see = SeeDump(scene=self.scene, info=["关卡加载中"], raw="# fake")
        return Observation(see=see, source="fixture", t=time.time())

    def classify(self, obs):
        return PARSE.classify(obs.see)

    def run(self, script, timeout=None):                      # engine path: must never be used here
        self.sent.append(script)
        return T.ArkResult(script=script, port=0, text="ok", ok=True)

    # -- input -----------------------------------------------------------------------------------------------------
    def post_replay(self, script, timeout=None):
        AR.replay_check(script)                                # the same transport check as ArkClient.post_replay
        self.replayed.append(script)
        m = re.fullmatch(r"tap (\d+),(\d+)", script.strip())
        if not m:
            self.violations.append(script)
            return "ok"
        xy = (int(m.group(1)), int(m.group(2)))
        if self.scene == "formation":
            return self._tap_formation(xy, script)
        if self.scene == "pick":
            return self._tap_pick(xy, script)
        self.violations.append(script)
        return "ok tap"

    def _open_pick(self, viewing):
        self.scene = "pick"
        self.pick = {"viewing": viewing, "selected": list(self.formation), "offset": 0, "xy": {}}

    def _tap_formation(self, xy, script):
        if xy == START:
            self.violations.append("START " + script)
            self.scene = "battle"
            return "ok tap"
        n = len(self.formation)
        if n < self.cap and xy == GRID[n]:
            if self.faults.get("slot_opens") == "battle":
                self.scene = "battle"
                return "ok tap"
            self._open_pick(None)
            return "ok tap"
        for i, nm in enumerate(self.formation):
            if xy == GRID[i]:
                self._open_pick(nm)
                return "ok tap"
        self.violations.append(script)
        return "ok tap"

    def _tap_pick(self, xy, script):
        if xy == CONFIRM:
            if self.faults.get("confirm_drops"):
                sel = [n for n in self.pick["selected"] if n != self.faults["confirm_drops"]]
            else:
                sel = self.pick["selected"]
            if not self.faults.get("confirm_noop"):
                self.formation = [n for n in self.roster if n in sel][: self.cap]
            self.scene, self.pick = "formation", None
            return "ok tap"
        for nm, p in self.pick["xy"].items():
            if tuple(p) == xy:
                if self.faults.get("taps_ignored"):
                    return "ok tap"
                sel = self.pick["selected"]
                if nm in sel:
                    sel.remove(nm)
                    self.pick["viewing"] = None
                elif len(sel) < self.cap:
                    sel.append(nm)
                    self.pick["viewing"] = nm
                return "ok tap"
        self.violations.append(script)
        return "ok tap"

    def page_next(self, env, page):
        """A 'known page operation' for the tests: show the next part of the list (no tap; the caller's business)."""
        if self.scene != "pick":
            return False
        total = len([n for n in self.roster if self.list_members or n not in self.formation])
        if self.pick["offset"] + self.page_size < total:
            self.pick["offset"] += self.page_size
        return True


def env_for(game):
    return E.Env(client=game, state=RunState(mode="fixture"), config=PilotConfig(), pd=None, kb=None, mode="fixture",
                 classifier=game.classify)


def first_page(env):
    _, page = E.observe_and_classify(env)
    return page


ROSTER = ["维什戴尔", "机械师", "卡达", "褐果", "三角初华", "乌啾", "圣聆初雪", "稀音"]


class Base(unittest.TestCase):
    def go(self, game, required, **kw):
        env = env_for(game)
        page = first_page(env)
        fpage, why = RF.prepare(env, page, required, sleep=lambda s: None, **kw)
        return env, fpage, why

    def taps(self, game):
        return [s for s in game.replayed if s.startswith("tap ")]

    def assertSafe(self, game):
        self.assertEqual(game.violations, [])
        self.assertEqual(game.sent, [])
        self.assertNotIn(f"tap {START[0]},{START[1]}", game.replayed)
        self.assertNotEqual(game.scene, "battle")


class Fill(Base):
    def test_already_complete_sends_nothing(self):
        g = FakeGame(ROSTER, ["机械师", "卡达", "褐果"])
        _, fpage, why = self.go(g, ["机械师", "卡达", "褐果"])
        self.assertEqual(why, "")
        self.assertEqual(g.replayed, [])
        self.assertEqual(RF.verify(fpage, ["机械师", "卡达", "褐果"]), "")

    def test_fill_empty_slots(self):
        g = FakeGame(ROSTER, ["维什戴尔"], cap=7)
        _, fpage, why = self.go(g, ["机械师", "卡达", "褐果"])
        self.assertEqual(why, "")
        self.assertEqual(sorted(g.formation), sorted(["维什戴尔", "机械师", "卡达", "褐果"]))
        self.assertEqual(RF.verify(fpage, ["机械师", "卡达", "褐果"]), "")
        self.assertEqual(fpage.payload.count, 4)
        self.assertEqual(len(self.taps(g)), 9)               # (slot, card, 确认) x 3
        self.assertSafe(g)

    def test_fill_when_pick_list_excludes_members(self):
        g = FakeGame(ROSTER, ["维什戴尔", "三角初华"], list_members=False)
        _, fpage, why = self.go(g, ["卡达", "褐果"])
        self.assertEqual(why, "")
        self.assertIn("卡达", g.formation)
        self.assertIn("褐果", g.formation)
        self.assertSafe(g)

    def test_full_team_replaces_only_unrequired_temp_first(self):
        g = FakeGame(ROSTER, ["维什戴尔", "机械师", "三角初华", "乌啾"], cap=4, temps=("乌啾",))
        _, fpage, why = self.go(g, ["机械师", "卡达"])
        self.assertEqual(why, "")
        self.assertIn("机械师", g.formation)
        self.assertIn("卡达", g.formation)
        self.assertNotIn("乌啾", g.formation)                 # the unrequired temporary one goes first
        self.assertEqual(len(g.formation), 4)
        self.assertSafe(g)

    def test_full_team_never_removes_required_or_keep(self):
        g = FakeGame(ROSTER, ["维什戴尔", "机械师", "三角初华"], cap=3)
        _, fpage, why = self.go(g, ["机械师", "褐果"], keep=["三角初华"])
        self.assertEqual(why, "")
        self.assertEqual(sorted(g.formation), sorted(["机械师", "三角初华", "褐果"]))
        self.assertSafe(g)

    def test_no_room_and_nothing_replaceable_sends_nothing(self):
        g = FakeGame(ROSTER, ["机械师", "卡达"], cap=2)
        _, fpage, why = self.go(g, ["机械师", "卡达", "褐果"])
        self.assertIn("上限", why)
        self.assertEqual(g.replayed, [])

    def test_required_count_vs_replaceable(self):
        g = FakeGame(ROSTER, ["机械师", "维什戴尔"], cap=3)
        _, _, why = self.go(g, ["机械师", "卡达", "褐果"], keep=["维什戴尔"])
        self.assertIn("不够", why)
        self.assertEqual(g.replayed, [])

    def test_paging_with_known_operation(self):
        roster = [f"干员{i}" for i in range(10)] + ["褐果"]
        g = FakeGame(roster, ["干员0"], page_size=8)
        _, fpage, why = self.go(g, ["褐果"], pager=g.page_next)
        self.assertEqual(why, "")
        self.assertIn("褐果", g.formation)
        self.assertSafe(g)

    def test_practical_picker_scrolls_only_within_cards_and_rechecks_name(self):
        roster = [f"干员{i}" for i in range(10)] + ["褐果"]
        for axis in ("horizontal", "vertical"):
            g = FakeGame(roster, ["干员0"], page_size=8)
            gestures = []
            def post(script, timeout=None):
                self.assertEqual(g.scene, "pick")
                op, start, end = script.split()
                self.assertEqual(op, "swipe")
                x0, y0 = map(int, start.split(","))
                x1, y1 = map(int, end.split(","))
                self.assertTrue(all(560 <= x <= 1200 for x in (x0, x1)))
                self.assertTrue(all(140 <= y <= 640 for y in (y0, y1)))
                gestures.append(script)
                if (axis == "horizontal" and x0 > x1) or (axis == "vertical" and y0 > y1):
                    g.page_next(None, None)
                return "ok swipe"
            g.post = post
            _, page, why = self.go(g, ["褐果"])
            self.assertEqual(why, "")
            self.assertEqual(len(gestures), 1 if axis == "horizontal" else 2)
            self.assertIn("褐果", g.formation)
            self.assertSafe(g)

    def test_not_visible_without_pager_hands_over_on_pick(self):
        roster = [f"干员{i}" for i in range(10)] + ["褐果"]
        g = FakeGame(roster, ["干员0"], page_size=8)
        _, fpage, why = self.go(g, ["褐果"])
        self.assertIn("没有登记的翻页操作", why)
        self.assertIsNone(fpage)                              # the screen is on the squad-pick page
        self.assertEqual(len(self.taps(g)), 1)                # only the empty slot
        self.assertNotIn(f"tap {CONFIRM[0]},{CONFIRM[1]}", g.replayed)
        self.assertSafe(g)

    def test_paging_end_without_operator(self):
        roster = [f"干员{i}" for i in range(10)]
        g = FakeGame(roster, ["干员0"], page_size=8)
        _, _, why = self.go(g, ["褐果"], pager=g.page_next)
        self.assertIn("翻到底", why)
        self.assertNotIn(f"tap {CONFIRM[0]},{CONFIRM[1]}", g.replayed)

    def test_ocr_tail_name_counts_as_present(self):
        g = FakeGame(["安洁莉娜", "卡达"], ["安洁莉娜"])     # run 22: 予愿安洁莉娜 read as 安洁莉娜
        _, _, why = self.go(g, ["予愿安洁莉娜"])
        self.assertEqual(why, "")
        self.assertEqual(g.replayed, [])


class Refuse(Base):
    def test_not_a_formation_page(self):
        g = FakeGame(ROSTER, ["维什戴尔"])
        g.scene = "pick"
        g._open_pick(None)
        _, fpage, why = self.go(g, ["卡达"])
        self.assertIn("不是编队页", why)
        self.assertIsNone(fpage)
        self.assertEqual(g.replayed, [])

    def test_unreadable_count_or_cards(self):
        for fault in ("hide_count", "drop_card_read"):
            g = FakeGame(ROSTER, ["维什戴尔", "三角初华"], **{fault: True})
            _, fpage, why = self.go(g, ["卡达"])
            self.assertTrue(why, fault)
            self.assertEqual(g.replayed, [], fault)

    def test_no_live_client(self):
        g = FakeGame(ROSTER, ["维什戴尔"])

        class Bare:                                           # observe only: no post_replay (offline / fixture)
            observe = g.observe

        env = E.Env(client=Bare(), state=RunState(mode="fixture"), config=PilotConfig(), mode="fixture",
                    classifier=g.classify)
        page = first_page(env)
        fpage, why = RF.prepare(env, page, ["卡达"], sleep=lambda s: None)
        self.assertIn("post_replay", why)
        self.assertIs(fpage, page)
        self.assertEqual(g.replayed, [])

    def test_no_empty_slot_read(self):
        g = FakeGame(ROSTER, ["维什戴尔"], hide_slots=True)
        _, fpage, why = self.go(g, ["卡达"])
        self.assertIn("空位", why)
        self.assertIsNotNone(fpage)
        self.assertEqual(g.replayed, [])

    def test_slot_opens_unexpected_page(self):
        g = FakeGame(ROSTER, ["维什戴尔"], slot_opens="battle")
        _, fpage, why = self.go(g, ["卡达"])
        self.assertIn("没到选人页", why)
        self.assertIsNone(fpage)
        self.assertEqual(len(self.taps(g)), 1)                # no second tap after the unexpected page

    def test_recruit_type_pick_page_untouched(self):
        g = FakeGame(ROSTER, ["维什戴尔"], pick_variant="temp_recruit")
        _, _, why = self.go(g, ["卡达"])
        self.assertIn("招募类", why)
        self.assertEqual(len(self.taps(g)), 1)

    def test_pick_without_confirm(self):
        g = FakeGame(ROSTER, ["维什戴尔"], hide_confirm=True)
        _, _, why = self.go(g, ["卡达"])
        self.assertIn("确认", why)
        self.assertEqual(len(self.taps(g)), 1)

    def test_card_tap_not_registered_no_confirm(self):
        g = FakeGame(ROSTER, ["维什戴尔"], taps_ignored=True)
        _, fpage, why = self.go(g, ["卡达"])
        self.assertIn("没点确认", why)
        self.assertIsNone(fpage)
        self.assertNotIn(f"tap {CONFIRM[0]},{CONFIRM[1]}", g.replayed)
        self.assertSafe(g)

    def test_confirm_without_effect_is_caught(self):
        g = FakeGame(ROSTER, ["维什戴尔"], confirm_noop=True)
        _, fpage, why = self.go(g, ["卡达"])
        self.assertIn("卡达", why)
        self.assertIsNotNone(fpage)                           # back on the formation page, read back
        self.assertNotIn("卡达", g.formation)
        self.assertSafe(g)

    def test_confirm_that_loses_someone_is_caught(self):
        g = FakeGame(ROSTER, ["维什戴尔", "三角初华"], confirm_drops="三角初华")
        _, _, why = self.go(g, ["卡达"])
        self.assertIn("少了 三角初华", why)
        self.assertSafe(g)

    def test_ambiguous_similar_name_on_pick(self):
        g = FakeGame(["维什戴尔", "安洁莉娜"], ["维什戴尔"], list_members=False)
        _, _, why = self.go(g, ["予愿安洁莉娜"])
        self.assertIn("相近", why)
        self.assertEqual(len(self.taps(g)), 1)

    def test_empty_required(self):
        g = FakeGame(ROSTER, ["维什戴尔"])
        _, _, why = self.go(g, [])
        self.assertTrue(why)
        self.assertEqual(g.replayed, [])


class Guards(unittest.TestCase):
    def test_safe_xy(self):
        fp = T.FormationPage(start_xy=(1078, 667), quick_xy=(1003, 35))
        self.assertFalse(RF._safe_xy((1080, 667), fp))
        self.assertFalse(RF._safe_xy((1040, 640), fp))
        self.assertFalse(RF._safe_xy((1003, 35), fp))
        self.assertFalse(RF._safe_xy((0, 0), fp))
        self.assertFalse(RF._safe_xy(None, fp))
        self.assertTrue(RF._safe_xy(CONFIRM, fp))
        self.assertTrue(RF._safe_xy((280, 589), fp))

    def test_grants_are_scoped_after_prepare(self):
        g = FakeGame(ROSTER, ["维什戴尔"])
        env = env_for(g)
        RF.prepare(env, first_page(env), ["卡达"], sleep=lambda s: None)
        with self.assertRaises(AR.ReplayRefused):
            AR.replay_check(f"tap {CONFIRM[0]},{CONFIRM[1]}")
        with self.assertRaises(AR.ReplayRefused):
            AR.replay_check(f"tap {GRID[1][0]},{GRID[1][1]}")

    def test_missing_ops(self):
        fp = T.FormationPage(members=[T.Member("安洁莉娜"), T.Member("卡达")])
        self.assertEqual(RF.missing_ops(fp, ["予愿安洁莉娜", "卡达", "褐果", "褐果"]), ["褐果"])


if __name__ == "__main__":
    unittest.main()
