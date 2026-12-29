"""bfpilot.state - RunState persistence, observation bookkeeping and config loading (DESIGN §9).  Owner: F.

- load_state / save_state: JSON via T.to_jsonable / T.from_jsonable, atomic writes (*.tmp + os.replace),
  previous version kept as *.prev.json.
- observe(st, page, step): fold one classified page into the run state (HUD last-known values, life
  staleness, floor changes, map memory, inventories).  Returns human notes for the log.
- apply(st, decision, outcome, step): record what the engine did (memo, pending, expect, history, counters).
- load_config: PilotConfig defaults < policy_data.config_defaults < config.json < CLI flags.

Memo keys accepted by apply() (Decision.memo, written by policies):
  'field'                 -> setattr(RunState.field)                      e.g. {'loaded_item': '标准引擎'}
  'flags.x' / 'counters.x' -> flags[x] = v / counters[x] += v (counters are INCREMENTS)
  'counters=x'            -> counters[x] = v (absolute set)
  'floor.field'           -> the current FloorMemory's field               e.g. {'floor.zoomed_out': True}
  'list_field+'           -> append to a RunState list ('relics+', 'stored_tickets+', 'squad+' with a dict)
  'floor.list_field+'     -> append to a FloorMemory list ('floor.events_done+')
  'loaded_verified'       -> True: loaded_verified_step = this step
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import time
import typing
from collections import Counter
from typing import Any, Optional

from bfpilot import bank as _bank
from bfpilot import inventory as INV          # parts ledger after shop trades / planting (live 2026-11-27)
from bfpilot import shop_memory as SM         # shop node identity by floor + cell, entry / leave (live 2026-11-27)
from bfpilot import types as T
from bfpilot.types import (ActKind, Decision, DecisionKind, DecisionRecord, FloorMemory, NodeMemo, OperatorEntry,
                           Page, PageKind, PartEntry, PilotConfig, RunState, ShopMemo, StepOutcome, TrivialKind)

MAX_RECORDS = 200


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def new_run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


# ----------------------------------------------------------------------------------------------------------
# load / save
# ----------------------------------------------------------------------------------------------------------
def load_state(path: str, *, mode: str) -> RunState:
    """Load RunState from path; a new RunState (run_id=now) when the file is absent or unreadable."""
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            st = T.from_jsonable(RunState, data)
            # Legacy parts OCR sometimes attached an empty value field to the name.
            for part in st.parts or []:
                if part.value is None and part.name and part.name.endswith("(估价)"):
                    part.name = part.name.removesuffix("(估价)")
            if not st.run_id:
                st.run_id = new_run_id()
            return st
        except (OSError, ValueError, TypeError, KeyError) as e:
            # run 25 F5 (2026-11-13 18:03): the file was a complete state followed by stale bytes ("Extra data") and the
            # pilot started a FRESH run (squad / relics / floor memory lost) → recover the leading JSON object first
            rec = _recover_prefix(path)
            if rec is not None:
                try:
                    os.replace(path, path + ".corrupt.json")
                except OSError:
                    pass
                rec.flags["_load_error"] = f"recovered leading JSON after {type(e).__name__}: {e}"
                return rec
            bad = path + ".corrupt.json"
            try:
                os.replace(path, bad)
            except OSError:
                pass
            st = _fresh(mode)
            st.flags["_load_error"] = f"{type(e).__name__}: {e} (moved to {os.path.basename(bad)})"
            return st
    return _fresh(mode)


def _recover_prefix(path: str) -> Optional[RunState]:
    """A state file with trailing garbage: decode the leading JSON object; None unless it has a run_id."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            data, _end = json.JSONDecoder().raw_decode(f.read())
        st = T.from_jsonable(RunState, data)
        return st if st.run_id else None
    except Exception:                                    # noqa: BLE001
        return None


def _fresh(mode: str, target_ending: str = "I") -> RunState:
    t = now_iso()
    return RunState(run_id=new_run_id(), mode=mode, started_at=t, updated_at=t, target_ending=target_ending)


def save_state(st: RunState, path: str) -> None:
    """Atomic write: path.tmp -> os.replace(path); the previous file is kept as <stem>.prev.json."""
    if not path:
        return
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    st.updated_at = now_iso()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(T.to_jsonable(st), ensure_ascii=False, separators=(",", ":")))
    if os.path.exists(path):
        stem = path[:-5] if path.endswith(".json") else path
        try:
            os.replace(path, stem + ".prev.json")
        except OSError:
            pass
    os.replace(tmp, path)


def new_run(st: Optional[RunState], *, target_ending: str, mode: str) -> RunState:
    """A fresh RunState for a new run.  User judgement flags (flags not starting with '_') carry over."""
    fresh = _fresh(mode, target_ending)
    if st is not None:
        fresh.flags = {k: v for k, v in st.flags.items() if not k.startswith("_") and k in _USER_FLAG_CARRY}
    return fresh


# judgement flags the user sets once and that stay valid across runs
_USER_FLAG_CARRY = {"strong_team", "has_arts_dps", "stable_dps", "has_heavy_blocker", "user_ok_event_battle",
                    # v0.3 (squad_selection.json switches, account facts, CLI choices of this invocation):
                    # pilot.py sets / clears squad_override and goal_high_roll per invocation; they must survive
                    # the opening's state reset inside the same invocation.
                    "civ_ready", "t0_fit_threshold", "goal_high_roll", "squad_override", "target_ending_fixed",
                    "difficulty_target", "lifegame_nodes", "mech_e2_unlocked", "endings_cleared", "sandbox",
                    # v0.5: stages the fighter recommended skipping (future routing, LIVE_RUN_GAPS #38)
                    "fighter_skip_stages"}


# ----------------------------------------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------------------------------------
def cur_floor(st: RunState) -> Optional[FloorMemory]:
    if st.floor is None:
        return None
    return st.floors.get(str(st.floor))


def ensure_floor(st: RunState, n: int, step: int, name: str = "") -> FloorMemory:
    key = str(n)
    fm = st.floors.get(key)
    if fm is None:
        fm = FloorMemory(floor=n, name=name or "", entered_step=step)
        st.floors[key] = fm
    elif name and not fm.name:
        fm.name = name
    return fm


def _add(a: T.Cell, b: T.Rel) -> T.Cell:
    return (a[0] + b[0], a[1] + b[1])


def _route():
    try:
        from bfpilot import route  # type: ignore
        return route
    except Exception:
        return None


# ----------------------------------------------------------------------------------------------------------
# observe
# ----------------------------------------------------------------------------------------------------------
ENDING_ENCOUNTER_NAMES = frozenset(("线人", "线人与线索", "泪之聚落", "神明之殇"))


def observe(st: RunState, page: Page, step: int) -> list[str]:
    """Fold a classified page into the run state.  Returns notes for the log."""
    notes: list[str] = []
    hud = page.hud
    if st.flags.get("plank_appraisal_before") or st.flags.get("plank_appraisal_attempt"):
        from bfpilot import plank_appraisal
        plank_appraisal.on_page(st, page)
    carried = st.flags.pop("_inv_notes", None)          # ledger lines written by the last apply() (shop trades)
    if carried:
        notes += [f"零件记账: {x}" for x in carried]
    # ---------- floor change (before HUD so ap_start can be filled)
    if _reentry_after_exit(st, page):
        notes += _refresh_recollection(st, step)
        if page.kind == PageKind.TRIVIAL:
            hud = None  # A title can still overlay the old map and its remaining AP.
    if page.kind == PageKind.TRIVIAL and isinstance(page.payload, T.TrivialPage) \
            and page.payload.kind == TrivialKind.FLOOR_TITLE and page.payload.floor is not None:
        n = page.payload.floor
        if n == 7 and st.floor in (3, 4, 5) and page.payload.floor_name == "未萌生的摇篮":
            effect_text = " ".join([page.payload.text or ""] + [t.t for t in page.texts]).replace(" ", "")
            effect = re.search(r'进入黑潭[，,]触发了[“「"]?(全知者盲区|未亡者遗怨|消耗螺旋|换心联结|源石之城|巨人摇篮|迪斯科狂热|已知浩劫|孤立石林)', effect_text)
            st.flags["wonderland_theme"] = effect[1] if effect else None
            if effect:
                st.flags["wonderland_fog_floor"] = st.floor
                st.flags["wonderland_fog"] = {"全知者盲区": "blue", "未亡者遗怨": "green", "消耗螺旋": "orange",
                                               "换心联结": "purple", "源石之城": "gold"}.get(effect[1], "red")
            elif st.flags.get("wonderland_fog_floor") != st.floor:
                st.flags.update(wonderland_fog_floor=st.floor, wonderland_fog="unknown")
        # During the cave transition the previous map can still be visible under the banner.
        # Never apply both floor changes or attribute that map's AP to the destination.
        if hud is not None and 7 in (st.floor, n, hud.floor):
            if hud.floor is not None and hud.floor != n:
                hud = None
            elif hud.floor is None:
                hud = dataclasses.replace(hud, ap=None, title="")
        if st.floor != n:
            notes.append(f"floor {st.floor} → {n} ({page.payload.floor_name})")
            notes += SM.leave(st, step, reason="换层")
            _leave_floor(st, n)
        st.floor = n
        notes += _forward_step_return(st)
        if page.payload.floor_name:
            st.floor_name = page.payload.floor_name
        ensure_floor(st, n, step, page.payload.floor_name)
    elif page.kind == PageKind.MAP and hud is not None and hud.floor is None and hud.title == "未萌生的摇篮":
        # The cave's map HUD names it without the usual “(第N层)” suffix.
        hud = dataclasses.replace(hud, floor=7)
    if hud is not None and hud.floor is not None and hud.floor != st.floor:
        notes.append(f"floor {st.floor} → {hud.floor}")
        notes += SM.leave(st, step, reason="换层")
        _leave_floor(st, hud.floor)
        st.floor = hud.floor
        ensure_floor(st, hud.floor, step, hud.title)
        notes += _forward_step_return(st)
    # ---------- HUD last-known values
    if hud is not None:
        notes += _absorb_hud(st, hud, page, step)
    # Older resumes could still carry the previous cave's colour. Require both
    # the current effect and the last recorded main floor before correcting it.
    if (st.floor == 7 and st.floor_name == "未萌生的摇篮"
            and st.flags.get("utopia_type_f7") == "迪斯科狂热"
            and "技能结束后向周围随机移动" in (st.flags.get("utopia_effect_f7") or "")):
        pond = st.floors.get("7")
        if pond and pond.entered_step:
            prior = [(fm.entered_step, i) for i in (3, 4, 5) if (fm := st.floors.get(str(i)))
                     and fm.entered_step and fm.entered_step < pond.entered_step]
            if prior:
                st.flags.update(wonderland_fog_floor=max(prior)[1], wonderland_fog="red")
    # The cave's name can be visible only on its entry frame. Keep the identification for later reward pages.
    if (st.flags.get("wonderland_fog") == "unknown" and st.flags.get("wonderland_fog_floor") == 5
            and st.flags.get("orange_outer_spare") is not None and isinstance(st.floor, int) and st.floor >= 7):
        # In both recorded F5 entries the floor is named 未萌生的摇篮. The orange effect is a second line.
        transition = isinstance(page.payload, T.TrivialPage) and page.payload.kind == TrivialKind.FLOOR_TITLE
        title = page.payload.floor_name if transition else None
        effect_line = r'进入黑潭[，,]触发了[“「"]?消耗螺旋[”」"]?'
        orange_transition = transition and (
            re.search(effect_line, page.payload.text) or
            any(re.fullmatch(effect_line, t.t.replace(" ", "")) for t in page.texts))
        if orange_transition or title == "消耗螺旋" or (hud and hud.title == "消耗螺旋"):
            st.flags["wonderland_fog"] = "orange"
    # ---------- per page
    if page.kind != PageKind.FORWARD_STEP:
        st.flags.pop("forward_inspected", None)
        st.flags.pop("forward_verified_names", None)
    pl = page.payload
    if (page.kind != PageKind.PARTS_BOX or not isinstance(pl, T.PartsBoxPage)
            or st.pending and st.pending.kind == "plank_box"):
        st.flags.pop("_box_scan", None)
    try:
        notes += _track_loss_gain_give(st, page, step)          # audit #2: a collectible given at 失与得 / 回滚文明
        if page.kind == PageKind.MAP and isinstance(pl, T.MapView):
            if (st.decisions and st.decisions[-1].reason == "hop verify failed"
                    and unspent_hop(st, page, step)):
                notes.append(f"重新识别仍在原位，撤回未发生的移动记录 {undo_last_go(st)}")
                st.flags.pop("plan_ahead", None)
                st.flags.pop("floor_plan", None)
                st.loaded_verified_step = None
            if hud and isinstance(hud.floor, int) and 1 <= hud.floor <= 6:
                st.flags.pop("orange_outer_spare", None)
                st.flags.pop("orange_outer_moves", None)
            shifted = panel_shifted_frame(st, page)
            if shifted:
                # LRG #58 (run 22 F1 raw 0039/0040): a node panel hid 行动力 and shifted the map (6-column grid on a
                # 5-column floor); the re-anchor put the player one cell off and wrote 险路尽头 onto the shop's cell.  The
                # #55 branch closes the panel and re-reads: memory is updated only from that fresh frame.
                notes += _absorb_move_panel(st, pl)
                notes.append("map frame with a node panel hiding 行动力: not absorbed into floor memory (#58)")
            else:
                notes += _absorb_map(st, pl, step)
                if _source_clear_after_handoff(st, pl, hud):
                    st.flags[f"utopia_cleared_f{st.floor}"] = True
                    notes.append("手打后回到理想源，实托邦图标消失，已核对文明开化的行动力返还")
                elif _confirmed_source_victory(st, pl, hud):
                    st.flags[f"utopia_cleared_f{st.floor}"] = True
                    notes.append("本层理想源的坐标、编队与成功结算相符，地图已无实托邦标志")
            if pl.move_panel is not None:
                notes += _join_panel_rows(st, page, step)
            notes += _map_after_shop(st, step, None if shifted else getattr(cur_floor(st), "player_cell", None))
            SM.note_map(st, step, st.box_count)
        elif page.kind == PageKind.TRIVIAL and isinstance(pl, T.TrivialPage):
            notes += _absorb_trivial(st, pl, page, step)
        elif page.kind == PageKind.PARTS_BOX and isinstance(pl, T.PartsBoxPage):
            if not st.pending or st.pending.kind != "plank_box":
                if hud and any(a is not None and b is not None and a != b
                               for a, b in ((hud.box_count, pl.count), (hud.box_cap, pl.cap))):
                    st.flags.pop("_box_scan", None)
                    st.flags["parts_partial"] = True
                    notes.append("零件箱和顶栏的数量或容量不一致，需要重新核对。")
                else:
                    notes += _absorb_box(st, pl, step)
            from bfpilot import parse as _P
            loaded = _P.parts_box_loaded(page.info)          # ark #59 「装载中: X」 (info only; H-09 still verifies)
            if loaded is not None:
                st.flags["box_loaded_item"] = loaded or "?"
        elif page.kind == PageKind.PART_DETAIL and isinstance(pl, T.PartDetailPage):
            notes += _absorb_part_detail(st, pl)
        elif page.kind == PageKind.COLLECTIBLES and isinstance(pl, T.CollectiblesPage):
            notes += reconcile_relic_panel(st, page)
            first_read = not st.relics
            known = {_relic_key(r) for r in st.relics}
            new = []
            for r in pl.relics:
                key = _relic_key(r)
                if key and key not in known:
                    new.append(r)
                    known.add(key)
            st.relics += new
            if new:
                notes.append("relics +" + ",".join(new))
                if not first_read and not st.flags.get("relic_audit_active"):  # inventory discovery is not a new pickup
                    notes += _note_next_op_relic(st, new)
        elif page.kind == PageKind.HIRE and isinstance(pl, T.HirePage):
            notes += _recheck_hire(st, pl, step)
        elif page.kind == PageKind.FORMATION and isinstance(pl, T.FormationPage):
            from bfpilot import emergency_ops as _EM
            _EM.note_formation(st, page, step)          # who goes into the battle (single-use operators, 11-13)
            spent = _EM.spent_names(st)
            for m in pl.members:
                if _na_squad_emergency_member(st, m, step):
                    continue                            # 团结阵线 棋盒 应急干员 (VOD-NA squad check)
                if (m.name or "").strip().removesuffix("(临时)") == "机械师" and "机械师" in spent:
                    # the temporary one is used up: a 机械师 on a later formation is a formal recruit
                    _ensure_op(st, "机械师", step, level=m.level, source="formation")
                    continue
                if (m.name or "").strip().removesuffix("(临时)") == "机械师" and not any(
                        o.name == "机械师" and (o.source or "") in FORMAL_SOURCES and not o.temp for o in st.squad):
                    # user 2026-11-13 「临时的机械师不是正式的机械师，每次进入新的对局都会有临时的机械师，但是临时的机械师只能
                    # 用一次」: every run starts with a temporary (后备精通 / support) 机械师; seen on the formation before any
                    # formal recruit = the temporary one (run 25: stored as a formal E2 → 重装券 skipped the 机械师 search)
                    _ensure_op(st, "机械师", step, temp=True, level=m.level, source="support_temp")
                    continue
                if FORMATION_TAIL_MERGE_ON and _formation_tail_of_member(st, pl, m.name):
                    # run 30 F2 (2026-11-14): the formation card read 「安洁莉娜 Lv80」 for 予愿安洁莉娜 → a ghost 6★
                    # 安洁莉娜 joined the squad and 先行一步 thought there was a second E1 6★.  A name that is the tail
                    # of a squad member who is not on this page under the full name is that member.
                    continue
                _ensure_op(st, m.name, step, temp=m.temp, level=m.level, source="formation")
        elif page.kind == PageKind.FORWARD_STEP and isinstance(pl, T.ForwardStepPage):
            if pl.selected_index and pl.selected_name:
                st.flags.setdefault("forward_verified_names", {})[str(pl.selected_index)] = pl.selected_name
            members = [o for o in st.squad if o.name == getattr(pl, "selected_name", None) and not o.away]
            if pl.selected_elite in (1, 2) and len(members) == 1:
                members[0].promoted = pl.selected_elite == 2
                if pl.selected_elite == 1 and (members[0].level or 0) > 80:
                    members[0].level = None  # an older level above the E1 cap belongs to a different reading
        elif page.kind == PageKind.RECRUIT_DONE and isinstance(pl, T.RecruitDone):
            for name in pl.team:
                _ensure_op(st, name, step, source="initial")
        elif page.kind == PageKind.SHOP and isinstance(pl, T.ShopPage):
            notes += _absorb_shop(st, pl, step)
        elif page.kind == PageKind.SEED_PLANT and isinstance(pl, T.SeedPlantPage):
            notes += INV.seeds_held(st, pl.stock, step)        # 「(库存k)」 = the 种子 held (live 1671: 库存0, state had 2)
        elif page.kind == PageKind.RECRUIT and isinstance(pl, T.RecruitPage):
            if _na_hope_misread(st, pl):
                notes.append(f"招募页希望读成 {pl.hope}/{pl.hope_max} < 已知上限 {st.hope_max}: 不采用(BUG-NA-02)")
            elif _fd01_hope_preview(st, pl):
                notes.append(f"招募页希望 {pl.hope} 是选中「{pl.detail_name}」后的预览: 不采用, 仍按 {st.hope}(GAP-FD-01)")
                if pl.hope_max is not None:
                    st.hope_max = pl.hope_max
            else:
                if pl.hope is not None:
                    st.hope = pl.hope
                if pl.hope_max is not None:
                    st.hope_max = pl.hope_max
            if pl.kept is not None:                        # BUG-QY-02: 「把券存下来(已留存N/3)」 = N stored already
                notes += sync_stored_tickets(st, pl.kept, source="招募页 已留存")
        elif page.kind == PageKind.TICKET_KEEP and isinstance(pl, T.TicketKeepPopup):
            if pl.kept is not None:                        # 「已留存N/3」 before this one is confirmed
                notes += sync_stored_tickets(st, pl.kept, source="存券弹窗 已留存")
        elif page.kind == PageKind.SPECIAL_RECRUIT and isinstance(pl, T.SpecialRecruitPage):
            if pl.none_left:
                notes += sync_stored_tickets(st, 0, exact=True, source="特别招募 没有留存的券")
            elif pl.tickets:
                notes += sync_stored_tickets(st, len(pl.tickets), names=[t.name for t in pl.tickets], exact=True,
                                             source="特别招募 券列表")
        elif page.kind == PageKind.EVENT and isinstance(pl, T.EventPage) and (pl.title or "").strip() in ENDING_ENCOUNTER_NAMES:
            # Bind the title only to the immediately preceding completed map hop. Later event frames can repeat.
            fm = cur_floor(st)
            hop = st.flags.get("_last_go") or {}
            if (fm is not None and hop.get("floor") == fm.floor and hop.get("step") == step - 1
                    and isinstance(hop.get("cell"), (tuple, list)) and len(hop["cell"]) == 2):
                key = T.cell_key(hop["cell"])
                node = fm.nodes.get(key)
                if node and node.visited_step == hop["step"]:
                    # The node moves with FloorMemory when the provisional grid is re-anchored.
                    if node.detail is None:
                        node.detail = T.NodeDetail(label=node.label)
                    node.detail.name = pl.title.strip()
                    node.detail.step_read = step
        elif page.kind == PageKind.EVENT and isinstance(pl, T.EventPage) and (pl.title or "").strip() == "险路尽头":
            n = dead_end_ticket_count(pl)
            if n is not None:                              # 「召集同伴(使用留存的券招募干员 你有N张招募券)」
                notes += sync_stored_tickets(st, n, exact=True, source="险路尽头 你有N张招募券")
        elif page.kind == PageKind.LIFEGAME:
            notes += _absorb_lifegame(st, page)
        elif page.kind == PageKind.POPUP and getattr(pl, "kind", None) == T.PopupKind.ITEM_DETAIL:
            notes += _absorb_item_popup(st, pl)
        # user 2026-11-13 16:30 (run 25: the opening's 应急干员 机械师 was stored as a normal member, so the shop
        # bought 铁卫-新典训 for him → 「0 名可以生效」): the game's 「应急干员X将在本次战斗后离开」 (the dialog, or its
        # text folded into the formation while it fades in) marks X as a one-battle operator (hired + temp)
        if page.kind in (PageKind.POPUP, PageKind.FORMATION, PageKind.UNKNOWN):
            from bfpilot import emergency_ops as EM
            lines = list(page.info or []) + [str(getattr(pl, "text", "") or "")]
            marked = EM.mark_from_lines(st, lines, step)
            if marked:
                notes.append("应急干员(只打一场): " + ",".join(marked))
    except Exception as e:  # bookkeeping must never crash a step
        notes.append(f"state.observe error on {page.kind.value}: {type(e).__name__}: {e}")
    return notes


# BUG-QY-02 / VOD-QY-EV-01 (幻术杯 青云 BV1D9Wb6wEiY 11:20 / 23:19): RunState.stored_tickets is written when the pilot itself
# confirms 「确认留存」 (policy_ops.decide_ticket_keep), but a state reset / recovery (run 25 18:03 / 19:45 dropped them) or a
# ticket stored by hand left it empty → 险路尽头 went straight to 说服同伴 with 3 tickets kept.  The pages that show the
# count keep it in sync: 招募页 / 存券弹窗 「已留存N/3」 (only ever raise the count), 干员特别招募 (the ticket list) and
# 险路尽头 「你有N张招募券」 (exact).  Unknown names are stored as TICKET_PLACEHOLDER.
TICKET_PLACEHOLDER = "招募券(职业未知)"
SYNC_STORED_TICKETS = True                 # module switch (VOD-QY-EV-01)
_DEAD_END_TICKETS_RE = None


def dead_end_ticket_count(ev: Any) -> Optional[int]:
    """「召集同伴(使用留存的券招募干员 你有N张招募券)」 → N; None when the option or the count is not on the page."""
    global _DEAD_END_TICKETS_RE
    if _DEAD_END_TICKETS_RE is None:
        import re
        _DEAD_END_TICKETS_RE = re.compile(r"你有\s*(\d+)\s*张招募券")
    for o in getattr(ev, "options", None) or []:
        if "召集同伴" not in (o.title or ""):
            continue
        m = _DEAD_END_TICKETS_RE.search(f"{o.effect or ''} {o.raw or ''}")
        if m:
            return int(m.group(1))
    return None


def sync_stored_tickets(st: RunState, n: int, *, names: Optional[list] = None, exact: bool = False,
                        source: str = "") -> list[str]:
    """Make st.stored_tickets agree with a count read on a page.  exact=False only raises it (pads with
    TICKET_PLACEHOLDER); exact=True also lowers it (drops placeholders first) or, with names, replaces it."""
    if not SYNC_STORED_TICKETS or n is None or n < 0:
        return []
    cur = list(st.stored_tickets or [])
    new = list(cur)
    if names is not None and exact:
        new = [str(x) for x in names]
    elif len(new) < n:
        new += [TICKET_PLACEHOLDER] * (n - len(new))
    elif exact and len(new) > n:
        while len(new) > n:
            i = next((j for j in range(len(new) - 1, -1, -1) if new[j] == TICKET_PLACEHOLDER), len(new) - 1)
            del new[i]
    if new == cur:
        return []
    st.stored_tickets = new
    return [f"stored_tickets {cur} → {new} ({source}, VOD-QY-EV-01)"]


def _recheck_hire(st: RunState, hp: T.HirePage, step: int) -> list[str]:
    # Scrolling a selected row can keep it selected. A second press then
    # deselects it, and tapping the grey button does not consume a hire.
    check = st.flags.pop("hire_attempt", None)
    if not hp.left or not hp.keeper:
        return []
    last = next((d for d in reversed(st.decisions) if d.kind != "stop"), None)
    if (not last or last.page_kind != "hire" or last.outcome != "ok"
            or not 0 < step - last.step <= 3 or not last.label.startswith(("确认雇佣 ", "雇佣 "))):
        return []
    for op in st.squad:
        if (not op.hired or op.source != "hire" or op.joined_step != last.step
                or op.name not in last.label or sum(c.name == op.name and c.price is not None
                    and c.price_state == "ok" for c in hp.cards) != 1):
            continue
        if check and check != dict(name=op.name, left=hp.left, keeper=hp.keeper, step=last.step):
            continue
        # An operator in this squad cannot still be offered on the very same shelf.
        st.squad.remove(op)
        for key in ("hires", "hires_this_node"):
            st.counters[key] = max(0, st.counters.get(key, 0) - 1)
        return [f"{op.name}仍在可雇佣名单，撤回本次未生效的入队记录"]
    return []


def _reentry_after_exit(st: RunState, page: Page) -> bool:
    """追忆 can replace the whole map without changing the HUD floor number."""
    n, pl = st.floor, page.payload
    go = st.flags.get("_last_go") or {}
    if (n not in (1, 2, 3, 4, 5) or "追忆" not in (st.relics or [])
            or go.get("floor") != n or go.get("kind") != "险路尽头" or go.get("purpose") != "exit"
            or st.flags.get("recollection_consumed")):
        return False
    if page.kind == PageKind.TRIVIAL and isinstance(pl, T.TrivialPage):
        return pl.kind == TrivialKind.FLOOR_TITLE and pl.floor == n
    # A resume can miss the banner. Require a replenished budget AND a verified
    # entrance far from the exit before discarding this map.
    return bool(page.kind == PageKind.MAP and isinstance(pl, T.MapView) and page.hud
                and page.hud.floor == n and page.hud.ap is not None and st.ap is not None
                and page.hud.ap > st.ap and pl.template_me and pl.template_me[0] == 0
                and pl.template_fit == "吻合" and go.get("cell") and go["cell"][0] >= 2
                and not pl.marker_missing and not pl.panel_covers_map)


def _refresh_recollection(st: RunState, step: int) -> list[str]:
    n = st.floor
    notes = SM.leave(st, step, reason="追忆")
    _leave_floor(st, n)
    old = st.floors.pop(str(n), None)
    trips = st.flags.get("shop_trips") or {}
    previous = {k: trips.pop(k) for k in list(trips) if k.startswith(f"{n}|")}
    st.flags["recollection_consumed"] = dict(floor=n, step=step, template=old.template if old else None,
                                              shop_trips=previous, battles=old.battles_done if old else 0)
    for key in list(st.flags):
        if (key.endswith(f"_f{n}") or key in (
                f"_floor_frame_{n}", f"stop_loss_f{n}_asked", "_last_go", "_map_seen", "_loaded_mover",
                "llm_last_map", "floor_plan", "plan_ahead", "ap_suspect", "ap_suspect_checked",
                "battle_in_utopia_range", "wonderland_fog", "wonderland_fog_floor")):
            st.flags.pop(key)
    for key in list(st.counters):
        if (key.startswith((f"llm_scan_{n}_", f"utopia_recheck_{n}_", f"preview_rescan_{n}_",
                            f"shop_refresh_f{n}_")) or key.endswith(f"_f{n}")):
            st.counters.pop(key)
    st.ap = st.ap_seen_step = None
    ensure_floor(st, n, step, st.floor_name)
    return notes + [f"追忆重入第{n}层，重新核对地图、商店与移动次数"]


def _forget_previous_cave(st: RunState) -> None:
    """Every new cave reuses floor number 7, including its scan and route cache keys."""
    st.floors.pop("7", None)
    for key in ("_floor_frame_7", "scout_cov_f7", "link_cov_f7", "mapscan_runs_f7", "scout_runs_f7",
                "likely_settlement_f7", "remnant_cells_f7", "resident_trail_f7", "map_template_f7",
                "visited_secret_merchant_f7", "shop_refresh_f7", "panel_skip_replan_f7", "no6_recheck_f7",
                "hunt_fallback_f7", "hunt_asked_f7", "stop_loss_f7_asked"):
        st.flags.pop(key, None)
    for key in list(st.flags):
        if key.startswith("utopia_") and key.endswith("_f7"):
            st.flags.pop(key)
    for key in list(st.counters):
        if key.startswith(("llm_scan_7_", "utopia_recheck_7_")):
            st.counters.pop(key)


def _leave_floor(st: RunState, next_floor: Optional[int] = None) -> None:
    if next_floor is not None and st.floor != next_floor and 7 in (st.floor, next_floor):
        if next_floor == 7 and st.floor is not None and st.floor < 7 and "7" in st.floors:
            _forget_previous_cave(st)
        # A completed cave's next move must not be sent as the previous route for an outer reward.
        for key in ("llm_last_map", "floor_plan", "plan_ahead", "_last_go"):
            value = st.flags.get(key)
            if isinstance(value, dict) and value.get("floor") == 7:
                st.flags.pop(key)
        # The cost of entering the portal may not yet have appeared on the outer HUD.
        # Restore its map memory, but wait for a fresh budget on both sides of the portal.
        st.ap = st.ap_seen_step = None
        st.flags.pop("ap_suspect", None)
        st.flags.pop("ap_suspect_checked", None)
        dest = st.floors.get(str(next_floor))
        if st.floor == 7 and dest:
            dest.zoomed_out = False  # A cave return can restore the zoomed-in view.
        st.floor_name = st.step_title = dest.name if dest else None
    st.flags.pop("plank_appraisal_before", None)
    st.flags.pop("plank_appraisal_attempt", None)
    if isinstance(st.floor, int) and st.floor >= 7:
        st.flags.pop("cave_bagua", None)
        st.flags.pop("bagua_used_cave_entry", None)
        st.flags.pop("cave_bagua_reserved", None)
        st.flags.pop("orange_outer_spare", None)
        st.flags.pop("orange_outer_moves", None)
    # a new floor: the loaded item must be re-verified on the move panel before any item move (H-09)
    st.loaded_verified_step = None
    if st.pending is not None and st.pending.kind in ("hop", "move_mode"):
        st.pending = None
    # per-map retry counters of policy_nodes belong to the floor they were counted on: a marker missed on the
    # last frame of floor 4 made floor 5's entry animation STOP after one wait (rogue8 0132 → 0140/0141).
    for k in ("marker_missing", "zoom_wait", "anchor_fail", "hop_none"):
        st.counters.pop(k, None)


def _forward_step_return(st: RunState) -> list[str]:
    """2026-11-11 wiring LIVE_RUN_GAPS #39 (run 12: the operator sent on 先行一步 came back E2 on the next floor but the
    state kept him away / not promoted, so the pilot wanted to send 机械师 again).  On a floor above the send floor
    (flags.forward_step_floor): every away member is back; after 「尝试探索树的内部」 (flags.forward_step_option) the
    one sent (flags.forward_step_send) is E2 now."""
    if st.floor is None:
        return []
    fl = st.flags or {}
    sent_floor = fl.get("forward_step_floor")
    away = [o for o in st.squad or [] if o.away]
    if not away or (isinstance(sent_floor, int) and st.floor <= sent_floor):
        return []
    inner = "内部" in str(fl.get("forward_step_option") or "尝试探索树的内部")
    sent = str(fl.get("forward_step_send") or "")
    back = []
    for o in away:
        o.away = False
        if inner and (not sent or o.name == sent or sent in o.name or o.name in sent):
            o.promoted = True
        back.append(o.name + ("(精二)" if o.promoted else ""))
    st.flags["forward_step_returned"] = st.floor
    return [f"先行一步回来: {'、'.join(back)}（LRG #39）"]


def _item_used(st: RunState, mode: Any) -> None:
    """Debit the verified copy. Fresh-item capacity is never evidence of remaining uses."""
    name = str(mode or "").strip().strip("“”\"「」")
    if name not in T.MOVE_ITEMS:
        return
    proof = st.flags.pop("_loaded_mover", None) or {}
    copies = [p for p in st.parts or [] if p.name.strip().strip("“”\"「」") == name]
    left = None
    if (st.loaded_verified_step is not None and proof.get("step") == st.loaded_verified_step
            and proof.get("name") == name and st.loaded_item == name):
        left = proof.get("uses")
    elif name == "一次性喷气背包" and any(p.uses_left == 1 for p in copies):
        left = 1  # A verified single-use pack can be used even with an unread twin.
    elif copies and len({p.uses_left for p in copies}) == 1:
        left = copies[0].uses_left
    if type(left) is int and 0 < left <= T.MOVE_ITEMS[name].uses:
        for p in copies:
            if p.uses_left == left:
                if left == 1:
                    st.parts.remove(p)
                else:
                    p.uses_left -= 1
                return
    # A confirmed move without a trustworthy identity invalidates the old budget,
    # not the inventory. Read the box and the actual rows again.
    for p in copies:
        p.uses_left = None
    st.flags[f"parts_recheck_f{st.floor}"] = True
    st.flags[f"parts_scan_f{st.floor}"] = False


FLOOR_ENTRY_AP_SUSPECT = 1          # LRG #22: a floor never starts with ≤1 AP in practice → look once more


def _ap_suspect(st: RunState, hud: T.Hud, page: Page) -> bool:
    """LRG #22: on a map page right after a map page, the HUD AP dropped by more than the last action expected.
    Also the floor's FIRST AP reading when it is ≤ FLOOR_ENTRY_AP_SUSPECT: run 7 read 7 as 1 right at the floor-3
    entry (verify 2026-11-11), where there is no previous map page on this floor to compare with."""
    if page.kind == PageKind.MAP and hud.ap is not None and hud.ap <= FLOOR_ENTRY_AP_SUSPECT \
            and (hud.floor is None or st.floor is None or hud.floor == st.floor):
        fm = cur_floor(st)
        if fm is not None and fm.ap_start is None:
            return True
    if page.kind != PageKind.MAP or st.last_page_kind != PageKind.MAP.value or st.ap is None or hud.ap is None:
        return False
    if hud.floor is not None and st.floor is not None and hud.floor != st.floor:
        return False
    drop = st.ap - hud.ap
    if drop <= 0:
        return False
    exp = getattr(st.last_expect, "hud", None) or {}
    allowed = -int(exp.get("ap", 0) or 0) if isinstance(exp, dict) else 0
    return drop > max(allowed, 0) + 1


def _absorb_hud(st: RunState, hud: T.Hud, page: Page, step: int) -> list[str]:
    notes = []
    if hud.title:
        st.step_title = hud.title
        if hud.floor is not None:
            st.floor_name = hud.title
    if hud.life is not None and LIFE_ZERO_GUARD_ON and hud.life == 0 and isinstance(st.life, int) and st.life > 0 \
            and page.kind not in (PageKind.BATTLE,):
        # run 30 F3 (2026-11-14, shop after 预算否决): the top bar flipped 9 ↔ 0 between frames (screenshot: 9/10).
        # Life 0 means the run is over — a 0 on a normal page with a live life before is an OCR misread: keep it.
        notes.append(f"life 0 ignored (keep {st.life}; misread)")
    elif hud.life is not None:
        if st.life != hud.life:
            notes.append(f"life {st.life}→{hud.life}")
        notes += resolve_battle_leak_check(st, hud)        # VOD-PD-ECO-01: first HUD after a battle
        st.life = hud.life
        st.life_seen_step = step
        st.life_stale = False
        if hud.life_max is not None:
            st.life_max = hud.life_max
    if hud.shield is not None:
        st.shield = hud.shield
    if hud.cmd_exp is not None:
        st.cmd_exp = hud.cmd_exp
    if hud.cmd_exp_max is not None:
        st.cmd_exp_max = hud.cmd_exp_max
    if hud.hope is not None:
        st.hope = hud.hope
    if hud.hope_max is not None:
        st.hope_max = hud.hope_max
    if getattr(hud, "relic_count", None) is not None:          # ark #6: the game's own relic count (LRG #38)
        st.flags["relic_count_hud"] = hud.relic_count
        st.flags.pop("relic_missing_check", None)
        if len(st.relics) > hud.relic_count:
            # The event can omit title quotes that the inventory screen includes.
            # Repair old runs only when merging such aliases exactly fits the HUD.
            unique = {}
            for item in st.relics:
                unique.setdefault(item.strip('“”"「」'), item)
            if len(unique) == hud.relic_count and all(unique):
                st.relics[:] = unique.values()
                notes.append("合并藏品名称引号差异，已与总数核对")
        # Older popup OCR could record the category header as a virtual grant.
        # Reconcile only that specific internal effect, never a real relic.
        if "发放加工品" in st.relics and len(set(st.relics)) > hud.relic_count:
            notes += note_relic_loss(st, "发放加工品", "加工品发放效果不计入收藏品总数")
    if getattr(hud, "appraisal", None) is not None:
        st.flags["appraisal_hud"] = hud.appraisal
    if getattr(hud, "box_count", None) is not None:
        st.box_count, st.box_cap = hud.box_count, hud.box_cap
    if hud.ingots is not None:
        if st.ingots is not None and st.ingots != hud.ingots:
            notes.append(f"ingots {st.ingots}→{hud.ingots}")
        st.ingots = hud.ingots
    checked = st.flags.pop("ap_suspect_checked", None) if hud.ap is not None else None
    if hud.ap is not None and _ap_suspect(st, hud, page) and not checked:
        # LRG #22: run 7 read AP 7 as 1 on a map page with no move.  Keep the old AP; decide_map looks once more.
        st.flags["ap_suspect"] = f"{st.ap}→{hud.ap}"
        notes.append(f"AP {st.ap}→{hud.ap} 可疑(没有对应的移动), 保留 {st.ap}")
    elif hud.ap is not None:
        st.flags.pop("ap_suspect", None)
        st.flags.pop("ap_stale", None)
        if st.ap is not None and st.ap != hud.ap:
            notes.append(f"AP {st.ap}→{hud.ap}")
        st.ap = hud.ap
        st.ap_seen_step = step
        fm = cur_floor(st)
        if fm is not None and fm.ap_start is None and page.kind == PageKind.MAP:
            fm.ap_start = hud.ap
    if hud.move_mode is not None:
        st.move_mode = hud.move_mode
        if hud.move_mode == "walk" and st.loaded_item is not None:
            notes.append(f"HUD 徒步: loaded item {st.loaded_item} cleared")
            st.loaded_item = None
            st.loaded_verified_step = None
    notes += absorb_utopia(st, hud.floor, present=hud.utopia_present, kind=hud.utopia_kind,
                           stage=hud.utopia_stage, policy=hud.utopia_policy, effect=hud.utopia_effect,
                           policy_effect=hud.utopia_policy_effect, unread=hud.utopia_unread)
    return notes


def add_utopia_range(st: RunState, floor: Optional[int], cells) -> bool:
    """v10 UT-05: merge cells into flags.utopia_range_f<n> (sorted 'c,r').  True when it changed."""
    if floor is None:
        return False
    key = f"utopia_range_f{floor}"
    st.flags[f"utopia_panel_range_f{floor}"] = True
    cur = {str(x) for x in (st.flags.get(key) or [])}
    new = cur | {T.cell_key(tuple(c)) for c in cells}
    if new == cur:
        return False
    st.flags[key] = sorted(new)
    return True


# v10 UT-02: legacy 「theme」 names that are not kinds (路过扣锭 = 方针 改良; 减回费 = 停止点)
_UTOPIA_LEGACY_THEMES = ("路过扣锭", "减回费")


def absorb_utopia(st: RunState, floor: Optional[int], *, present: Optional[bool] = None, kind: Optional[str] = None,
                  stage: Optional[str] = None, policy: Optional[str] = None, effect: Optional[str] = None,
                  policy_effect: Optional[str] = None, unread: bool = False) -> list[str]:
    """v10 UT-01 / UT-04 / UT-05: store what ark printed about this floor's 实托邦 (HUD, `ark utopia`, scout summary)
    as per-floor flags.  A stored utopia_type_f<n> that is not a real kind (e.g. 路过扣锭 from the old hint parser)
    is overwritten; a user-set one (flags.utopia_type_user_f<n>) is not."""
    if floor is None or (present is None and kind is None and policy is None and stage is None and not unread):
        return []
    fl = st.flags
    notes: list[str] = []
    if present is not None and fl.get(f"utopia_present_f{floor}") != present:
        fl[f"utopia_present_f{floor}"] = present
        notes.append(f"实托邦 F{floor}: {'有' if present else '没有'}")
    if kind:
        old = fl.get(f"utopia_type_f{floor}")
        if old != kind and (old not in T.UTOPIA_KINDS or not fl.get(f"utopia_type_user_f{floor}")):
            fl[f"utopia_type_f{floor}"] = kind
            notes.append(f"实托邦 F{floor} 种类 {old}→{kind}")
        if kind in T.UTOPIA_KINDS and not fl.get(f"utopia_cleared_f{floor}"):
            for th in T.UTOPIA_KINDS + _UTOPIA_LEGACY_THEMES:
                want = th == kind or (th == "减回费" and kind == "停止点")
                if bool(fl.get(f"utopia_{th}")) != want:
                    fl[f"utopia_{th}"] = want
    stage = T.norm_utopia_stage(stage)
    if stage and fl.get(f"utopia_phase_f{floor}") != stage:
        fl[f"utopia_phase_f{floor}"] = stage
    if policy and fl.get(f"utopia_policy_f{floor}") != policy:
        fl[f"utopia_policy_f{floor}"] = policy
        notes.append(f"实托邦 F{floor} 方针 {policy}")
    if effect and fl.get(f"utopia_effect_f{floor}") != effect:
        fl[f"utopia_effect_f{floor}"] = effect
    if policy_effect and fl.get(f"utopia_policy_effect_f{floor}") != policy_effect:
        fl[f"utopia_policy_effect_f{floor}"] = policy_effect
    if unread:
        fl[f"utopia_unread_f{floor}"] = True
    elif present and kind and fl.get(f"utopia_unread_f{floor}"):
        fl[f"utopia_unread_f{floor}"] = False
    return notes


def _rebase_start_frame(fm: FloorMemory, mv: T.MapView, anchor: T.Anchor, route: Any,
                        st: Optional[RunState] = None) -> list[str]:
    """The floor memory was stored in a provisional 'start' frame (player = (0, 0), usually the zoomed view on
    floor entry); a template / re-anchor frame has just appeared.  Shift every stored cell into the new frame
    (route.memory_shift), or drop the provisional cells when the shift can't be told.

    Without this the zoomed-entry cells stay at their (0, 0)-relative positions: run 5 floor 5 (rogue8 0142 →
    0143) left a phantom 未知的诡秘 at (2,1), the plan walked to it and stopped with "no hop xy".  B's note
    (ark_requests_B.md, For F) asked for this rebase.  Integration fix 2026-11-10."""
    shift = None
    try:
        shift = route.memory_shift(mv, fm, anchor) if route is not None else None
    except Exception:
        shift = None
    if shift == (0, 0):
        return ["start frame already matches the template frame"]
    if shift is None:
        n = len(fm.nodes)
        fm.nodes.clear()
        fm.edges = []
        fm.verified_cells.clear()
        fm.verified_edges.clear()
        fm.exit_cells = []
        fm.visited_order = []
        fm.player_cell = fm.start_cell = None
        return [f"start-frame memory dropped ({n} cells): no reliable shift to the {anchor.method} frame"]
    dx, dy = shift

    def mv_cell(c):
        return None if c is None else (c[0] + dx, c[1] + dy)

    nodes = {}
    for nm in fm.nodes.values():
        if nm.resident_seen_from is not None:
            nm.resident_seen_from = mv_cell(nm.resident_seen_from)
        nm.cell = mv_cell(tuple(nm.cell))
        nodes[T.cell_key(nm.cell)] = nm
    fm.nodes = nodes
    fm.edges = [T.sorted_edge(mv_cell(tuple(a)), mv_cell(tuple(b))) for a, b in fm.edges]
    fm.verified_cells = [mv_cell(c) for c in fm.verified_cells]
    fm.verified_edges = [T.sorted_edge(mv_cell(a), mv_cell(b)) for a, b in fm.verified_edges]
    fm.exit_cells = [mv_cell(tuple(c)) for c in fm.exit_cells]
    fm.visited_order = [mv_cell(tuple(c)) for c in fm.visited_order]
    fm.player_cell = mv_cell(fm.player_cell)
    fm.resident_scan_cell = mv_cell(fm.resident_scan_cell)
    if fm.utopia_outline:
        x, y, radius = fm.utopia_outline
        fm.utopia_outline = (x + dx, y + dy, radius)
    fm.start_cell = mv_cell(fm.start_cell)
    shops = {}
    for k, sm in fm.shops.items():
        if sm.cell is not None:
            sm.cell = mv_cell(tuple(sm.cell))
            k = T.cell_key(sm.cell)
        shops[k] = sm
    fm.shops = shops
    if st is not None:
        SM.rebase_flags(st, fm.floor, dx, dy)          # shop_here / sell3_nodes / shop_trips … move with the memory
    return [f"start-frame memory rebased by {shift} into the {anchor.method} frame"]


def _join_panel_rows(st: RunState, page: Page, step: int) -> list[str]:
    """Join only adjacent observations separated by one successful scan swipe."""
    pending = st.pending
    if not pending or pending.kind != "move_mode" or not pending.data.get("scan"):
        return []
    from . import appraisal
    data = pending.data
    previous = data.pop("scan_fragment", None)
    current = appraisal.panel_fragment(st, page, data.get("scan_box_step"), step)
    if not current:
        return []
    data["scan_fragment"] = current
    if (not previous or previous.get("step") != step - 1 or previous.get("layout") is None
            or not st.decisions or pending.created_step != step - 1
            or any(previous.get(k) != current[k] for k in ("stamp", "floor", "name", "movers", "count", "cap", "total"))):
        return []
    last = st.decisions[-1]
    pair = previous["layout"], current["layout"]
    swipe = "swipe 1060,300 1060,550" if pair == ("bottom", "upper") else "swipe 1060,550 1060,300"
    if last.step != step - 1 or last.outcome != "ok" or (last.script or "").split(";")[0].strip() != swipe:
        return []
    name = current["name"]
    if pair == ("walk", "middle"):
        # The second view has a cut-off engine followed by another complete
        # engine. Require the bottom anchor before disambiguating the overlap.
        current["walk_prefix"] = previous["uses"] + [previous["unassigned"]]
        return []
    if pair == ("middle", "bottom") and previous.get("walk_prefix"):
        # 1195–1197: the final short swipe shifts three named rows by 132 px
        # and binds the remaining-use label at the bottom to the last part.
        if (previous["names"][1:] != current["names"][:3]
                or previous["uses"][1:] + [previous["unassigned"]] != current["uses"]
                or any(abs(a - b - 132) > 5 for a, b in zip(previous["ys"][1:], current["ys"][:3]))):
            return []
        uses = previous["walk_prefix"] + [previous["uses"][0]]
    elif pair in (("upper", "bottom"), ("bottom", "upper")):
        upper, lower = (previous, current) if pair[0] == "upper" else (current, previous)
        # A one-row overlap would associate the stray label with the next
        # visible item. Exclude it only if that row's own count differs.
        if upper["unassigned"] == lower["uses"][0]:
            return []
        uses = upper["uses"] + [upper["unassigned"]]
    else:
        return []
    mine = [p for p in st.parts if T.MOVE_ITEM_ALIASES.get(p.name, p.name) == name]
    if len(mine) != 4 or any(p.uses_left not in (None, u) for p, u in zip(mine, uses)):
        return []
    for part, left in zip(mine, uses):
        part.uses_left = left
    if pair == ("middle", "bottom"):
        data["scan_walk_verified"] = step
    data["scan_seen"] = {**data.get("scan_seen", {}), name: sorted(uses)}
    return [f"移动方式跨页与零件箱逐行核对，{name}余次 {uses}。"]


def _absorb_move_panel(st: RunState, mv: T.MapView) -> list[str]:
    """Cross-area LD-6 (loot_discard 复核; knowledge integration 2026-11-11): the 选择移动方式 panel shows 剩余n次 per
    item → st.parts[*].uses_left by name (the box page never shows uses).  Only items the panel names are touched."""
    mp = mv.move_panel
    if mp is None or sum(bool(o.loaded) for o in mp.options) > 1:
        return []
    from . import appraisal
    seen, added = [], []
    # run 22 F4 (user 「你一共走了几个节点，你这收益也太低了」): the pilot knew 4 of ~11 parts — movers the panel lists
    # but state does not know are now added (per name: as many entries as this panel view shows), so the route
    # planner sees every mover it can use
    panel_rows: dict = {}
    for o in mp.options or []:
        name = (o.name or "").strip().strip("“”\"「」")
        if name in T.MOVE_ITEMS:
            panel_rows.setdefault(name, []).append(o)
    for name, rows in panel_rows.items():
        if len({r.xy[1] for r in rows if r.xy}) != len(rows):
            continue
        mine = [p for p in st.parts or [] if p.name.strip().strip("“”\"「」") == name]
        uses = [appraisal.panel_uses(o) for o in rows]
        if len(mine) > 1 and (len(uses) < len(mine) or None in uses):
            # A page boundary can show the second copy as the first row. A
            # partial group can confirm a subset but cannot identify its siblings.
            found = Counter(u for u in uses if u is not None)
            known = Counter(p.uses_left for p in mine if p.uses_left is not None)
            if not (found - known) or (len(known) and sum(found.values()) <= sum(known.values()) < len(mine)):
                continue
            # A conflicting glimpse cannot be combined with another page
            # to manufacture a complete group. Keep only this page's evidence.
            uses += [None] * (len(mine) - len(uses))
            for p in mine:
                p.uses_left = None
        for p, u in zip(mine, uses):
            if u is not None and p.uses_left != u:
                p.uses_left = u
                seen.append(f"{p.name}={u}")
        for u in uses[len(mine):]:
            st.parts = list(st.parts or []) + [PartEntry(name=name, uses_left=u)]
            added.append(f"{name}" + (f"({u}次)" if u is not None else ""))
    out = []
    if seen:
        out.append(f"move panel uses_left: {', '.join(seen)}")
    if added:
        out.append(f"move panel added unknown movers: {', '.join(added)}")
    return out


def _absorb_part_detail(st: RunState, pd: T.PartDetailPage) -> list[str]:
    """ark #57: the part detail card's 「| 剩余N次」 → uses_left of that part, only when exactly one part in the state
    has this name (the card shows one instance; two of the same name cannot be told apart)."""
    if not pd.name:
        return []
    mine = [p for p in st.parts or [] if p.name == pd.name]
    if len(mine) != 1:
        return []
    if type(pd.value) is int and pd.value >= 0:
        mine[0].value = pd.value
    if pd.uses_left is None or mine[0].uses_left == pd.uses_left:
        return []
    old, mine[0].uses_left = mine[0].uses_left, pd.uses_left
    return [f"part detail uses_left: {pd.name} {old}→{pd.uses_left}"]


def _confirmed_source_victory(st, view, hud):
    """Match the source to the last formation and victory even after loot popups."""
    floor = st.floor
    if (not hud or hud.floor != floor or hud.utopia_present or hud.utopia_unread
            or st.flags.get(f"utopia_cleared_f{floor}") or not st.battles
            or view.selected or view.move_panel or view.utopia_outline or view.marker_missing
            or view.template_fit != "吻合" or not view.template_me or not view.template
            or "实托邦" in (view.hint or "") or not view.grid or view.grid.utopia_outline
            or view.grid.utopia_outline_conflict):
        return False
    fm = cur_floor(st)
    board = st.flags.get("llm_last_map") or {}
    info = board.get("utopia") or {}
    if (not fm or not fm.utopia_outline or fm.template != view.template
            or board.get("run_id") != st.run_id or board.get("floor") != floor
            or board.get("template") != view.template or not info.get("active")
            or info.get("outline_conflict") or info.get("outline") != list(fm.utopia_outline)):
        return False
    cell = tuple(fm.utopia_outline[:2])
    source = fm.nodes.get(T.cell_key(cell))
    result = st.battles[-1]
    formation = st.flags.get("_battle_formation") or {}
    return bool(info.get("source_cells") == [list(cell)] and source and source.visited
                and source.visited_step and not source.pending_downgrade
                and source.kind in (T.NodeKind.EMPTY, T.NodeKind.PLAYER)
                and result.get("floor") == floor and result.get("success") is True
                and source.visited_step + 1 == formation.get("step")
                and formation["step"] < result.get("step", 0) <= st.step)


def _source_clear_after_handoff(st, view, hud):
    """A resumed game can skip the result text. Don't infer leak counts or a stage name."""
    floor = st.floor
    if (not hud or hud.floor != floor or hud.utopia_present or hud.utopia_unread
            or view.selected or view.move_panel or view.utopia_outline or view.marker_missing
            or view.template_fit != "吻合" or not view.template_me or "实托邦" in (view.hint or "")
            or st.squad_name != "文明开化分队" or st.flags.get(f"utopia_cleared_f{floor}")):
        return False
    board = st.flags.get("llm_last_map") or {}
    go = st.flags.get("_last_go") or {}
    formation = st.flags.get("_battle_formation") or {}
    weather = board.get("utopia") or {}
    cell = list(view.template_me)
    if (board.get("run_id") != st.run_id or board.get("floor") != floor or go.get("floor") != floor
            or board.get("template") != view.template or not weather.get("active")
            or weather.get("source_cells") != [cell] or go.get("cell") != cell
            or go.get("was_visited") or go.get("purpose") != "visit"
            or not 0 < board.get("step", 0) < go.get("step", 0) < formation.get("step", 0)
            or not isinstance(board.get("ap"), int) or hud.ap is None):
        return False
    return any(leg.get("dst") == cell and leg.get("mode") == go.get("mode")
               and leg.get("ap") in (-1, -2) and hud.ap == board["ap"] - leg["ap"]
               for leg in board.get("movement", {}).get("first_legs", []))


def _pond_scout_complete(mv: T.MapView, fm: FloorMemory, step: int) -> bool:
    """An older scout cannot name this layout. Match every content panel from one scan."""
    if (mv.template not in ("黑潭三横道", "黑潭三角形", "黑潭九宫格", "黑潭十六格", "黑潭横排六格") or mv.template_me != fm.player_cell or not mv.grid
            or not fm.scouted or mv.marker_missing or mv.panel_covers_map or mv.zoom_incomplete):
        return False
    from bfpilot.route import full_visible_topology
    if not full_visible_topology(mv):
        return False
    stamps = set()
    for rel, label in mv.grid.cells.items():
        if label == "○" or label.startswith("★"):
            continue
        nm = fm.nodes.get(T.cell_key(_add(fm.player_cell, rel)))
        d = nm.detail if nm else None
        if (not d or not d.name or d.rel != rel or d.label != label
                or d.step_read < (fm.entered_step or 0) or not 0 <= step - d.step_read <= 3):
            return False
        stamps.add(d.step_read)
    return len(stamps) == 1


def _stale_edge_dot(st, fm, mv, anchor, route, step):
    """A zoomed F4 frame can add a lone ○ outside the layout (1447–1448).
    Require a second, complete view matching the independent mapscan.
    """
    if (st.floor != 4 or fm.floor != 4 or st.target_ending != "I" or "谒日之祈" in (st.relics or [])
            or st.flags.get("remnant_cells_f4") or st.flags.get("link_cov_f4") is not True
            or not fm.mapscanned or fm.topology_failures or not fm.verified_cells
            or not re.fullmatch(r"floor-4-\d{2}", fm.template or "") or mv.template != fm.template
            or not fm.cols or not fm.rows or (mv.floor_cols,mv.floor_rows) != (fm.cols,fm.rows)
            or anchor.method != "template" or anchor.confidence != 1 or mv.template_me != anchor.player_cell
            or mv.zoomed or mv.zoom_incomplete or mv.selected or mv.move_panel or mv.separate_blocks
            or len(fm.nodes) != len(fm.verified_cells) + 1
            or not mv.player_xy or (mv.spacing_px or 0) <= 0 or not route or not route.full_visible_topology(mv)):
        return None
    pc = anchor.player_cell
    cells = {_add(pc, r) for r in mv.grid.cells}
    edges = {T.sorted_edge(_add(pc, a), _add(pc, b)) for a,b in mv.grid.edges}
    if (cells != set(fm.verified_cells) or edges != set(fm.verified_edges) or edges != set(fm.edges)
            or cells != {c for edge in edges for c in edge}
            or any(not (0 <= x < fm.cols and 0 <= y < fm.rows) for x,y in cells)
            or any(T.node_kind(s) in route.UNKNOWN_KINDS or T.node_kind(s) == T.NodeKind.UNREAD
                   for s in mv.grid.cells.values())
            or any(not n.linked or _add(pc,n.rel) not in cells for n in mv.nodes)):
        return None
    extra = set(fm.nodes) - {T.cell_key(c) for c in cells}
    if len(extra) != 1:
        return None
    key = extra.pop()
    dot = fm.nodes[key]
    c = dot.cell
    # A badge, panel, visit, pending change or even one walking link rules out deletion.
    if (dot != NodeMemo(c,"○",T.NodeKind.EMPTY,last_seen_step=dot.last_seen_step)
            or not 0 < (dot.last_seen_step or 0) < step or c[0] < fm.cols or not 0 <= c[1] < fm.rows
            or c in fm.visited_order or c in fm.exit_cells or c == fm.start_cell or key in fm.shops
            or T.cell_key(c) != key or any(shop.cell == c for shop in fm.shops.values())):
        return None
    x,y = (mv.player_xy[i] + (c[i]-pc[i])*mv.spacing_px for i in (0,1))
    return key if 100 <= x <= 1210 and 125 <= y <= 575 else None


def _absorb_map(st: RunState, mv: T.MapView, step: int) -> list[str]:
    notes: list[str] = []
    try:
        notes += _absorb_move_panel(st, mv)
    except Exception as e:                       # bookkeeping only
        notes.append(f"move panel absorb error: {type(e).__name__}: {e}")
    if st.floor is None:
        return notes
    fm = ensure_floor(st, st.floor, step)
    if mv.template and not fm.template:
        fm.template = mv.template
    if mv.floor_rows and not fm.rows:
        fm.rows = mv.floor_rows
    if mv.floor_cols and not fm.cols:
        fm.cols = mv.floor_cols
    route = _route()
    anchor = None
    if route is not None and not mv.marker_missing:
        try:
            anchor = route.anchor_view(mv, fm)
        except NotImplementedError:
            anchor = None
        except Exception as e:
            notes.append(f"anchor_view error: {type(e).__name__}: {e}")
    if anchor is None:
        if fm.player_cell is None and not fm.nodes and mv.player_xy is not None and not mv.marker_missing:
            # 'start' frame: the player cell is (0, 0) until a template / re-anchor fixes it (DESIGN §7.1)
            anchor = T.Anchor(player_cell=(0, 0), method="start", confidence=0.3)
        else:
            return notes
    frame_key = f"_floor_frame_{st.floor}"
    if anchor.method == "start":
        st.flags.setdefault(frame_key, "start")
    elif anchor.method == "template" and st.flags.get(frame_key) == "start":
        # a 're-anchor' is computed against the memory itself, i.e. it stays in the start frame: only the first
        # template frame moves the memory.
        notes += _rebase_start_frame(fm, mv, anchor, route, st)
        st.flags[frame_key] = anchor.method
    pc = anchor.player_cell
    if fm.player_cell != pc:
        if (st.floor == 7 and fm.player_cell is not None and mv.template == "黑潭十六格"
                and st.flags.get("wonderland_theme") == "全知者盲区"):
            # Even an identical icon can now be a different stage.
            for node in fm.nodes.values():
                if not node.visited and node.cell != pc:
                    node.detail = node.checked_label = None
            fm.scouted = False
            st.flags["scout_cov_f7"] = False
            st.flags["scout_runs_f7"] = 0
            notes.append("全知者盲区移动后重新侦察所有未经过节点")
        for nm in fm.nodes.values():
            nm.resident_seen_from = None
        notes.append(f"player cell {fm.player_cell}→{pc} ({anchor.method})")
    fm.player_cell = pc
    if mv.utopia_outline:
        x, y, radius = mv.utopia_outline
        fm.utopia_outline = (pc[0] + x, pc[1] + y, radius)
    # An older in-progress floor may lack the entrance. Its next observed player position is not that entrance.
    if fm.start_cell is None and not fm.visited_order and not any(n.visited for n in fm.nodes.values()):
        fm.start_cell = pc
    if anchor.rows and not fm.rows:
        fm.rows = anchor.rows
    if anchor.cols and not fm.cols:
        fm.cols = anchor.cols
    # nodes: floor grid first (lowest priority), then visible grid, then node list
    def put(cell: T.Cell, label: str, kind: T.NodeKind, badge: Optional[str] = None, weak: bool = False) -> None:
        k = T.cell_key(cell)
        nm = fm.nodes.get(k)
        if nm is None:
            fm.nodes[k] = NodeMemo(cell=cell, label=label, kind=kind, badge=badge, last_seen_step=step)
            return
        if weak and nm.kind not in (T.NodeKind.UNSEEN, T.NodeKind.EXIT_UNSEEN, T.NodeKind.BOSS_UNSEEN):
            nm.last_seen_step = step
            return
        if (mv.move_panel and nm.checked_label and not badge and kind == T.NodeKind.EMPTY
                and cell != pc and not nm.visited):
            # The movement drawer masks icons. Re-check on the first
            # unobstructed view instead of erasing a verified tile here.
            return
        if nm.checked_label and (label != nm.checked_label or badge or kind == T.NodeKind.PLAYER):
            nm.checked_label = None
        # run 30 F3: stale labels sat diagonally next to ★ too → the screen centre (Chebyshev ≤ 2) is trusted
        near = max(abs(cell[0] - pc[0]), abs(cell[1] - pc[1])) <= NODES_PERSIST_NEAR_RADIUS
        if kind != T.NodeKind.PLAYER and not _unread_downgrade(nm.kind, kind) \
                and not hold_content_downgrade(nm, label, kind, step, near=near):
            nm.label, nm.kind = label, kind
        if badge is not None:
            nm.badge = badge
        nm.last_seen_step = step
    for g, weak in ((mv.floor_grid, True), (mv.grid, False)):
        if g is None:
            continue
        for rel, label in g.cells.items():
            if label in ("·", ""):
                continue
            put(_add(pc, rel), label, T.node_kind(label), weak=weak)
        for a, b in g.edges:
            e = T.sorted_edge(_add(pc, a), _add(pc, b))
            if e not in fm.edges:
                fm.edges.append(e)
    for n in mv.nodes:
        put(_add(pc, n.rel), n.label, n.kind, n.badge, weak=(n.source == "floor"))
        if n.source == "view" and n.linked and not n.badge and n.kind not in (T.NodeKind.UNREAD, T.NodeKind.EMPTY):
            nm = fm.nodes.get(T.cell_key(_add(pc, n.rel)))
            if nm and nm.badge == "兽头" and tuple(nm.resident_seen_from or ()) != tuple(pc):
                nm.badge = None
    for ex in mv.exits:
        c = _add(pc, ex.rel)
        if c not in fm.exit_cells:
            fm.exit_cells.append(c)
    # the player's own cell is visited
    k = T.cell_key(pc)
    if k in fm.nodes:
        here = fm.nodes[k]
        here.visited = True
        # Once consumed, the same node may turn into an empty junction.
        # Remember a real sighting for the floor census, never a forecast.
        if T.KIND_INFO[here.kind].policy_key and here.kind not in (
                T.NodeKind.UNKNOWN_SECRET, T.NodeKind.UNKNOWN_OMINOUS, T.NodeKind.BOSS_UNSEEN):
            here.visited_as = here.kind.value
    stale = _stale_edge_dot(st, fm, mv, anchor, route, step)
    if stale:
        del fm.nodes[stale]
        notes.append(f"缩小后的整图和此前扫描吻合，移除版型外孤立的空格 {stale}")
    if (st.floor == 7 and mv.template in ("黑潭三角形", "黑潭三横道", "黑潭九宫格", "黑潭十六格", "黑潭横排六格") and route is not None
            and mv.template_me == fm.player_cell and route.full_visible_topology(mv)):
        cells = {_add(pc, rel) for rel in mv.grid.cells}
        links = {T.sorted_edge(_add(pc, a), _add(pc, b)) for a, b in mv.grid.edges}
        if cells == {n.cell for n in fm.nodes.values()} and links == set(fm.edges):
            fm.verified_cells, fm.verified_edges = sorted(cells), sorted(links)
            fm.topology_failures = 0
            st.flags["link_cov_f7"] = True
    if st.floor == 7 and st.flags.get("scout_cov_f7") is False and _pond_scout_complete(mv, fm, step):
        st.flags["scout_cov_f7"] = True
        notes.append("黑潭独立版型与同次侦察逐格吻合，已核对全部节点。")
    # the selected node panel belongs to the pending hop target when there is one
    if mv.selected is not None and st.pending is not None and st.pending.kind == "hop":
        cell = st.pending.data.get("cell") if isinstance(st.pending.data, dict) else None
        if cell is not None:
            c = tuple(cell)
            nm = fm.nodes.get(T.cell_key(c))
            if nm is not None:
                nm.detail = T.NodeDetail(label=nm.label, kind_text=mv.selected.kind_text, name=mv.selected.name,
                                         desc=mv.selected.desc, go_label=mv.selected.go_label,
                                         go_cost=mv.selected.go_cost, step_read=step,
                                         enemies=mv.stage_brief.enemies if mv.stage_brief else None,
                                         elites=mv.stage_brief.elites if mv.stage_brief else "")
            if mv.selected_utopia:                     # v10 UT-05: 「⚠这个节点在实托邦范围内」
                add_utopia_range(st, st.floor, [c])
    for d in mv.details:
        if d.rel is not None:
            nm = fm.nodes.get(T.cell_key(_add(pc, d.rel)))
            if nm is not None:
                d.step_read = d.step_read or step
                nm.detail = d
    notes += note_boss_name(st, fm)
    return notes


# ----------------------------------------------------------------------------------------------------------
# relic NAMES (LRG #38 / audit 2026-11-14 #2).  st.relics grew only from a 收藏品列表 page the pilot never opens, so
# holds() / 谒日之祈 / 锈蚀的铁锤 / 四叶草 / sandbox_count / has_beacon / the 回滚文明 give order never saw a collectible
# bought, looted or picked.  Names are added on: shop buy confirm (category relic), loot take, N选1 take (memo
# 'relics_gain', applied only when the tap was executed) and the 「获得收藏品: X」 page; removed on a sell confirm
# (memo 'relics_loss') and on a 失与得 / 回滚文明 give (the swap page's selected collectible, confirmed by the HUD
# 收藏品 count dropping).  The COUNT stays flags.relic_count_hud (the game's own number).
# ----------------------------------------------------------------------------------------------------------
RELIC_BOOKKEEPING = True                     # module switch


def _relic_key(name: str) -> str:
    import re as _re
    return _re.sub(r"[\s“”\"'「」·・]", "", str(name or ""))


def note_relic_gain(st: RunState, name: str, source: str = "") -> list[str]:
    n = str(name or "").strip()
    if not RELIC_BOOKKEEPING or not n or not _relic_key(n) or n == "发放加工品":
        return []
    if source == "memo" and _relic_key(n) == "血孩子":
        # A decision proposing a forbidden reward is not a receipt. Actual inventory observations remain authoritative.
        return []
    if n.endswith("-新典训"):
        st.flags["training_receipt"] = {"item": n, "floor": st.floor, "step": st.step}
    if any(_relic_key(r) == _relic_key(n) for r in st.relics or []):
        return []
    st.relics.append(n)
    return [f"relic +{n}" + (f" ({source})" if source else "")] + _note_next_op_relic(st, [n])


def reconcile_relic_panel(st: RunState, page: Page) -> list[str]:
    """Prune stale entries only after two complete, identical one-page audits."""
    if not st.flags.get("relic_audit_active") or not isinstance(page.payload, T.CollectiblesPage):
        return []
    n = st.flags.get("relic_count_hud")
    names = page.payload.relics
    # A panel containing more unique names than the last HUD count proves it stale.
    # Do not turn a visible subset into a new total. Wait for the next HUD reading.
    if (isinstance(n, int) and st.flags.get("relic_missing_check") == [st.floor, n, len(set(st.relics))]
            and getattr(page.hud, "relic_count", None) is None
            and len({_relic_key(name) for name in names}) > n
            and {_relic_key(name) for name in names} == {_relic_key(name) for name in st.relics}
            and all(name and "?" not in name and "？" not in name for name in names)):
        st.flags.pop("relic_count_hud", None)
        return [f"收藏品列表确认{len(set(names))}件已记名藏品，旧总数{n}失效"]
    prior = st.flags.pop("_full_relic_read", None)
    if (not isinstance(n, int) or not 0 < n <= 9 or len(names) != n
            or st.flags.get("relic_audit_at") != [st.floor, n]
            or not page.hud or page.hud.floor != st.floor or page.hud.relic_count not in (None, n)
            or not any(line.startswith(f"收藏品列表({n}个在画面上):") for line in page.info)
            or any(not name or "?" in name or "？" in name for name in names)
            or len({_relic_key(name) for name in names}) != n):
        return []
    sample = [st.floor, n, list(names)]
    if prior != sample:
        st.flags["_full_relic_read"] = sample
        return []
    observed = {_relic_key(name) for name in names}
    stale = [name for name in st.relics if _relic_key(name) not in observed]
    if not stale or not observed.issubset({_relic_key(name) for name in st.relics}):
        return []
    return [note for name in stale for note in note_relic_loss(st, name, "两次完整收藏品列表复核")]


def note_relic_loss(st: RunState, name: str, source: str = "") -> list[str]:
    k = _relic_key(name)
    if not RELIC_BOOKKEEPING or not k:
        return []
    for i, r in enumerate(st.relics or []):
        if _relic_key(r) == k:
            del st.relics[i]
            return [f"relic -{r}" + (f" ({source})" if source else "")]
    return []


def _absorb_item_popup(st: RunState, pp: Any) -> list[str]:
    """ark #57-5 / #59: the card of something just obtained (「⚠ 物品详情弹窗盖在页面上 / 盖在结算页上(刚获得的东西): X: …」)
    is a 「获得」 source: a collectible's name goes into st.relics (a part card — 装载 / 移动 text, or a part
    category — is left to the parts reads)."""
    if getattr(pp, "extra", "") == "inspection":
        return []
    text = str(getattr(pp, "text", "") or "")
    name = text.split(": ", 1)[0].split(":", 1)[0].strip()
    if not name or "装载" in text:
        return []
    try:
        from bfpilot.policy_loot import item_category
        if item_category(name) != "relic":
            return []
    except Exception:                            # noqa: BLE001 - no category → do not guess
        return []
    return note_relic_gain(st, name, "物品详情框")


_LG_SWAP_FLAG = "_lg_swap"
LG_SWAP_TTL = 8                              # steps a seen swap page waits for the HUD count to drop


def _track_loss_gain_give(st: RunState, page: Page, step: int) -> list[str]:
    """失与得 / 回滚文明 swap page (the user gives ONE collectible by hand, H-07): remember the selected collectible
    (else the planned flags.loss_gain_give) and the HUD count; when a later HUD shows the count one lower → removed."""
    if not RELIC_BOOKKEEPING:
        return []
    import re as _re
    line = next((ln for ln in page.info or [] if "失与得·交换页(收藏品)" in (ln or "")), None)
    if line is not None:
        sel = None
        for seg in line.split("|"):
            seg = seg.strip()
            if seg.startswith("已选中"):
                sel = _re.split(r"[:：]", seg[len("已选中"):], 1)[0].strip() or None
        prev = st.flags.get(_LG_SWAP_FLAG) if isinstance(st.flags.get(_LG_SWAP_FLAG), dict) else {}
        st.flags[_LG_SWAP_FLAG] = {"selected": sel or prev.get("selected"), "step": step,
                                   "count": prev.get("count", st.flags.get("relic_count_hud"))}
        return []
    rec = st.flags.get(_LG_SWAP_FLAG)
    if not isinstance(rec, dict):
        return []
    hud_n = getattr(page.hud, "relic_count", None) if page.hud is not None else None
    before = rec.get("count")
    # With a hidden count, a named replacement offer proves the exchange
    # happened. Opening an item or returning to the menu is insufficient.
    if (page.kind == PageKind.EVENT and isinstance(page.payload, T.EventPage)
            and page.payload.title == "回滚文明" and 0 < step - rec["step"] <= LG_SWAP_TTL
            and rec.get("selected") and len(page.payload.options) == 1
            and page.payload.options[0].title == "接过藏品"
            and "获得1件收藏品" in page.payload.options[0].effect):
        st.flags.pop(_LG_SWAP_FLAG, None)
        return note_relic_loss(st, rec["selected"], "失与得 已显示换得藏品")
    if isinstance(hud_n, int) and isinstance(before, int) and hud_n < before:
        st.flags.pop(_LG_SWAP_FLAG, None)
        give = rec.get("selected") or st.flags.get("loss_gain_give")
        return note_relic_loss(st, give, "失与得 交出") if give else []
    if step - int(rec.get("step") or step) > LG_SWAP_TTL:
        st.flags.pop(_LG_SWAP_FLAG, None)
    return []


PANEL_FRAME_SKIP = True                      # module switch (LRG #58)


def panel_shifted_frame(st: RunState, page: Page) -> bool:
    """A map frame whose HUD says 行动力 is hidden by a node panel, with no hop in flight (the hop's own panel is
    absorbed as before) and no move panel open.  policy_nodes (#55) closes the panel and reads again."""
    if not PANEL_FRAME_SKIP:
        return False
    hud = page.hud
    mv = page.payload
    if hud is None or hud.ap is not None or "被节点面板挡住" not in (hud.raw or ""):
        return False
    if getattr(mv, "move_panel", None) is not None:
        return False
    return st.pending is None or st.pending.kind != "hop"


BOSS_NAME_FROM_MEMORY = True                 # module switch (audit 2026-11-14 #3)


def note_boss_name(st: RunState, fm: Optional[FloorMemory]) -> list[str]:
    """flags.boss_f<n> (read by policy_nodes map_vars / hunt_tradeoff and policy_loot boss_name) was never written:
    take it from the BOSS node's panel / scout detail in floor memory (scout 「险路恶敌·铁腕迷思」 → 铁腕迷思)."""
    if not BOSS_NAME_FROM_MEMORY or fm is None:
        return []
    for nm in fm.nodes.values():
        if nm.kind != T.NodeKind.BOSS or nm.detail is None:
            continue
        name = (nm.detail.name or "").strip()
        if not name or name in ("?", "？", T.NodeKind.BOSS.value) or "未知" in name:
            continue
        key = f"boss_f{fm.floor}"
        if st.flags.get(key) != name:
            st.flags[key] = name
            return [f"boss of floor {fm.floor}: {name}"]
        return []
    return []


_UTOPIA_CLEARED_RE = __import__("re").compile(r"消除了?本?区域的?实托邦影响")

# 本次探索结算页 「结局=X」: the ending's in-game NAME → ending id.  Only names confirmed on a real summary page:
# run 25 (2026-11-13, raw 0605, target ending I) 「结局=强制重启」.  Other endings' names are not known yet → kept as read.
ENDING_NAME_TO_ID = {"强制重启": "I"}
RUN_LOST_NAMES = ("信息丢失",)


# VOD-PD-ECO-01 (幻术杯 皮丶蛋丶丶 BV1BHWa6DEoq: 恋心草农场 only while the battles are perfect): every battle's leaks.
# The battle result page opens a check with the pre-battle 目标生命 / 护盾 (the map HUD is not read inside a battle, so
# st.life still holds the value from before it); the first HUD after it resolves the check — any loss of 目标生命 or
# 护盾 = leaked (a loss also counts the extra 恋心草 damage, so it is ≥ the real leak count).  A failed battle is
# imperfect at once; the recorder's 漏怪 count (context_json.finish) overrides the life-based value for the same battle.
# Flags: battle_leak_check (open check), last_battle_leaks (int | None), last_battle_perfect (True / False / None =
# not known yet), perfect_streak (perfect battles in a row), last_battle_leak (the record).  `pilot.py state set
# flags.last_battle_perfect=true` works as the user's own answer.
LEAK_CHECK_FLAG = "battle_leak_check"


def open_battle_leak_check(st: RunState, tp: Any, step: int) -> None:
    n = int(st.counters.get("battles_done", 0) or 0)
    st.flags[LEAK_CHECK_FLAG] = {"battle": n, "step": step, "stage": getattr(tp, "stage", None), "floor": st.floor,
                                 "life": st.life, "shield": int(st.shield or 0)}
    st.flags["last_battle_perfect"] = None                     # not known until the next HUD / the recorder
    stash = st.flags.pop("pending_recorder_leaks", None)
    if getattr(tp, "success", None) is False:
        note_battle_outcome(st, None, failed=True, source="作战失败", stage=getattr(tp, "stage", None))
    elif isinstance(stash, dict) and isinstance(stash.get("leaks"), int) and (
            not stash.get("stage") or not getattr(tp, "stage", None) or stash.get("stage") == tp.stage):
        note_battle_outcome(st, stash["leaks"], source="录像漏怪数", stage=getattr(tp, "stage", None))


def note_battle_outcome(st: RunState, leaks: Optional[int], failed: bool = False, source: str = "",
                        stage: Optional[str] = None) -> None:
    """Record the last battle's leaks: perfect = not failed and 0 leaks; unknown leaks → perfect None (streak 0)."""
    n = int(st.counters.get("battles_done", 0) or 0)
    rec = st.flags.get("last_battle_leak")
    prev = int(rec.get("streak_before", 0) or 0) if isinstance(rec, dict) and rec.get("battle") == n \
        else int(st.flags.get("perfect_streak", 0) or 0)
    if stage is None:
        chk = st.flags.get(LEAK_CHECK_FLAG)
        stage = chk.get("stage") if isinstance(chk, dict) else None
    perfect: Optional[bool] = False if failed else (None if leaks is None else int(leaks) == 0)
    st.flags["last_battle_leaks"] = None if leaks is None else int(leaks)
    st.flags["last_battle_perfect"] = perfect
    st.flags["perfect_streak"] = prev + 1 if perfect else 0
    st.flags["last_battle_leak"] = {"battle": n, "stage": stage, "leaks": st.flags["last_battle_leaks"],
                                    "perfect": perfect, "failed": bool(failed), "source": source,
                                    "streak_before": prev}
    st.flags.pop(LEAK_CHECK_FLAG, None)


def note_recorder_leaks(st: RunState, leaks: Optional[int], stage: Optional[str]) -> str:
    """The recorder's 漏怪 count for the battle that just ended (context_json.finish).  It closes the open check or
    overrides the life-based record of the same stage; when the result page has not been absorbed yet it waits in
    flags.pending_recorder_leaks for open_battle_leak_check.  Returns a note ('' = nothing done)."""
    if not isinstance(leaks, int) or isinstance(leaks, bool) or leaks < 0:
        return ""
    rec = st.flags.get("last_battle_leak")
    if not isinstance(st.flags.get(LEAK_CHECK_FLAG), dict) and isinstance(rec, dict) and stage \
            and rec.get("stage") == stage and rec.get("source") == RESULT_PERFECT_SOURCE and leaks > 0:
        # ark #57: the result page said 完美的战术 for this battle — the game's own verdict stays
        return f"battle leaks (recorder): {leaks} ignored — 结算页写着 完美的战术"
    if isinstance(st.flags.get(LEAK_CHECK_FLAG), dict) or (
            isinstance(rec, dict) and stage and rec.get("stage") == stage and not rec.get("failed")):
        note_battle_outcome(st, leaks, source="录像漏怪数", stage=stage)
        return f"battle leaks (recorder): {leaks}"
    st.flags["pending_recorder_leaks"] = {"leaks": leaks, "stage": stage}
    return ""


def resolve_battle_leak_check(st: RunState, hud: Any) -> list[str]:
    chk = st.flags.get(LEAK_CHECK_FLAG)
    if not isinstance(chk, dict) or hud.life is None:
        return []
    life0 = chk.get("life")
    if not isinstance(life0, int):
        note_battle_outcome(st, None, source="战前生命未知")
        return ["battle leaks unknown (no pre-battle life)"]
    lost = max(0, life0 - int(hud.life))
    sh0 = int(chk.get("shield") or 0)
    if hud.shield is not None:
        lost += max(0, sh0 - int(hud.shield))
    note_battle_outcome(st, lost, source=f"生命 {life0}→{hud.life}" + (f" 护盾 {sh0}→{hud.shield}"
                                                                   if hud.shield is not None else ""))
    return [f"battle leaks: lost {lost} (perfect={lost == 0}, streak {st.flags.get('perfect_streak')})"]


# ark #57 (2026-11-14): the battle result page prints 「结算数值: 目标生命8/8 护盾4 本次作战生命变化0 | 完美的战术」
# (parse.parse_result_numbers → TrivialPage.result_*).  「完美的战术」 = the game's own verdict: perfect, also over a
# recorder count for the same battle.  生命变化 0 / -N closes the open check (+ any 护盾 loss against the pre-battle
# shield when the page reads the shield; 0 with an unread shield and a pre-battle shield >0 stays open — a shield may
# have taken the leak).  '?' / a positive change → the check stays open for the HUD diff (resolve_battle_leak_check).
# Life / shield are taken from the page when readable (never from a '?' value; 「目标生命?/10」 gives the cap only).
RESULT_PERFECT_SOURCE = "结算页 完美的战术"


def result_page_leaks(chk: Optional[dict], tp: Any) -> tuple[Optional[int], str]:
    """(leaks | None, source) from the 「结算数值」 line; None = not decidable from the page (HUD diff)."""
    if getattr(tp, "result_perfect", False):
        return 0, RESULT_PERFECT_SOURCE
    ch = getattr(tp, "result_life_change", None)
    if not isinstance(ch, int) or isinstance(ch, bool) or ch > 0:
        return None, ""
    sh0 = int(chk.get("shield") or 0) if isinstance(chk, dict) else 0
    sh1 = getattr(tp, "result_shield", None)
    if isinstance(sh1, int):
        shield_lost = max(0, sh0 - sh1)
    elif sh0 > 0 and ch == 0:
        return None, ""
    else:
        shield_lost = 0
    return -ch + shield_lost, f"结算页 生命变化{ch}" + (f" 护盾 {sh0}→{sh1}" if isinstance(sh1, int) and sh0 else "")


def absorb_result_numbers(st: RunState, tp: Any, step: int) -> list[str]:
    """ark #57 「结算数值」 on a 作战结算 page (after open_battle_leak_check): leaks of this battle + life / shield."""
    if not getattr(tp, "result_line", ""):
        return []
    notes: list[str] = []
    chk = st.flags.get(LEAK_CHECK_FLAG)
    leaks, src = result_page_leaks(chk if isinstance(chk, dict) else None, tp)
    if leaks is not None:
        rec = st.flags.get("last_battle_leak")
        n = int(st.counters.get("battles_done", 0) or 0)
        this = rec if isinstance(rec, dict) and rec.get("battle") == n else None
        if isinstance(chk, dict):
            note_battle_outcome(st, leaks, source=src, stage=chk.get("stage"))
        elif src == RESULT_PERFECT_SOURCE and this is not None and not this.get("failed") \
                and this.get("perfect") is not True:
            note_battle_outcome(st, 0, source=src, stage=this.get("stage"))     # the game's verdict wins
        else:
            leaks = None
        if leaks is not None:
            notes.append(f"battle leaks ({src}): {leaks} (perfect={leaks == 0}, "
                         f"streak {st.flags.get('perfect_streak')})")
    life, cap, sh = (getattr(tp, "result_life", None), getattr(tp, "result_life_max", None),
                     getattr(tp, "result_shield", None))
    if isinstance(life, int):
        if st.life != life or st.life_stale:
            notes.append(f"life {st.life}→{life} (结算页)")
        st.life = life
        st.life_seen_step = step
        st.life_stale = False
    if isinstance(cap, int) and cap > 0:
        st.life_max = cap
    if isinstance(sh, int):
        st.shield = sh
    return notes


def _absorb_trivial(st: RunState, tp: T.TrivialPage, page: Page, step: int) -> list[str]:
    notes: list[str] = []
    sig = page.signature or f"{tp.kind.value}|{tp.text}"
    receipt = st.flags.pop("_event_relic_pending", None)
    if (receipt and tp.kind == TrivialKind.EVENT_RESULT and receipt["floor"] == st.floor
            and 0 < step - receipt["step"] <= 3
            and tp.text.split("|", 1)[0].strip() == "事件引子/结果页: " + receipt["event"]):
        notes += note_relic_gain(st, receipt["name"], "memo")
    if tp.kind == TrivialKind.BATTLE_RESULT:
        if st.flags.get("_last_battle_sig") != sig or st.last_page_kind != PageKind.TRIVIAL.value:
            st.flags["_last_battle_sig"] = sig
            st.battles.append({"floor": st.floor, "stage": tp.stage, "success": tp.success,
                               "rewards": tp.rewards, "step": step})
            # cross-area RN-C6-3 (route_nodes chunk 6): 「消除了本区域的实托邦影响」 on the result page
            hit = next((ln for ln in (page.info or []) if _UTOPIA_CLEARED_RE.search(ln or "")), None)
            if hit:
                st.battles[-1]["text"] = hit
                if st.floor is not None:
                    st.flags[f"utopia_cleared_f{st.floor}"] = True
                    notes.append(f"utopia cleared on floor {st.floor}")
            st.counters["battles_done"] = st.counters.get("battles_done", 0) + 1
            fm = cur_floor(st)
            if fm is not None:
                fm.battles_done += 1
            open_battle_leak_check(st, tp, step)               # VOD-PD-ECO-01: pre-battle life → leak check
            st.life_stale = True
            # user 2026-11-13 「现在的机械师是临时的，只能用一次」: one-battle operators (hired / the temporary support
            # 机械师) who stood in THIS battle's formation are used up; one the user took out stays (emergency_ops)
            from bfpilot import emergency_ops as _EM
            gone = _EM.spend_after_battle(st, step)
            if gone:
                notes.append("hired operators left after the battle: " + ",".join(gone))
            notes.append(f"battle result {tp.stage} success={tp.success}; life is stale until re-read")
            notes += absorb_result_numbers(st, tp, step)       # ark #57 「结算数值」: leaks + life / shield
        elif tp.result_line:
            notes += absorb_result_numbers(st, tp, step)       # the same result page again (a better reading)
    elif tp.kind == TrivialKind.RUN_SUMMARY:
        if not st.ended:
            notes.append("run summary: run ended")
        st.ended = True
        import re
        m = re.search(r"结局=([^\s|,，)(（]+)", tp.text or "")
        if m:
            name = m.group(1)
            # user 2026-11-13 (run 25): 「强制重启」 is the NAME of ending I on the summary page, not a failure.  Only the
            # known names are mapped (ENDING_NAME_TO_ID); 信息丢失 = the run was lost; anything else stays as read
            st.flags["ending_reached_name"] = name
            st.flags["ending_reached"] = ENDING_NAME_TO_ID.get(name, name)
            if name in ENDING_NAME_TO_ID:
                st.flags["run_failed"] = False
            elif name in RUN_LOST_NAMES:
                st.flags["run_failed"] = True
    elif tp.kind == TrivialKind.ANIMATION and tp.obtained:
        notes += absorb_recruit_splash(st, tp.obtained, step)
    elif tp.kind == TrivialKind.OBTAINED and tp.obtained and (tp.text or "").startswith("获得收藏品"):
        notes += note_relic_gain(st, tp.obtained, "获得收藏品")   # audit #2
    elif tp.kind == TrivialKind.JOINED and tp.obtained:
        name = tp.obtained.replace("加入了队伍", "").strip()
        if name:
            # 「X 加入了队伍(应急雇佣: 协助一场作战后离开)」: a hire made outside the pilot still counts as hired
            # (R-SH-30: leaves after one battle; never planned as a formal member).  Integration fix 2026-11-10.
            # 2026-11-13: any 「应急…」 join (应急雇佣 / 应急干员) is a one-battle operator (user 16:30)
            if not _na_squad_emergency_join(st, name, step, notes):
                _ensure_op(st, name, step, source="joined", hired="应急" in (tp.text or ""))
    return notes


RECRUIT_SPLASH_CONFIRMS = True               # module switch (LRG #95)


def _op_base(name: str) -> str:
    n = (name or "").strip()
    for suf in ("(临时)", "(进阶)", "（临时）", "（进阶）"):
        n = n.replace(suf, "")
    return n.strip()


def absorb_recruit_splash(st: RunState, shown: str, step: int) -> list[str]:
    """LIVE_RUN_GAPS #95 (run 25 F3, raw 0301–0304): 「确认招募 乌啾」 came back guard_fail although the recruit went
    through; the splash 「干员招募展示页(…): 乌啾」 followed, the pending recruit expired and the run STOPPED.  The splash
    (or 「干员登场动画: X」) naming the pending recruit's operator = the recruit happened: add / promote the operator
    the way policy_ops.decide_recruit's confirm memo does and clear the pending flow."""
    p = st.pending
    if not RECRUIT_SPLASH_CONFIRMS or p is None or p.kind != "recruit" or not p.target:
        return []
    data = p.data if isinstance(p.data, dict) else {}
    if not data.get("picked"):
        return []
    a, b = _op_base(shown), _op_base(p.target)
    if not a or not b or not (a == b or (min(len(a), len(b)) >= 2 and (a in b or b in a))):
        return []
    name = b
    if data.get("promotion"):
        for o in st.squad:
            if _op_base(o.name) == name:
                o.promoted = True
                break
        else:
            _ensure_op(st, name, step, source=data.get("source") or "recruit")
            st.squad[-1].promoted = True
    else:
        known = any(_op_base(o.name) == name for o in st.squad)
        _ensure_op(st, name, step, temp=bool(data.get("temp")),
                   source="initial" if data.get("initial") else (data.get("source") or "recruit"))
        if not known and (data.get("promoted") or data.get("direct")):
            for o in st.squad:
                if _op_base(o.name) == name:
                    o.promoted = True
        try:
            from bfpilot.policy_ops import H12_FALLBACK
            for o in st.squad:
                if _op_base(o.name) == name and not o.skill and H12_FALLBACK.get(name):
                    o.skill = H12_FALLBACK.get(name)
        except Exception:                        # noqa: BLE001 - the skill note is optional bookkeeping
            pass
    if st.flags.get("pending_next_op_relic"):
        st.flags["pending_next_op_relic"] = None
    st.pending = None
    return [f"recruit confirmed by the splash page: {name} (LRG #95; pending recruit cleared)"]


# 生命游戏 panel 「已选节点: 鳍 — … | 可升级: … / 未解锁(…) / 已升级」 (ark info_rogue_lifegame; postrun.parse_lifegame)
_LG_PANEL = "已选节点: "


def _absorb_lifegame(st: RunState, page: Page) -> list[str]:
    """Account facts for the squad selection (SEL-02): flags.lifegame_nodes[name] = True (lit) / False (buyable or
    locked).  A node shown without 可升级 / 未解锁 is lit (or maxed), the same reading as postrun.lg_absorb."""
    for ln in page.info or []:
        if not ln.startswith(_LG_PANEL):
            continue
        segs = [x.strip() for x in ln[len(_LG_PANEL):].split(" | ")]
        name = segs[0].partition(" — ")[0].strip()
        if not name or name == "?":
            return []
        lit = not any(x.startswith("可升级") or x.startswith("未解锁") for x in segs[1:])
        nodes = st.flags.get("lifegame_nodes")
        nodes = dict(nodes) if isinstance(nodes, dict) else {}
        if nodes.get(name) is True and not lit:
            return []                     # a lit node never goes back (a stale panel / OCR slip)
        if nodes.get(name) != lit:
            nodes[name] = lit
            st.flags["lifegame_nodes"] = nodes
            return [f"生命游戏 {name}: {'已点' if lit else '未点'}"]
        return []
    return []


MOSS = "枯苔藓球"


def _absorb_moss_start(st: RunState, box: T.PartsBoxPage, complete: bool) -> list[str]:
    """CC-MB-03: 多边贸易 at its first floor-1 parts-box read: 3 枯苔藓球 = the 鳔 band (starts_with_moss)."""
    if st.flags.get("starts_with_moss") is not None or st.floor != 1:
        return []
    moss = sum(1 for s in box.slots if MOSS in (s.name or ""))
    fm = cur_floor(st)
    # An unfinished F1 run may resume without the squad-selection screen. Accept
    # the fully visible starter loadout only at the untouched starting node.
    if (not st.squad_name and fm and fm.start_cell is not None and fm.start_cell == fm.player_cell
            and not (fm.visited_order or fm.shops or fm.battles_done or fm.events_done or st.flags.get("_last_go"))
            and st.ap == fm.ap_start and st.ap is not None and box.cap == 14 and box.count == len(box.slots) == 5
            and moss == 3 and sum(s.name == "种子" for s in box.slots) == 2
            and st.flags.get("lifegame_fin") is not False):
        st.squad_name = "多边贸易分队"
        st.flags["lifegame_fin"] = True
        st.flags["squad_identity_evidence"] = "一层起点未移动，14格箱完整识别到初始3个枯苔藓球和2个种子"
    if "多边贸易" not in (st.squad_name or ""):
        return []
    shopped = bool(fm is not None and fm.shops)
    if moss >= 3:
        st.flags["starts_with_moss"] = True
        return ["多边贸易: 开局零件箱有 3 个枯苔藓球 → starts_with_moss (鳔)"]
    if complete and moss == 0 and not shopped:
        st.flags["starts_with_moss"] = False
        return ["多边贸易: 开局零件箱没有枯苔藓球 → 没有鳔"]
    return []


def _box_read(st: RunState, box: T.PartsBoxPage, step: int) -> tuple[list[PartEntry], bool]:
    """Only observations from this uninterrupted scan can prove the HUD count."""
    prev = st.flags.pop("_box_scan", None) or {}
    key = [st.floor, box.count, box.cap]
    unsure = st.flags.get(INV.UNSURE)
    changed = unsure.get("step") if isinstance(unsure, dict) else None
    old = st.parts or []
    prior = []
    if (prev.get("key") == key and prev.get("step") == step - 1 and prev.get("unsure") == changed):
        # Fresh entries always precede stale ledger entries. Check the saved
        # prefix as well as the step, so a ledger edit cannot fill a gap.
        entries = old[:len(prev["names"])]
        if [p.name for p in entries] == prev["names"]:
            prior = entries
    known = Counter(p.name for p in old)
    current = Counter(s.name for s in box.slots)
    # The box doesn't show durability. Keep a uniquely attributable reading
    # from the movement panel, never assign it to an arbitrary duplicate.
    uses = {p.name: p.uses_left for p in old if known[p.name] == current[p.name] == 1}
    seen = [PartEntry(name=s.name, value=s.value, seen_step=step, uses_left=uses.get(s.name))
            for s in box.slots]
    positions = [s.xy for s in box.slots if s.xy and s.xy != (0, 0)]
    valid = (type(box.count) is int and box.count >= 0 and len(seen) <= box.count
             and len(positions) == len(set(positions))
             and all((p.name or "").strip() not in ("", "?", "？", "未知", INV.UNKNOWN_PART)
                     for p in seen))
    # Some frames always show the swipe hint, even with five of five items
    # visible. A full page stands on its own, including an explicitly empty box.
    if valid and len(seen) == box.count:
        st.flags["_box_scan"] = dict(key=key, step=step, names=[p.name for p in seen])
        return seen, True

    # Adjacent views overlap. For a repeated name only the largest group
    # simultaneously visible on one page is proved. Keep that group intact.
    earlier = Counter(p.name for p in prior)
    merged = ([p for p in seen if current[p.name] >= earlier[p.name]]
              + [p for p in prior if current[p.name] < earlier[p.name]])
    if valid and seen and len(merged) <= box.count:
        # A cropped name on one swipe may be the same item on the next.
        ambiguous = any(a != b and INV.same_name(a, b) for a in current for b in earlier)
        if not ambiguous:
            complete = len(merged) == box.count
            st.flags["_box_scan"] = dict(key=key, step=step, names=[p.name for p in merged],
                                         unsure=None if complete else changed)
            if complete:
                return merged, True
    # Older ledger entries can still help a later inspection, but never close
    # a gap or clear inv_unsure without fresh evidence.
    names = {p.name for p in merged}
    return merged + [p for p in old if p.name not in names], False


def _absorb_box(st: RunState, box: T.PartsBoxPage, step: int) -> list[str]:
    notes = []
    if box.count is not None:
        st.box_count = box.count
    if box.cap is not None:
        st.box_cap = box.cap
    st.parts, complete = _box_read(st, box, step)
    st.flags["parts_partial"] = not complete
    notes += INV.box_read_done(st, complete)
    if complete and len(box.slots) != len(st.parts):
        box = dataclasses.replace(box, slots=[T.PartSlot(p.name, p.value) for p in st.parts])
    notes += _absorb_moss_start(st, box, complete)
    notes.append(f"parts box {box.count}/{box.cap}{' (partial)' if not complete else ''}")
    return notes


def _map_after_shop(st: RunState, step: int, player_cell: Optional[T.Cell]) -> list[str]:
    """First map frame after a shop: the leave is confirmed (shop_memory.leave), and the parts ledger is checked
    against this frame's HUD 零件箱 (unknown seed results / a count mismatch → the box is read before planning)."""
    if SM.here(st) is None and not isinstance((st.flags or {}).get(SM.SHOP_HERE), dict):
        return []
    notes = SM.leave(st, step, player_cell=player_cell)
    notes += INV.check_count(st, step, "离店后")
    return notes


def _absorb_shop(st: RunState, shop: T.ShopPage, step: int) -> list[str]:
    notes = []
    if shop.ingots is not None:
        st.ingots = shop.ingots
    fm = cur_floor(st)
    if fm is None:
        return notes
    if SM.SHOP_MEMORY_ON:
        # live 2026-11-27: the node is the executed hop's target cell (not the last map frame's player cell, which is
        # where the walk started), and every page until the next map frame is the same visit (the seed animation
        # between two shop frames counted a phantom 「visit 2」)
        if SM.here(st) is None:
            h0 = (st.flags or {}).get(SM.SHOP_HERE)
            if isinstance(h0, dict):                  # a stale visit from another floor
                notes += SM.leave(st, step, reason="换层")
            notes += SM.enter(st, shop, step)
            h = SM.here(st) or {}
            notes += INV.entry_gift(st, h.get("box_before"), step, multitrade="多边贸易" in (st.squad_name or ""))
        memo = SM.memo_here(st)
        if memo is None:
            return notes
        if shop.tab == "buy":
            SM.observe_family(memo, shop)
            # what is still for sale (sold-out slots stay sold out on a re-entry: step 1666 showed 1652's shelf); the
            # leave collapses ShopMemo.shelves to this, so a revisit is never valued on items already bought out
            avail = [i.name for i in shop.items if not i.sell and i.status != "sold_out"] + list(shop.next_row or [])
            h = SM.here(st)
            if h is not None:
                h["stock"] = avail
                h["restock_prices"] = {i.name: i.price for i in shop.items if not i.sell and i.status == "ok"
                                       and i.name in (SM.AP_RESTOCK | SM.LATE_MOVERS) and isinstance(i.price, int) and i.price > 0}
                if st.box_cap is not None and st.box_count is not None:
                    h["shop_free"] = st.box_cap - st.box_count
            if shop.items and (not memo.shelves or memo.shelves[-1] != avail):
                memo.shelves.append(avail)
        return notes
    key = T.cell_key(fm.player_cell) if fm.player_cell is not None else f"step{step}"
    memo = fm.shops.get(key)
    if memo is None:
        memo = ShopMemo(kind=shop.kind, cell=fm.player_cell)
        fm.shops[key] = memo
    # back from the shop's own bank (前瞻性投资 page / its confirm, bfpilot.bank) is the same visit, not a re-entry
    if st.last_page_kind not in (PageKind.SHOP.value, PageKind.SHOP_CONFIRM.value, PageKind.INVESTMENT.value,
                                 PageKind.INVESTMENT_CONFIRM.value):
        memo.visits += 1
        notes.append(f"shop {shop.name} visit {memo.visits}")
    names = [i.name for i in shop.items if not i.sell]
    if names and (not memo.shelves or memo.shelves[-1] != names) and shop.tab == "buy":
        memo.shelves.append(names)
    return notes


FORMAL_SOURCES = ("recruit", "initial", "special", "forward", "event", "hire_formal")


# 团结阵线 (幻术杯 钠镓 BV1CgW86nE7x 15:40 「流明、维娜·维多利亚等 3 名应急干员加入了队伍」, 40:11 「维娜·维多利亚 / 逻各斯已离队」,
# 48:23 「凯尔希已离队」): the 棋盒 hands out 3 one-battle 应急干员 in every new area.  Before: the toast became ONE squad
# entry named 「3名应急干员」 (or 「流明、维娜·维多利亚等3名应急干员」), and the operators themselves first showed up on the
# formation page as source 'formation' = formal members (policy_ops._temporary / policy_loot.temporary_op only know
# hired / support_temp / emergency entries) until the 「应急干员X将在本次战斗后离开」 dialog marked them.  Now the named
# ones are 应急 entries at once (hired, source emergency) and the unnamed rest are taken from the next formation's
# not-yet-known members (flags.squad_emergency_pending, same floor).
NA_SQUAD_EMERG_ON = True        # test switch: 团结阵线 「N名应急干员加入了队伍」 → 应急 entries, never formal recruits
_NA_EMERG_JOIN_RE = re.compile(r"^(.*?)(?:等)?\s*(\d*)\s*名应急干员$")


def _na_squad_emergency_join(st: RunState, text: str, step: int, notes: list) -> bool:
    """The JOINED toast is a 「…N名应急干员」 batch → 应急 entries / pending count; False = not such a toast."""
    if not NA_SQUAD_EMERG_ON:
        return False
    m = _NA_EMERG_JOIN_RE.match((text or "").strip())
    if not m:
        return False
    head = m.group(1).strip().rstrip("等").strip()
    names = [x.strip() for x in re.split(r"[、,，/]", head) if x.strip()]
    for n in names:
        _ensure_op(st, n, step, source="emergency", hired=True)
    total = int(m.group(2)) if m.group(2) else None
    rest = max(0, total - len(names)) if total is not None else 0
    st.flags["squad_emergency_pending"] = {"n": rest, "floor": st.floor, "step": step} if rest else None
    notes.append(f"应急干员加入(不算正式招募): {'、'.join(names) or '名字没读到'}"
                 + (f"，另有 {rest} 名等编队页认" if rest else ""))
    return True


def _na_squad_emergency_member(st: RunState, m: Any, step: int) -> bool:
    """A formation member not known yet while flags.squad_emergency_pending counts unnamed 应急干员 → one of them."""
    if not NA_SQUAD_EMERG_ON:
        return False
    pend = (st.flags or {}).get("squad_emergency_pending")
    if not isinstance(pend, dict) or int(pend.get("n") or 0) <= 0:
        return False
    if pend.get("floor") is not None and st.floor is not None and pend.get("floor") != st.floor:
        st.flags["squad_emergency_pending"] = None      # another floor: that batch is gone
        return False
    name = (getattr(m, "name", "") or "").strip()
    if name.endswith("(临时)"):
        name = name[:-4]
    if not name or any(o.name == name for o in st.squad):
        return False
    _ensure_op(st, name, step, level=getattr(m, "level", None), source="emergency", hired=True)
    left = int(pend.get("n") or 0) - 1
    st.flags["squad_emergency_pending"] = {**pend, "n": left} if left > 0 else None
    return True


def _na_hope_misread(st: RunState, pl: Any) -> bool:
    """BUG-NA-02 (policy_ops.NA_BUG02_ON): the recruit page's 希望上限 reads below the known one → do not take it."""
    try:
        from bfpilot import policy_ops as _O
        if not _O.NA_BUG02_ON:
            return False
    except Exception:                                  # noqa: BLE001
        return False
    return pl.hope_max is not None and st.hope_max is not None and st.hope is not None and pl.hope_max < st.hope_max


def _fd01_hope_preview(st: RunState, pl: Any) -> bool:
    """GAP-FD-01 (policy_ops.GAP_FD01_ON): with a card selected the page's 希望 is the after-recruit preview (page + that
    card's hope == the known hope) → do not store it."""
    try:
        from bfpilot import policy_ops as _O
        return _O.recruit_preview_hope(pl.hope, st.hope, pl.cards, getattr(pl, "detail_name", None)) is not None
    except Exception:                                  # noqa: BLE001
        return False


def _ensure_op(st: RunState, name: str, step: int, *, temp: bool = False, level: Optional[int] = None,
               source: str = "", hired: bool = False) -> None:
    name = (name or "").strip()
    if name.endswith("(临时)"):
        name, temp = name[:-4], True
    if not name:
        return
    if source in ("support_temp", "emergency") and name in ((st.flags or {}).get("single_use_spent") or []):
        return                  # user 2026-11-13: a used-up one-battle operator is never added back (emergency_ops)
    for o in st.squad:
        if o.name == name:
            if level is not None:
                o.level = level
            if hired:
                o.hired = True
            if source == "emergency":
                o.temp, o.source = True, "emergency"              # the leave dialog names him: 应急 wins over support_temp
            elif source == "support_temp" and (o.source or "") not in FORMAL_SOURCES + ("emergency",):
                o.temp, o.source = True, "support_temp"          # a stale formation entry of the temporary 机械师
            elif source in FORMAL_SOURCES and (o.source or "") == "support_temp" and not temp:
                o.temp, o.source, o.promoted = False, source, None   # formal recruit replaces the temporary one
            return
    st.squad.append(OperatorEntry(name=name, temp=temp or hired, level=level, source=source, joined_step=step,
                                  hired=hired))


# ----------------------------------------------------------------------------------------------------------
# scout / mapscan absorption
# ----------------------------------------------------------------------------------------------------------
def _unread_downgrade(old: T.NodeKind, new: T.NodeKind) -> bool:
    """run 25 F5 (2026-11-13 22:20): ark sometimes reads a known cell as 「未知节点」 (label unreadable); writing that
    over 未知的诡秘 / ○ made the route flip every scan (鸣笛 ↔ 徒步 loop, AP stuck at 4).  Never downgrade."""
    return new == T.NodeKind.UNREAD and old not in (T.NodeKind.UNREAD, T.NodeKind.UNSEEN, T.NodeKind.EXIT_UNSEEN,
                                                     T.NodeKind.BOSS_UNSEEN)


CONTENT_DOWNGRADE_TWO_READS = True           # module switch (LRG #92)
NODES_PERSIST_ON = True                      # test switch: run 29 F3 — unvisited content nodes never become ○
NODES_PERSIST_NEAR_OK = True                 # test switch: run 30 F3 — …except next to ★ (two reads still needed)
NODES_PERSIST_NEAR_RADIUS = 2               # Chebyshev cells around ★ (screen centre; ark #65 fixed the edges)
FORMATION_TAIL_MERGE_ON = True               # test switch: run 30 F2 — 「安洁莉娜」 on the formation = 予愿安洁莉娜
LIFE_ZERO_GUARD_ON = True                    # test switch: run 30 F3 — a HUD life 0 outside a battle is a misread


def _formation_tail_of_member(st: RunState, fp: Any, name: Optional[str]) -> bool:
    """True when `name` (a formation card) is the tail of a longer squad member's name and that member is not on the
    page under the full name (OCR dropped the prefix).  An exact squad member is never merged."""
    n = (name or "").strip().removesuffix("(临时)")
    if len(n) < 2 or any(o.name == n for o in st.squad or []):
        return False
    page_names = {(x.name or "").strip().removesuffix("(临时)") for x in getattr(fp, "members", None) or []}
    for o in st.squad or []:
        if len(o.name) > len(n) and o.name.endswith(n) and o.name not in page_names:
            return True
    return False
_NOT_CONTENT = (T.NodeKind.EMPTY, T.NodeKind.UNREAD, T.NodeKind.UNSEEN, T.NodeKind.EXIT_UNSEEN, T.NodeKind.BOSS_UNSEEN,
                T.NodeKind.PLAYER)


def hold_content_downgrade(nm: NodeMemo, label: str, kind: T.NodeKind, step: int, near: bool = False) -> bool:
    """LIVE_RUN_GAPS #92 (run 25 F2, raw 0085–0087): one frame 2 s after `scout` read 作战[↑1] as ○ and the plan walked
    through that battle (game: 无法抵达 → STOP).  A content node (作战 / 紧急 / 事件 / 商店 / 未知 …, not visited)
    becomes ○ only when a second read on a LATER step agrees; until then the memory keeps the content label and the
    pending ○ (route.build_graph keeps it too).  Any other read clears the pending downgrade.  True = keep the old label."""
    if not CONTENT_DOWNGRADE_TWO_READS:
        return False
    if kind != T.NodeKind.EMPTY or nm.kind in _NOT_CONTENT or nm.visited:
        if kind != T.NodeKind.EMPTY and nm.pending_downgrade is not None:
            nm.pending_downgrade = nm.pending_downgrade_step = None
        return False
    if NODES_PERSIST_ON and not (NODES_PERSIST_NEAR_OK and near):
        # run 29 F3 (2026-11-14, user 「你这次为什么没去误入奇境」): after the 被歌颂的影子 event two later reads both
        # showed the map's left column as ○ → 误入奇境(0,2) / 曲折密道(0,3) / 狭路相逢(0,4) left the memory and the plan.
        # A node does not vanish unless it was visited → an unvisited content node keeps its label.
        # run 30 F3: the opposite case — a stale 不期而遇 right next to ★ (screen: ○) was kept and the hop had no tap
        # point → a cell adjacent to the player (centre of the screen, not an edge) goes back to the two-read rule.
        nm.pending_downgrade, nm.pending_downgrade_step = label, step
        return True
    if nm.pending_downgrade == label and nm.pending_downgrade_step is not None and nm.pending_downgrade_step < step:
        nm.pending_downgrade = nm.pending_downgrade_step = None
        return False                                    # the second read agrees: downgrade now
    if nm.pending_downgrade != label or nm.pending_downgrade_step is None:
        nm.pending_downgrade, nm.pending_downgrade_step = label, step
    return True


def absorb_scout(st: RunState, details: list[T.NodeDetail], step: int) -> None:
    fm = cur_floor(st)
    if fm is None:
        return
    fm.scouted = True
    for d in details:
        d.step_read = d.step_read or step
        if d.rel is None or fm.player_cell is None:
            continue
        c = _add(fm.player_cell, d.rel)
        k = T.cell_key(c)
        nm = fm.nodes.get(k)
        if nm is None:
            lbl = d.label or d.name or "未知节点"
            nm = NodeMemo(cell=c, label=lbl, kind=T.node_kind(lbl), last_seen_step=step)
            fm.nodes[k] = nm
        if d.name or d.kind_text or d.desc:          # offline scouts read '点了没有出现详情': keep old details
            nm.detail = d
            nm.checked_label = None
            if d.is_settlement():
                nm.label, nm.kind = T.NodeKind.SETTLEMENT.value, T.NodeKind.SETTLEMENT
            elif re.search(r"居民[”」\"]?占领了[^，。|]+?节点", d.desc or ""):
                nm.badge, nm.resident_seen_from = "兽头", fm.player_cell
            if "⚠实托邦范围内" in (d.desc or ""):
                add_utopia_range(st, st.floor, [c])
    note_boss_name(st, fm)                       # audit #3: flags.boss_f<n> from the boss's scout detail


def absorb_mapscan(st: RunState, grid: Optional[T.GridMap], nodes: list[T.MapNode], step: int) -> None:
    fm = cur_floor(st)
    if fm is None:
        return
    if fm.player_cell is None or grid is None or not grid.cells:
        return
    fm.mapscanned = True
    pc = fm.player_cell
    fm.resident_scan_cell = pc
    if grid is not None:
        if grid.utopia_panel_cells:
            add_utopia_range(st, st.floor, [_add(pc, rel) for rel in grid.utopia_panel_cells])
        if grid.utopia_outline:
            x, y, radius = grid.utopia_outline
            fm.utopia_outline = (pc[0] + x, pc[1] + y, radius)
        elif grid.utopia_outline_conflict:
            fm.utopia_outline = None
        for rel, label in grid.cells.items():
            if label in ("·", ""):
                continue
            c = _add(pc, rel)
            k = T.cell_key(c)
            if k not in fm.nodes or fm.nodes[k].kind in (T.NodeKind.UNSEEN, T.NodeKind.EXIT_UNSEEN,
                                                          T.NodeKind.BOSS_UNSEEN):
                fm.nodes[k] = NodeMemo(cell=c, label=label, kind=T.node_kind(label), last_seen_step=step)
        for a, b in grid.edges:
            e = T.sorted_edge(_add(pc, a), _add(pc, b))
            if e not in fm.edges:
                fm.edges.append(e)
    for n in nodes:
        c = _add(pc, n.rel)
        k = T.cell_key(c)
        nm = fm.nodes.get(k)
        if nm is None:
            fm.nodes[k] = NodeMemo(cell=c, label=n.label, kind=n.kind, badge=n.badge, last_seen_step=step)
        else:
            if nm.checked_label and (n.label != nm.checked_label or n.badge):
                nm.checked_label = None
            if not _unread_downgrade(nm.kind, n.kind) and not hold_content_downgrade(nm, n.label, n.kind, step):
                nm.label, nm.kind = n.label, n.kind
            if n.badge:
                nm.badge = n.badge
            nm.last_seen_step = step

    for rel, badge in (grid.badge_reads if grid else {}).items():
        nm = fm.nodes.get(T.cell_key(_add(pc, rel)))
        if nm is not None:
            if badge == "无" and nm.badge == "兽头" and tuple(nm.resident_seen_from or ()) == tuple(pc):
                if nm.detail and re.search(r"居民[”」\"]?占领了", nm.detail.desc or "") and nm.detail.step_read == step:
                    continue
            nm.badge = None if badge == "无" else badge
            if nm.badge:
                nm.checked_label = None
            nm.resident_seen_from = pc if badge == "兽头" else None


# ----------------------------------------------------------------------------------------------------------
# apply
# ----------------------------------------------------------------------------------------------------------
_OUTCOME_RECORD = {"acted": "ok", "dry": "dry", "stop": "stop", "handover": "handover", "done": "done",
                   "blocked": "blocked", "error": "fail", "wait": "wait", "verify_fail": "fail",
                   "guard_fail": "fail"}


def apply(st: RunState, decision: Decision, outcome: StepOutcome, step: int, *, page: Optional[Page] = None) -> None:
    """Record a step's decision and outcome in the run state (DESIGN §9 apply())."""
    st.step = step
    executed = outcome.kind in ("acted",)
    # memo (only when the decision was carried out, or for non-acting decisions that still teach us things)
    if decision.memo and outcome.kind in ("acted", "dry", "stop", "handover", "done", "wait"):
        if outcome.kind != "dry" or st.mode != "live":
            apply_memo(st, decision.memo, step)
    prior_pending = st.pending
    # pending
    if outcome.kind in ("acted", "dry", "wait") or decision.kind in (DecisionKind.STOP, DecisionKind.HANDOVER):
        if decision.clear_pending:
            st.pending = None
        if decision.pending is not None:
            p = decision.pending
            if not p.created_step:
                p.created_step = step
            st.pending = p
    # hop completion bookkeeping: a GO that was executed marks its final target visited
    a = decision.action
    if executed and a is not None and a.kind == ActKind.GO:
        _mark_go(st, decision, step, prior_pending)
    _shop_after_apply(st, decision, outcome, step, page)
    # expect + HUD base for deltas
    st.last_expect = decision.expect if outcome.kind in ("acted", "dry") else None
    st.flags["_expect_base"] = {"ingots": st.ingots, "ap": st.ap, "hope": st.hope, "life": st.life}
    label = a.label if a is not None else decision.kind.value
    sig = page.signature if page is not None else None
    if page is not None and st.last_page_sig == sig and st.last_label == label:
        st.repeat_count += 1
    else:
        st.repeat_count = 0
    st.last_page_kind = (page.kind.value if page is not None else outcome.page_kind) or st.last_page_kind
    st.last_page_sig = sig
    st.last_label = label
    # history
    st.decisions.append(DecisionRecord(step=step, t=now_iso(), page_kind=outcome.page_kind or "",
                                       kind=decision.kind.value, label=label,
                                       script=(outcome.result.script if outcome.result is not None else
                                               (a.script if a is not None else "")),
                                       reason=decision.reason, cites=list(decision.cites),
                                       outcome=_OUTCOME_RECORD.get(outcome.kind, outcome.kind)))
    if len(st.decisions) > MAX_RECORDS:
        st.decisions = st.decisions[-MAX_RECORDS:]
    # counters
    if executed and a is not None and a.kind != ActKind.WAIT:
        st.counters["actions_this_run"] = st.counters.get("actions_this_run", 0) + 1
        if a.kind == ActKind.REFRESH:
            st.counters["refreshes"] = st.counters.get("refreshes", 0) + 1
    if outcome.kind in ("stop", "blocked", "verify_fail", "error"):
        st.counters["stops"] = st.counters.get("stops", 0) + 1
    if outcome.kind in ("stop", "handover", "blocked", "verify_fail", "error"):
        # the user takes over now (answers, fights, may switch the loaded 加工品 by hand): a loaded-item
        # verification made before this point is stale (H-09, AGENTS.md "discard stale assumptions after a
        # handover").  The next item move re-opens the move panel.  Review fix 2026-11-10.
        st.loaded_verified_step = None
    # paused reason
    if decision.kind == DecisionKind.STOP or outcome.kind in ("stop", "blocked", "verify_fail", "error"):
        st.paused_reason = outcome.message or decision.question or decision.reason
    elif decision.kind == DecisionKind.HANDOVER:
        st.paused_reason = "handover: " + (decision.handover_text or decision.reason or "battle")[:200]
    elif executed:
        st.paused_reason = None


def _shop_after_apply(st: RunState, decision: Decision, outcome: StepOutcome, step: int, page: Optional[Page]) -> None:
    """After this frame's memos (a trade verified on it is in the ledger now): a 售卖页 frame reconciles the ledger
    (complete list → exact; partial → raise counts only), unless the policy is still waiting for this frame to settle
    (the frame right after a confirm can show the old 锭 / list: CASH_RECHECK).  An executed shop refresh counts on the
    shop node's own memo (kept across re-entries)."""
    try:
        if page is None or page.kind != PageKind.SHOP or not isinstance(page.payload, T.ShopPage):
            return
        shop = page.payload
        waiting = decision.kind == DecisionKind.WAIT or outcome.kind not in ("acted", "dry", "stop", "handover", "done")
        p = st.pending
        unverified = p is not None and p.kind in ("buy", "sell") and (p.data or {}).get("stage") == "confirmed"
        notes: list[str] = []
        if shop.tab == "sell" and not waiting and not unverified:
            notes += INV.replace_from_sell_tab(st, shop, step)
        a = decision.action
        if outcome.kind == "acted" and a is not None and a.kind == ActKind.REFRESH:
            memo = SM.memo_here(st)
            if memo is not None:
                memo.refreshes += 1
        if notes:
            st.flags["_inv_notes"] = list(st.flags.get("_inv_notes") or []) + notes
    except Exception as e:                           # bookkeeping must never crash a step
        st.flags.setdefault("_memo_errors", []).append(f"shop_after_apply: {type(e).__name__}: {e}")


def _mark_go(st: RunState, decision: Decision, step: int, prior: Optional[T.Pending] = None) -> None:
    fm = cur_floor(st)
    p = prior if (prior is not None and prior.kind == "hop") else (decision.pending or st.pending)
    if fm is None or p is None or p.kind != "hop" or not isinstance(p.data, dict):
        return
    cell = p.data.get("cell")
    if cell is None:
        return
    c = (int(cell[0]), int(cell[1]))
    sample = st.flags.get("plank_appraisal_before")
    if sample:
        if sample.get("dest") == list(c) and sample.get("floor") == st.floor and not sample.get("entered"):
            sample["entered"] = step
        else:
            st.flags.pop("plank_appraisal_before", None)
    nm = fm.nodes.get(T.cell_key(c))
    was_visited = bool(nm.visited) if nm is not None else False
    was_step = nm.visited_step if nm is not None else None
    if nm is not None and (p.data.get("final", True)):
        nm.visited = True
        nm.visited_step = step
    added = c not in fm.visited_order
    if added:
        fm.visited_order.append(c)
    # v10 H3-2 (LRG #85, run 24 step 115): remember the hop so a formation the user leaves without fighting can be
    # undone (battleflow.after_battle → undo_last_go)
    st.flags["_last_go"] = {"floor": st.floor, "cell": [c[0], c[1]], "step": step,
                            "mode": p.data.get("mode") or "walk", "was_visited": was_visited, "was_step": was_step,
                            "added": added, "kind": nm.kind.value if nm is not None else p.data.get("kind"),
                            "purpose": p.data.get("purpose")}
    if p.data.get("final", True):
        # v10 UT-12: the briefing's 实托邦 lines only for a fight inside the range (None = range unknown)
        st.flags["battle_in_utopia_range"] = p.data.get("in_utopia_range")
    if p.data.get("mode") not in (None, "walk"):
        # an item use happened: the verification is consumed (H-09: re-verify before the next item move)
        _item_used(st, p.data.get("mode"))            # 2026-11-11 wiring: used-up parts leave the state
        st.loaded_verified_step = None


def unspent_hop(st: RunState, page: Page, step: int) -> bool:
    """Verify a failed movement against the last complete map and the exact open panel."""
    last = st.flags.get("_last_go") or {}
    board = st.flags.get("llm_last_map") or {}
    v, h = page.payload, page.hud
    walk = last.get("mode") == "walk"
    if walk:
        node = next((n for n in board.get("nodes", []) if n.get("cell") == last.get("cell")), None)
        if (not node or not isinstance(v, T.MapView) or not v.selected or not v.selected.name
                or (node.get("detail") or {}).get("name") != v.selected.name
                or v.selected.go_label != "步行前往" or v.selected.kind_text != last.get("kind")):
            return False
    return bool(last.get("floor") == board.get("floor") == st.floor and (walk or last.get("mode") in T.MOVE_ITEMS)
                and last.get("purpose") == "visit" and not last.get("was_visited")
                and board.get("run_id") == st.run_id and board.get("coverage",{}).get("complete")
                and 0 < step - last.get("step",0) <= 3 and h and h.floor == st.floor
                and h.ap is not None and h.ap == board.get("ap") and h.move_mode == ("walk" if walk else "item")
                and isinstance(v,T.MapView) and v.template_fit == "吻合" and v.template == board.get("template")
                and v.template_me and list(v.template_me) == board.get("player") != last.get("cell")
                and v.selected and (walk or (v.selected.name == last.get("kind") and v.selected.go_label == "加工品前往"))
                and v.selected.go_cost == 1 and not v.marker_missing)


def unspent_item_hop(st: RunState, page: Page, step: int) -> bool:
    return bool((st.flags.get("_last_go") or {}).get("mode") in T.MOVE_ITEMS and unspent_hop(st, page, step))


def undo_last_go(st: RunState) -> Optional[str]:
    """v10 H3-2: the user left the formation without a battle → the hop's node is not visited after all (the AP was
    not spent either: re-read the HUD).  An item use may not have been consumed → parts_recheck_f<floor>.  Returns the
    cell text, or None when there is nothing to undo on this floor."""
    lg = st.flags.get("_last_go")
    if not isinstance(lg, dict) or lg.get("floor") != st.floor:
        return None
    fm = cur_floor(st)
    if fm is None:
        return None
    c = (int(lg["cell"][0]), int(lg["cell"][1]))
    nm = fm.nodes.get(T.cell_key(c))
    if nm is not None and not lg.get("was_visited"):
        nm.visited = False
        nm.visited_step = None
    elif nm is not None:
        nm.visited_step = lg.get("was_step")
    if lg.get("added", True) and c in fm.visited_order:
        idx = len(fm.visited_order) - 1 - fm.visited_order[::-1].index(c)
        fm.visited_order.pop(idx)
    st.life_stale = True
    st.flags["ap_stale"] = True
    if lg.get("mode") not in (None, "walk"):
        st.flags[f"parts_recheck_f{st.floor}"] = True
    st.flags.pop("_last_go", None)
    st.flags.pop("battle_in_utopia_range", None)
    return f"{nm.label if nm is not None else '节点'}{c}"


def apply_memo(st: RunState, memo: dict[str, Any], step: int) -> None:
    for key, val in memo.items():
        try:
            _apply_one(st, key, val, step)
        except Exception as e:
            st.flags.setdefault("_memo_errors", []).append(f"{key}: {type(e).__name__}: {e}")


def _apply_one(st: RunState, key: str, val: Any, step: int) -> None:
    if key == "plank_box_read":
        from bfpilot import plank_appraisal
        rows = [T.PartSlot(name=n, value=v) for n, v in val["items"]]
        _absorb_box(st, T.PartsBoxPage(count=len(rows), cap=val["cap"], slots=rows), step)
        plank_appraisal.remember(st, val)
        return
    if key == "loaded_verified":
        if val:
            st.loaded_verified_step = step
            st.counters.pop("llm_load_recheck", None)
        return
    if key in ("relics_gain", "relics_loss"):          # audit #2: relic names (executed buy / take / pick / sell)
        for nm in (val if isinstance(val, (list, tuple)) else [val]):
            (note_relic_gain if key == "relics_gain" else note_relic_loss)(st, str(nm), "memo")
        return
    if key in ("inv_trade", "inv_plant"):
        # live 2026-11-27: a trade / planting policy_shop has verified on the shop frame after it → the parts ledger
        # (idempotent per id) and the shop node's own record
        notes = (INV.apply_trade if key == "inv_trade" else INV.apply_plant)(st, val, step)
        if key == "inv_trade" and isinstance(val, dict) and notes:
            from bfpilot import plank_appraisal
            if val.get("name") in (*plank_appraisal.CROPS, "板藤"):
                st.flags.pop("plank_appraisal_samples", None)
                st.flags.pop("plank_appraisal_before", None)
            memo = SM.memo_here(st)
            if memo is not None:
                (memo.bought if val.get("op") == "buy" else memo.sold).append(str(val.get("name") or ""))
        st.flags["_inv_notes"] = list(st.flags.get("_inv_notes") or []) + notes
        return
    append = key.endswith("+")
    k = key[:-1] if append else key
    if k.startswith("counters="):
        st.counters[k.split("=", 1)[1]] = int(val)
        return
    parts = k.split(".")
    if parts[0] == "flags":
        st.flags[".".join(parts[1:])] = val
        return
    if parts[0] == "counters":
        name = ".".join(parts[1:])
        st.counters[name] = st.counters.get(name, 0) + int(val)
        return
    if parts[0] == "floor":
        fm = cur_floor(st)
        if fm is None:
            if st.floor is None:
                return
            fm = ensure_floor(st, st.floor, step)
        _set_attr(fm, parts[1:], val, append)
        return
    _set_attr(st, parts, val, append)
    if k == "relics" and append and isinstance(val, str):
        _note_next_op_relic(st, [val])


# hope.next_op_relics.relics (R-R-04): 「下一名招募 / 进阶的干员 …」 relics.  Cross-area X2 (knowledge integration
# 2026-11-11): a newly gained one sets flags.pending_next_op_relic; policy_ops clears it at the next recruit confirm.
NEXT_OP_RELICS = ("零食盒", "发泡胶", "指中狼", "疗养礼品卡", "老妈的鼓励", "静谧扩香石")


def _note_next_op_relic(st: RunState, names: list) -> list[str]:
    for r in names:
        hit = next((x for x in NEXT_OP_RELICS if x in str(r)), None)
        if hit:
            st.flags["pending_next_op_relic"] = hit
            return [f"pending_next_op_relic={hit}（下一名招募 / 进阶受影响，R-R-04）"]
    return []


def _set_attr(obj: Any, parts: list[str], val: Any, append: bool) -> None:
    for p in parts[:-1]:
        obj = obj[p] if isinstance(obj, dict) else getattr(obj, p)
    last = parts[-1]
    if isinstance(obj, dict):
        if append:
            obj.setdefault(last, []).append(val)
        else:
            obj[last] = val
        return
    if not hasattr(obj, last):
        raise AttributeError(f"{type(obj).__name__} has no field {last}")
    if append:
        cur = getattr(obj, last)
        if last == "squad" and isinstance(val, dict):
            val = T.from_jsonable(OperatorEntry, val)
        elif last == "parts" and isinstance(val, dict):
            val = T.from_jsonable(PartEntry, val)
        cur.append(val)
        return
    tp = _field_type(type(obj), last)
    if tp is not None and isinstance(val, (dict, list)) and dataclasses.is_dataclass(obj):
        val = T.from_jsonable(tp, val)
    setattr(obj, last, val)


def _field_type(cls: type, name: str) -> Any:
    try:
        return typing.get_type_hints(cls).get(name)
    except Exception:
        return None


# ----------------------------------------------------------------------------------------------------------
# `pilot.py state set KEY=VALUE`
# ----------------------------------------------------------------------------------------------------------
def _parse_scalar(s: str) -> Any:
    t = s.strip()
    low = t.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("none", "null", ""):
        return None
    try:
        return int(t)
    except ValueError:
        pass
    try:
        return float(t)
    except ValueError:
        pass
    if t[:1] in "[{\"":
        try:
            return json.loads(t)
        except ValueError:
            pass
    return t


def set_value(st: RunState, dotted: str, value: str) -> None:
    """Set a RunState field from text, typed by the field ('life=8', 'flags.strong_team=true')."""
    parts = dotted.strip().split(".")
    if not parts or not parts[0]:
        raise KeyError("empty key")
    v = _parse_scalar(value)
    if parts[0] in ("flags", "counters") and len(parts) >= 2:
        d = getattr(st, parts[0])
        d[".".join(parts[1:])] = int(v) if parts[0] == "counters" else v
        return
    if parts[0] == "floor" and len(parts) == 2:
        fm = cur_floor(st)
        if fm is None:
            raise KeyError("no current floor")
        _set_typed(fm, parts[1], v)
        return
    if len(parts) == 1:
        _set_typed(st, parts[0], v)
        if parts[0] == "life" and v is not None:
            st.life_stale = False
            st.life_seen_step = st.step
        return
    obj: Any = st
    for p in parts[:-1]:
        obj = obj[p] if isinstance(obj, dict) else getattr(obj, p)
    if isinstance(obj, dict):
        obj[parts[-1]] = v
    else:
        _set_typed(obj, parts[-1], v)


def _set_typed(obj: Any, name: str, v: Any) -> None:
    if not dataclasses.is_dataclass(obj) or name not in {f.name for f in dataclasses.fields(obj)}:
        raise KeyError(f"{type(obj).__name__} has no field {name!r}")
    tp = _field_type(type(obj), name)
    if v is not None and tp is not None:
        v = T.from_jsonable(tp, v)
        base = typing.get_args(tp) or (tp,)
        if bool in base and isinstance(v, int) and not isinstance(v, bool):
            v = bool(v)
        if int in base and isinstance(v, str):
            raise ValueError(f"{name} needs an integer, got {v!r}")
    setattr(obj, name, v)


# ----------------------------------------------------------------------------------------------------------
# config
# ----------------------------------------------------------------------------------------------------------
_PD_ALIASES = {"withdraw_investment": "allow_withdraw_investment"}
_BANK_KEYS = ("bank_mode", "bank_cash_target", "bank_keep_balance")
# 作战体系: an explicit user choice (config.json / CLI); policy data / overlays / profiles never set it
_USER_ONLY_KEYS = _BANK_KEYS + ("recruit_system", "civ_combo_supplies")   # 2026-12-03: 连打备货 is the user's choice
# documented config.json keys = every PilotConfig field (see types.PilotConfig)
CONFIG_KEYS = [f.name for f in dataclasses.fields(PilotConfig)]


def load_config(path: str = T.CONFIG_PATH, *, pd: Optional[dict] = None, cli: Optional[dict] = None) -> PilotConfig:
    """PilotConfig defaults < policy_data.config_defaults < config.json < CLI flags.

    Unknown keys are ignored.  allow_withdraw_investment is forced False whatever the sources say (H-02,
    user rule 「玩的时候尽量不取钱」)."""
    cfg = PilotConfig()
    names = set(CONFIG_KEYS)

    def merge(src: Optional[dict], *, skip: tuple = ()) -> None:
        if not src:
            return
        for k, v in src.items():
            k = _PD_ALIASES.get(k, k)
            if k in names and k not in skip and v is not None:
                # bank keys stay raw: bank.normalize_config validates them (true / "abc" / 5000 → the default)
                setattr(cfg, k, v if k in _BANK_KEYS else _coerce(getattr(cfg, k), v))

    raw_pd = pd.raw if (pd is not None and hasattr(pd, "raw")) else pd
    if isinstance(raw_pd, dict):
        # bank_mode / bank_cash_target / bank_keep_balance (bfpilot.bank): only the user's config.json (desktop) or
        # CLI may set them, never policy data / overlays / profiles
        merge(raw_pd.get("config_defaults") or {}, skip=_USER_ONLY_KEYS)
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                merge(json.load(f))
        except (OSError, ValueError):
            pass
    merge(cli)
    cfg.allow_withdraw_investment = False
    if cfg.formation_mode not in ("handover_only", "pick_squad_and_skills"):
        cfg.formation_mode = "handover_only"
    if cfg.max_actions_per_run <= 0:
        cfg.max_actions_per_run = PilotConfig().max_actions_per_run
    cfg.battle_mode = normalize_battle_mode(cfg.battle_mode)
    cfg.recruit_system = T.normalize_recruit_system(cfg.recruit_system)   # missing / unknown → 'auto' (通用)
    cfg.civ_combo_supplies = cfg.civ_combo_supplies is True             # only a real true enables it (old configs: off)
    _bank.normalize_config(cfg)                  # unknown mode → guide; non-integer / out-of-range values → defaults
    return cfg


BATTLE_MODES = ("fighter", "user")
_BATTLE_MODE_ALIASES = {"stop_at_formation": "user", "formation_handover": "user", "handover": "user"}


def normalize_battle_mode(v: Any) -> str:
    """LIVE_RUN_GAPS #11: 'fighter' (default, user rule 11-10 23:20: Claude fights) or 'user' (stop at the
    formation and wait for the user).  The old names of the stop-at-formation mode map to 'user'; anything else
    is 'fighter'."""
    s = str(v or "").strip().lower()
    s = _BATTLE_MODE_ALIASES.get(s, s)
    return s if s in BATTLE_MODES else "fighter"


def _coerce(cur: Any, v: Any) -> Any:
    if isinstance(cur, bool):
        return v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
    if isinstance(cur, int):
        try:
            return int(v)
        except (TypeError, ValueError):
            return cur
    if isinstance(cur, float):
        try:
            return float(v)
        except (TypeError, ValueError):
            return cur
    return v
