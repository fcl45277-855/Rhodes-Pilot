"""Tracker result -> battle plan (blackflow-battle-plan/1 JSON), its .md companion, a copilot-style JSON and the
battle_plans index the pilot reads.  stdlib only.  Writing happens only in write_plan_files()/update_index().
"""
import datetime as _dt
import json
import os
import re

import facing
import gamedata as gd

BLACKFLOW = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLANS_DIR = BLACKFLOW + "/battle_plans"
AUTOPILOT_DIR = BLACKFLOW + "/autopilot"


def _ts(t):
    try:
        return _dt.datetime.fromtimestamp(t).astimezone() if t else None
    except (OSError, ValueError, OverflowError):
        return None


def _mmss(s):
    if s is None:
        return "?"
    s = int(round(s))
    return "%d:%02d" % (s // 60, s % 60)


def load_old_autopilot(stage, autopilot_dir=AUTOPILOT_DIR):
    p = os.path.join(autopilot_dir, stage + ".json")
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def old_entry_at(old, loc):
    for e in (old or {}).get("deploy_plan", []):
        if list(e.get("location", [])) == list(loc):
            return e
    return None


# ------------------------------------------------------------------------------------------------ direction
def default_range(kind):
    if kind == "MELEE":
        return [[0, 0], [1, 0]]
    _, ranges = gd.battle_data()
    return ranges.get("3-1", [[0, 0], [1, 0], [2, 0], [3, 0], [1, 1], [1, -1], [2, 1], [2, -1]])


def infer_direction(name, tile, smap, heat, old_dir=None):
    """-> (direction or None, source, scores).  Facing that covers the most enemy-route heat (battlemap) with the
    operator's E2 range rotated like validate_autopilot.rotate; ties -> old autopilot direction on that tile."""
    if not smap:
        return (old_dir, "old_autopilot", None) if old_dir else (None, "unknown", None)
    H = smap["height"]
    loc = gd.to_maa(tile, H)
    if not heat:
        return (old_dir, "old_autopilot", None) if old_dir else (None, "unknown", None)
    info = gd.op_info(name)
    kind = gd.tile_kind(gd.tile_at(smap, loc))
    rng = info["range"] if info else default_range(kind)
    scores = {}
    for d in gd.DIRS:
        s = 0
        for off in rng:
            dx, dy = gd.rotate(off, d)
            x, y = loc[0] + dx, loc[1] + dy
            if 0 <= x < smap["width"] and 0 <= y < H:
                s += heat.get((H - 1 - y, x), 0)
        scores[d] = s
    top = max(scores.values())
    tied = [d for d in gd.DIRS if scores[d] == top]
    if top == 0:
        return (old_dir, "old_autopilot", scores) if old_dir else (None, "unknown", scores)
    if old_dir in tied:
        return old_dir, "inferred", scores
    return tied[0], "inferred", scores


# ------------------------------------------------------------------------------------------------ plan
def win_evidence(st, stage):
    """-> 'result_page' | 'run_summary' | None.  Only a win the game itself confirmed may be written into
    battle_plans/ and autopilot/ (user rule: （手动操作偏好）):
      result_page: the 作战结算 line said (成功通过), and it did not name a different 黑流 stage
      run_summary: the run summary right after the battle shows an ending that is not a failure (final boss)
    A win inferred from 'kills complete, no result page seen' is NOT confirmed; `recorder.py merge <plan>
    --confirm-win` lets the user confirm it."""
    if st.get("outcome") != "win":
        return None
    ev = st.get("outcome_evidence") or ""
    res = ((st.get("result_info") or {}).get("result")) or {}
    if ev.startswith("作战结算 成功通过") and res.get("win"):
        rs = (res.get("stage") or "").strip()          # OCR junk (e.g. 「了，她就」) is ignored; a real other stage is not
        return None if (rs and gd.is_stage(rs) and rs != stage) else "result_page"
    if ev.startswith("rogue_summary 结局=") and "失败" not in ev:
        return "run_summary"
    return None


def confirmed_win(plan):
    """the single gate every writer of battle_plans/ and autopilot/ checks."""
    res = (plan or {}).get("result") or {}
    return bool(plan and plan.get("stage_name") and res.get("outcome") == "win"
                and res.get("win_confirmed") in ("result_page", "run_summary", "user"))


class NotAConfirmedWin(ValueError):
    pass


def direction_of(ev, smap, heat, old_dir=None):
    """v2 policy: only a direction that was SEEN counts -> (direction, source, detail, guess, question).
    sources: observed (arrowhead under the unit; also ark's own 箭头 verdict when no frame was read),
    no_marker+model (no arrowhead in >= 3 clean frames + MAA 上 = UP by the user's rule), model (arrowhead hidden,
    MAA consistent), user (merge --dirs).  Anything else is `unknown`: a tentative UP? when clean frames showed no
    arrowhead, the route-heat guess as a hint, and a question; merge never writes it.
    2026-11-13 (user rule: the deploy swipe is the FIRST source): ev["drag_facing"] (dragface.assign) comes before
    everything: a sure swipe -> source `drag`; an unsure one is a tentative direction + question unless the frames
    say the same; ev["facing_ask"] (ark's picture of an unsure unit) goes into the question."""
    drag = ev.get("drag_facing") or {}
    dec = ev.get("facing_decision")
    if drag.get("dir") and drag.get("sure"):
        seen = (dec or {}).get("arrows") or {}
        detail = drag.get("detail") or "拖动"
        if seen and max(seen, key=seen.get) != drag["dir"]:
            detail += "; 截图箭头 %s" % "".join("%s×%d" % kv for kv in seen.items())
        return drag["dir_en"], "drag", detail, None, None
    res = _direction_seen(ev, smap, heat, old_dir, dec)
    ask = ev.get("facing_ask") or drag.get("ask")
    if not drag.get("dir") and not drag.get("conflict"):
        if ask and res[1] not in facing.TRUSTED:
            why = "%s; ark 存了这个单位的图: %s" % (res[4], ask)
            return res[0], res[1], why, res[3], why
        return res
    d_en = drag.get("dir_en")
    why_drag = "拖动朝向%s不确定: %s" % ((" " + drag["dir"]) if drag.get("dir") else "", drag.get("conflict") or "?")
    if res[1] in facing.TRUSTED and (d_en is None or res[0] == d_en):
        return res[0], res[1], "%s; %s" % (res[2], why_drag), None, None
    if res[1] in facing.TRUSTED:
        why = "%s, 但%s 说 %s: 请确认" % (why_drag, planner_src_cn(res[1]), gd.DIR_CN.get(res[0], res[0]))
        return d_en, "unknown", why, res[3], why + (("; 图 %s" % ask) if ask else "")
    why = "%s; %s" % (why_drag, res[4]) + (("; 图 %s" % ask) if ask else "")
    return d_en or res[0], "unknown", why, res[3], why


def planner_src_cn(src):
    return SRC_CN.get(src, src)


# VOD only (vodscan/vs_battle.py sets it; the live recorder keeps False): ark #75 reads the faded arrowheads of
# compressed video and calls UP when no neighbour can hide the arrowhead (`上(没看到箭头,左右下都没有单位挡着×N)`);
# the vision worker's own thresholds miss those, so a stable ark verdict may replace an undecided frame decision
# when the frames saw no arrowhead pointing elsewhere (an ark UP needs the frames to have seen no arrowhead at all).
ARK_OVER_UNKNOWN = False


def _ark_fits_frames(ark, dec):
    seen = (dec or {}).get("arrows") or {}
    if not seen:
        return True
    if ark[0] == "up":
        return False
    return {d for d, count in seen.items() if count > 0} == {facing.EN_CN.get(ark[0])}


def _direction_seen(ev, smap, heat, old_dir, dec):
    """the frames / ark readouts / route heat (the policy before the deploy swipe was known)."""
    if dec and dec.get("source") in facing.TRUSTED and dec.get("dir") in gd.DIRS:
        detail = "箭头%s" % "".join("%s×%d" % kv for kv in (dec.get("arrows") or {}).items()) \
            if dec["source"] == "observed" else "无箭头%d张/模型%s" % (dec.get("noarrow", 0), dec.get("maa"))
        return dec["dir"], dec["source"], detail, None, None
    # v2.2b (#42 / ark #10): ark's sprite comparison fills in where the frames could not decide (the preferred source
    # for 凯尔希·思衡托, who shows no marker while floating), unless the frames saw an arrowhead pointing elsewhere
    sp = facing.ark_sprite(ev)
    if sp:
        seen = (dec or {}).get("arrows") or {}
        if not seen or {d for d, count in seen.items() if count > 0} == {facing.EN_CN.get(sp[0])}:
            return sp[0], sp[1], sp[2], None, None
    ark = facing.ark_facing(ev)
    corroborated = ark and ark[1] == "observed" and (dec or {}).get("arrows") and _ark_fits_frames(ark, dec)
    if ark and (not dec or corroborated or (ARK_OVER_UNKNOWN and _ark_fits_frames(ark, dec))):
        return ark[0], ark[1], ark[2], None, None
    guess = None
    if smap and ev.get("tile"):
        guess, _, _ = infer_direction(ev.get("name"), ev["tile"], smap, heat, old_dir)
    if facing.no_marker_op(ev.get("name")):
        guess = None                                    # route heat is no better than MAA's guess for her: ask
    tentative = dec.get("dir") if dec else None
    why = (dec or {}).get("question") or ("没有截图可看朝向" if not dec else "朝向不确定")
    if facing.no_marker_op(ev.get("name")) and not dec:
        why = "%s %s; ark 小人图像也没给出结论, 请确认朝向" % (ev.get("name"), facing.NO_MARKER_OPS[ev["name"]])
    hint = facing.ark_unsure_hint(ev)
    if hint:
        why = "%s; %s" % (why, hint)
    return tentative, "unknown", why, guess, why


def _duel_removed(tr, ev):
    """ark #48 对决关: was this 'card left the bar' event one of the cards the stage removed (by name, or unnamed + role)?"""
    rem = getattr(tr, "duel_removed", None) or []
    if not rem:
        return False
    if ev.get("name"):
        return any(r.get("name") == ev.get("name") for r in rem)
    return any(r.get("name") is None and r.get("role") == ev.get("role") for r in rem)


def build_plan(tr, rec_dir=None, battlemap=None, autopilot_dir=AUTOPILOT_DIR, recorder="battlerec/2.2",
               frame_interval=None, run_ctx=None):
    """run_ctx (optional, read from the pilot's run_state.json): difficulty, squad_name, temp (names)."""
    run_ctx = run_ctx or {}
    st = tr.state()
    stage = st["stage"]
    kind = st.get("stage_kind") or ""
    variant = "boss" if gd.stage_is_boss(stage) else ("emergency" if "紧急" in kind else
                                                      ("normal" if kind == "作战" else "unknown"))
    smap = gd.stage_map(stage, variant) if stage else None
    H = smap["height"] if smap else None
    heat = (battlemap or {}).get("heat") or (tr.battlemap or {}).get("heat")
    old = load_old_autopilot(stage, autopilot_dir) if stage else None
    first = next((s for s in tr.snaps if s["t"] >= (tr.battle_start_t or 0)), None)
    last = tr.snaps[-1] if tr.snaps else None
    started = _ts(tr.battle_start_t)
    hud = st["hud_last"]
    life_start, life_end = st.get("life_start"), hud.get("life")
    leaks, leaks_note = ((life_start - life_end) if (life_start is not None and life_end is not None) else None), None
    end_t = tr.battle_end_t or (tr.snaps[-1]["t"] if tr.snaps else None)
    lb = st.get("leak_badge")
    if st.get("life_last_t") and end_t and end_t - st["life_last_t"] > 60:
        leaks_note = "生命读数在结束前 %ds 就断了 (ark 读不出红色数字)" % (end_t - st["life_last_t"])
        leaks = None if lb or leaks == 0 else leaks
    if lb and leaks == 0:
        leaks = None
    if lb:
        leaks_note = ((leaks_note + "; ") if leaks_note else "") + "出现过红色 %s 掉血标记 (%s) → 至少漏过 1 个" % (
            lb.get("text"), lb.get("frame"))
    leaks_basis = "leak_badge" if lb else ("life_delta" if leaks is not None else None)
    plan = {
        "format": "blackflow-battle-plan/1",
        "stage_name": stage,
        "stage_id": smap["stage_id"] if smap else None,
        "stage_id_guess": smap["stage_id_guess"] if smap else None,
        "variant": variant,
        "floor": gd.stage_floor(stage) if stage else None,
        "map": {"tile_file": smap["tile_file"], "width": smap["width"], "height": smap["height"]} if smap else None,
        "recording": {"rec_dirs": [rec_dir] if rec_dir else [], "first_frame": first and first.get("frame"),
                      "last_frame": last and last.get("frame"),
                      "recorded_at": started.isoformat(timespec="seconds") if started else None,
                      "recorder": recorder, "frame_interval_s": frame_interval,
                      "stage_source": st["stage_source"], "squad_source": st["squad_source"]},
        "result": {"outcome": st["outcome"] if st["outcome"] in ("win", "loss") else "unknown",
                   "win_confirmed": win_evidence(st, stage),
                   "outcome_detail": st["outcome"], "evidence_frame": (st.get("result_info") or {}).get("frame"),
                   "settlement_text": st.get("outcome_evidence"), "kills": hud.get("kills"), "total": hud.get("target"),
                   "life_start": life_start, "life_end": life_end,
                   "leaks": leaks, "leaks_note": leaks_note,
                   # user 2026-11-27 （手动操作偏好）: the recorder only sees the HUD (life + shield);
                   # the shield absorbs leaks first, some enemies leak without costing life, life can come back in
                   # battle -> its 0 is never a verified 0 (planner_ai/zero_leak.py needs the user's own word)
                   "leaks_basis": leaks_basis, "zero_leak_verified": False},
        "run": {"difficulty": run_ctx.get("difficulty"), "squad_name": run_ctx.get("squad_name"),
                "speed": ("%dx" % st["speed"]) if st.get("speed") else ("%dx(assumed)" % st["speed_default"]),
                "elapsed_basis": ("card cooldown differences where observed; speed and pause elsewhere"
                                  if st.get("cooldown_intervals") else "wall clock x speed, pauses excluded"),
                "cooldown_intervals": st.get("cooldown_intervals", 0), "cooldown_seconds": st.get("cooldown_seconds", 0),
                "dp_time_basis": "费用计时器: (DP now + DP spent - refunds - gains - DP at start) / regen rate; "
                                 "advisory, see dpclock.py",
                "dp_clock": dp_clock_brief(st.get("dp_clock")), "notes": ""},
        "deploy_limit_start": st.get("deploy_limit_start"),
        "squad": [],
        "actions": [],
        "final_layout": [],
        "unplaced": [],
        "tokens": [],
        "questions": [],
        "notes": list(st.get("warnings") or []),
    }
    if getattr(tr, "duel_removed", None):
        plan["notes"].append("对决关: 只能用 %s; 其余 %d 张卡是关卡收走的 (不是部署, 没写进脚本): %s (ark #48)" % (
            " ".join(getattr(tr, "duel_chosen", None) or []) or "?", len(tr.duel_removed),
            " ".join(r.get("name") or "?(%s)" % r.get("role") for r in tr.duel_removed)))
    for dn in getattr(tr, "drag_notes", None) or []:
        plan["notes"].append("拖动朝向没对上部署: %s" % dn["text"])
    presses = getattr(tr, "unconfirmed_skill_presses", [])
    if presses:
        plan["unconfirmed_skill_presses"] = presses
        for p in presses:
            plan["notes"].append("%s %s 点过就绪技能按钮，施放次数待核对" % (_mmss(p["elapsed_s"]), p["operator"]))
    if leaks_note:
        plan["notes"].append("漏怪: " + leaks_note)
    if plan["result"]["outcome"] == "win" and not plan["result"]["win_confirmed"]:
        plan["notes"].append("胜利未经结算页确认 (%s): 不写 battle_plans/autopilot; 确认赢了再跑 "
                             "`recorder.py merge <本录像>/plan.json --confirm-win`" % st.get("outcome_evidence"))
    deployed = []
    for ev in tr.events:
        if ev["type"] in ("deploy", "deploy_unseen", "deploy_unplaced") and not ev.get("summon"):
            deployed.append(ev.get("name"))
    names = list(dict.fromkeys([n for n in list(st["squad"]) + deployed if n and n != "召唤物"]))
    groups_used = []
    for n in names:
        info = gd.op_info(n) or {}
        sk = (st.get("skills") or {}).get(n) or {}
        g = gd.groups_for(n, gd.tile_kind({"buildableType": 1, "heightType": 1 if info.get("position") == "RANGED" else 0}),
                          roster=names)
        plan["squad"].append({"name": n, "class": info.get("class"), "skill": sk.get("idx"),
                              "skill_name": sk.get("name"), "skill_source": sk.get("source"),
                              "temporary": (n in run_ctx["temp"]) if "temp" in run_ctx else None,
                              "maa_group": g[0][0] if g else None,
                              "deployed": n in deployed})
        if not g:
            plan["notes"].append("%s 不在任何 MAA 组里: autopilot 无法指定她/他 (maa_group null)" % n)
        groups_used.append(n)
    seq = 0
    dir_n = {"observed": 0, "no_marker+model": 0, "model": 0, "unknown": 0, "user": 0, "sprite": 0, "drag": 0}
    departed = {}                       # tile -> the last operator departure there (clear_tile rule)
    duel_gone = set()                   # ark #48: deploy events of cards the duel stage removed (and their unit events)
    # Cards that vanish in one read are emitted in bar order. Reorder only
    # those deployment slots for which the touch log confirms the drop.
    ordered = sorted(tr.events, key=lambda e: (e["t"] or 0, e["id"]))
    batches = {}
    for i, ev in enumerate(ordered):
        drag = ev.get("drag_facing") or {}
        if ev["type"] == "deploy" and drag.get("sure") and drag.get("swipe_end") is not None:
            batches.setdefault(ev["t"], []).append(i)
    for indices in batches.values():
        if len(indices) > 1:
            batch = sorted((ordered[i] for i in indices), key=lambda e: e["drag_facing"]["swipe_end"])
            for i, ev in zip(indices, batch):
                ordered[i] = ev
    for ev in ordered:
        typ = ev["type"]
        if typ == "skill" and ev.get("unwitnessed_press"):
            plan.setdefault("unverified_skill_transitions", []).append(
                {"operator": ev.get("name"), "tile": ev.get("tile"), "event_id": ev["id"],
                 "reason": "就绪标记消失，触摸记录里没有对应技能按键"})
            continue
        if typ not in ("deploy", "summon", "skill", "leave", "retreat_summon"):
            continue
        if typ == "deploy" and ev.get("name") and _duel_removed(tr, ev):
            # run 25 搏杀 17:43: 罗小黑's card was taken off the bar by the stage, the tracker bound it to the
            # opponent's tile 2,12 — a removed card is never a deploy (named matches only: an unnamed card of the same
            # class may be the chosen operator)
            duel_gone.add(ev["id"])
            plan["notes"].append("对决关: %s 的卡是关卡收走的, 记录到的 %s 上的单位不是她/他的部署, 没写进脚本" % (
                ev["name"], "%d,%d" % tuple(ev["tile"]) if ev.get("tile") else "?"))
            continue
        if ev.get("unit_event") in duel_gone:
            continue
        clear = None
        if typ == "deploy" and ev.get("tile"):
            dead = departed.pop(tuple(ev["tile"]), None)
            if _needs_clear(dead, ev.get("name")):
                seq += 1
                clear = clear_tile_step(seq, dead, ev.get("name"), ev.get("trigger"), ev["id"])
                plan["actions"].append(clear)
        seq += 1
        tile = ev["tile"]
        maa = gd.to_maa(tile, H) if H else None
        a = {"seq": seq, "event_id": ev["id"]}
        trig = dict(ev.get("trigger") or {})
        if typ in ("deploy", "summon"):
            kind_ = gd.tile_kind(gd.tile_at(smap, maa)) if smap else None
            od = old_entry_at(old, maa)
            d, dsrc, detail, guess, question = direction_of(ev, smap, heat, (od or {}).get("direction"))
            dir_n[dsrc] = dir_n.get(dsrc, 0) + 1
            a.update({"type": "deploy", "operator": ev.get("name") or ("召唤物" if typ == "summon" else None),
                      "name_source": ev.get("name_source"), "role": ev.get("role"),
                      "tile": tile, "maa": maa, "tile_kind": gd.KIND_CN.get(kind_) if smap else ev.get("tile_kind"),
                      "direction": d, "direction_source": dsrc, "direction_detail": detail,
                      "trigger": trig, "window": ev.get("window"), "cost_paid": ev.get("cost_paid")})
            dec = ev.get("facing_decision")
            if dec:
                a["facing"] = {k: dec.get(k) for k in ("dir", "source", "confidence", "arrows", "noarrow", "maa",
                                                      "clean", "frames")}
            drag = ev.get("drag_facing")
            if drag and (drag.get("dir") or drag.get("conflict")):
                a["drag"] = {k: drag.get(k) for k in ("dir", "dx", "dy", "sure", "via", "conflict", "hint")}
                if drag.get("drop_tile"):
                    a["drag"]["drop_tile"] = drag["drop_tile"]
                if drag.get("swipe_end") is not None and tr.battle_start_t is not None:
                    a["drag"]["wall_seconds"] = [round(drag[k] - tr.battle_start_t, 3)
                                                  for k in ("swipe_start", "swipe_end")]
            if ev.get("facing_ask") or (drag or {}).get("ask"):
                a["facing_ask"] = ev.get("facing_ask") or drag.get("ask")
            if guess:
                a["direction_guess"] = guess                 # route heat: a hint for the user, never written
            if ev.get("tile_seen_t") and ev.get("tile_seen_t") - (ev.get("card_left_t") or ev["t"]) > 2.5:
                a["tile_seen_s"] = round(tr.game_at(ev["tile_seen_t"]), 1)
            if typ == "summon" and ev.get("owner"):
                a["owner"] = ev["owner"]
            if dsrc not in facing.TRUSTED and not (typ == "summon"):
                a["question"] = question
            if ev.get("tile_ambiguous"):
                a["tile_ambiguous"] = ev["tile_ambiguous"]
            if ev.get("name_candidates"):
                a["name_candidates"] = ev["name_candidates"]
            if ev.get("name_ambiguous"):
                a["name_ambiguous"] = ev["name_ambiguous"]
                plan["notes"].append("#%d %s @%d,%d 和 %s 在同一次读图里出现, 两格都站得下, 名字可能对调; 核对后可用 "
                                     "`recorder.py merge <plan.json> --set \"%d=名字\"` 改" %
                                     (seq, ev.get("name"), tile[0], tile[1], "/".join(ev["name_ambiguous"]), seq))
            if ev.get("tile_source"):
                a["tile_source"] = ev["tile_source"]
            if typ == "summon":
                a["summon"] = True
            if ev.get("redeploy"):
                a["redeploy"] = True
            if ev.get("before_recording"):
                a["before_recording"] = True
            if clear is not None:
                clear["for_seq"] = seq
                a["clear_tile_first"] = clear_tile_first(clear)
            if smap and kind_ is None:
                plan["notes"].append("#%d %s 在 %s 不是可部署格 (识别偏差?)" % (seq, a["operator"], tile))
            elif smap and ev.get("name") and gd.op_info(ev["name"]) and                     not gd.fits(gd.op_info(ev["name"])["position"], kind_):
                plan["notes"].append("#%d %s 站不上 %s 格 %s (名字或格子认错了?)" % (seq, ev["name"], gd.KIND_CN.get(kind_), tile))
        elif typ == "skill":
            sk = (st.get("skills") or {}).get(ev.get("name") or "", {})
            slot, skill = ev.get("skill_idx"), ev.get("skill_name")
            known = gd.panel_skill(ev.get("name"), skill)
            if known:
                slot, skill = known
            elif (not skill or skill == sk.get("name")) and (slot is None or slot == sk.get("idx")):
                slot, skill = slot or sk.get("idx"), skill or sk.get("name")
            a.update({"type": "skill", "operator": ev.get("name"), "tile": tile, "maa": maa,
                      "skill": slot, "skill_name": skill, "trigger": trig,
                      "window": ev.get("window"), "evidence": ev.get("evidence"), "manual": ev.get("manual"),
                      "trigger_mode": ev.get("trigger_mode")})
            if ev.get("touch_press"):
                a["touch_press"] = dict(ev["touch_press"])
        elif typ == "retreat_summon":
            a.update({"type": "retreat", "summon": True, "operator": ev.get("name"), "owner": ev.get("owner"),
                      "tile": tile, "maa": maa, "cause": "retreat_summon", "cause_source": "panel",
                      "trigger": trig, "window": ev.get("window")})
        else:
            a.update({"type": "retreat", "operator": ev.get("name"), "tile": tile, "maa": maa,
                      "cause": ev.get("cause") or "left_field", "cause_source": ev.get("cause_source") or "unknown",
                      "trigger": trig, "window": ev.get("window"), "cost_check": ev.get("cost_check")})
            departed[tuple(tile)] = a
        plan["actions"].append(a)
    for ev in sorted(tr.events, key=lambda e: (e["t"] or 0, e["id"])):
        if ev["type"] in ("deploy_unseen", "deploy_unplaced") and ev.get("summon"):
            # a 召唤物 card left the bar but its tile was never recognised: reported (never written, like every summon)
            when = "%s 击杀%s" % (_mmss((ev.get("trigger") or {}).get("elapsed_s")),
                                 (ev.get("trigger") or {}).get("kills", "?"))
            plan.setdefault("unplaced_summons", []).append(
                {"operator": "召唤物", "summon": ev.get("name"), "owner": ev.get("owner"), "event_id": ev["id"],
                 "kind": "gone_unseen" if ev["type"] == "deploy_unseen" else "tile_unknown",
                 "trigger": dict(ev.get("trigger") or {}),
                 "tile_candidates": [{"tile": t, "maa": gd.to_maa(t, H) if H else None}
                                     for t in ev.get("tile_candidates") or []]})
            plan["notes"].append("%s 召唤物卡离开了部署栏, 但认不出它放在哪格 (召唤物不写进脚本)" % when)
            continue
        if ev["type"] not in ("deploy_unseen", "deploy_unplaced"):
            continue
        if _duel_removed(tr, ev):
            continue                     # ark #48: the duel stage took this card off the bar — not a deploy
        u = {"operator": ev.get("name"), "role": ev.get("role"), "cost_paid": ev.get("cost_paid"),
             "kind": "gone_unseen" if ev["type"] == "deploy_unseen" else "tile_unknown",
             "trigger": dict(ev.get("trigger") or {}), "event_id": ev["id"],
             "tile_candidates": [{"tile": t, "maa": gd.to_maa(t, H) if H else None}
                                 for t in ev.get("tile_candidates") or []]}
        plan["unplaced"].append(u)
        who = ev.get("name") or "?%s" % (ev.get("role") or "")
        when = "%s 击杀%s" % (_mmss((ev.get("trigger") or {}).get("elapsed_s")), (ev.get("trigger") or {}).get("kills", "?"))
        if ev["type"] == "deploy_unseen":
            plan["notes"].append("%s %s 部署了但还没被识别到格子就离场了 (阵亡/撤退), 格子不明, 没写进脚本" % (when, who))
        else:
            c = ", ".join("%d,%d[%d,%d]" % (tuple(x["tile"]) + tuple(x["maa"] or (-1, -1)))
                          for x in u["tile_candidates"])
            plan["notes"].append("%s %s 的卡离开了部署栏, 但认不准她/他站哪格%s, 没写进脚本; 确认后跑 "
                                 "`recorder.py merge <plan.json> --place \"%s=行,列\"`" %
                                 (when, who, (" (候选 %s)" % c) if c else "", ev.get("name") or "名字"))
    for ev in tr.events:
        if ev["type"] == "token":
            plan["tokens"].append({"tile": ev["tile"], "maa": gd.to_maa(ev["tile"], H) if H else None,
                                   "token": ev.get("name"), "owner": ev.get("owner"),
                                   "basis": ev.get("owner_basis"), "elapsed_s": (ev.get("trigger") or {}).get("elapsed_s", ev.get("game_s")),
                                   "gone": next((x["type"] for x in tr.events if x.get("unit_event") == ev["id"]
                                                 and x["type"] in ("summon_gone", "retreat_summon", "end_clear")),
                                                None)})
        elif ev["type"] == "unit_seen":
            cands = [c for c in ev.get("candidates") or []
                     if not _duel_removed(tr, {"name": c})]   # ark #48: a removed card is no candidate
            plan["notes"].append("格 %s 出现过一个单位但没有卡离开部署栏 (%s), 未计入动作" % (
                ev["tile"], "有朝向箭头: 召唤物卡没认出或识别噪声" if ev.get("why") else
                ("待定: 可能是 %s 或召唤物" % "/".join(cands)
                 if ev.get("undecided") and (cands or not ev.get("candidates"))
                 else ("对决关的对手或召唤物 (候选的卡都是关卡收走的)" if ev.get("undecided")
                       else "技能召唤物或识别噪声"))))
    if plan["tokens"]:
        by = {}
        for tk in plan["tokens"]:
            by.setdefault(tk.get("owner") or "?", []).append("%d,%d" % tuple(tk["tile"]))
        plan["notes"].append("召唤物(技能/天赋, 不是干员本体, 没写进脚本): " + "; ".join(
            "%s的 %s" % (o, " ".join(ts)) for o, ts in by.items()))
    token_cards(tr, plan, H)
    for tile, un in sorted(tr.units.items()):
        if un.get("kind", "op") != "op" or un.get("summon") or not un.get("event"):
            continue
        act = next((x for x in plan["actions"] if x.get("event_id") == un["event"]), {})
        plan["final_layout"].append({"operator": un.get("name") or act.get("operator"), "tile": list(tile),
                                     "maa": gd.to_maa(tile, H) if H else None, "direction": act.get("direction"),
                                     "direction_source": act.get("direction_source")})
    deps = [x for x in plan["actions"] if x["type"] == "deploy" and not x.get("summon")]
    plan["confidence"] = {
        "names": round(sum(1 for x in deps if x.get("operator")) / len(deps), 2) if deps else None,
        "tiles": 1.0 if smap and st["stage_source"] in ("user", "loading", "see") else 0.5,
        "directions": dir_n, "skills": "partial (技能就绪 disappearing; auto skills look the same)",
        "elapsed": "estimated",
        "dp_time": _dp_sources(plan["actions"]),
        "unplaced": len(plan["unplaced"]),
    }
    for c in [x for x in plan["actions"] if x["type"] == "clear_tile"]:
        plan["notes"].append(clear_tile_note(c))
    plan["clear_tile_rule"] = CLEAR_TILE_RULE
    refresh_questions(plan)
    return plan


def token_cards(tr, plan, H):
    """ark #68 token_card events (summon / device cards the user dragged out) -> plan["token_cards"] + one note each.
    Never actions (summons are not written into scripts); one that is the same deploy as a `summon` action says so.
    The key is only added when there are any (plans without them stay as they were)."""
    evs = sorted((e for e in tr.events if e["type"] == "token_card"), key=lambda e: (e["t"] or 0, e["id"]))
    if not evs:
        return
    seq_of = {a.get("event_id"): a["seq"] for a in plan["actions"] if a.get("event_id") is not None}
    out = plan.setdefault("token_cards", [])
    for e in evs:
        tile = e.get("tile")
        trig = dict(e.get("trigger") or {})
        out.append({"event_id": e["id"], "name": e.get("name"), "owner": e.get("owner"),
                    "stage_device": bool(e.get("stage_device")), "tile": tile,
                    "maa": gd.to_maa(tile, H) if (H and tile) else None, "direction": e.get("direction"),
                    "drop": e.get("drop"), "drop_time": e.get("drop_time"), "count_from": e.get("count_from"),
                    "count_to": e.get("count_to"), "count_state": e.get("count_state"), "note": e.get("note"),
                    "elapsed_s": (e.get("trigger") or {}).get("elapsed_s", e.get("game_s")), "dp_time": e.get("dp_time"),
                    "dp_time_source": e.get("dp_time_source"), "dp_time_range": e.get("dp_time_range"),
                    "trigger": trig, "same_as_seq": seq_of.get(e.get("same_as")),
                    "unit_tile": e.get("unit_tile"), "replaced_token": e.get("replaced_token"),
                    "swipe": e.get("swipe")})
        who = (e.get("name") or "召唤物(没认出是哪种)") + (
            "(本关给的装置)" if e.get("stage_device") else ("(%s的)" % e["owner"] if e.get("owner") else ""))
        cnt = {"changed": "卡上次数%s→%s" % (e.get("count_from"), e.get("count_to")),
               "left_bar": "卡离开了部署栏", "unchanged": "卡上次数没变(可能没放成)"}.get(e.get("count_state"),
                                                                                "卡上次数没读到变化")
        extra = []
        if seq_of.get(e.get("same_as")):
            extra.append("= #%d 召唤物" % seq_of[e["same_as"]])
        elif e.get("unit_tile"):
            extra.append("场上 %d,%d 的单位就是它" % tuple(e["unit_tile"]))
        if (e.get("replaced_token") or {}).get("name"):
            extra.append("不是 %s" % e["replaced_token"]["name"])
        plan["notes"].append("召唤物卡部署(用户拖卡, ark #68): %s 击杀%s %s → %s %s, %s%s (召唤物不写进脚本)" % (
            _mmss(trig.get("elapsed_s")), trig.get("kills", "?"), who,
            "%d,%d" % tuple(tile) if tile else "格子看不出",
            ("朝" + e["dir"]) if e.get("dir") else "没有方向拖动", cnt,
            ("; " + "; ".join(extra)) if extra else ""))


# ------------------------------------------------------------------------------------------------ dp clock
def dp_clock_brief(dc):
    """the tracker's dp clock summary without the long log (the plan keeps what a reader needs)."""
    if not dc:
        return None
    keep = ("ok", "reason", "dp0", "dp0_source", "rate", "rate_fit", "observations", "rejected", "spent", "refunds",
            "capped_reads")
    out = {k: dc.get(k) for k in keep if k in dc}
    if dc.get("gains"):
        out["gains"] = [{"amount": g.get("delta"), "why": g.get("why")} for g in dc["gains"]]
    return out


def _dp_sources(actions):
    n = {}
    for a in actions:
        s = (a.get("trigger") or {}).get("dp_time_source") or "none"
        n[s] = n.get(s, 0) + 1
    return n


def dp_txt(trig):
    """'0:15' (dp) / '0:15~' (mixed) / '0:15?' (wall only) / '?'."""
    v = (trig or {}).get("dp_time")
    if v is None:
        return "?"
    return _mmss(v) + {"dp": "", "mixed": "~", "wall": "?"}.get((trig or {}).get("dp_time_source"), "?")


# ------------------------------------------------------------------------------------------------ clear tile
CLEAR_TILE_RULE = "clear_tile/1"


def _needs_clear(dead, name):
    """user rule 2026-11-11 09:20 (pilot_specs_pending/clear_tile_rule.md): the recording shows an operator DIED on
    this tile and this is the first deploy there since -> in a replay the first one may still be alive there.
    Only deaths (a user retreat is its own step).  The same operator again: nothing to clear."""
    if not dead or dead.get("cause") != "death" or dead.get("summon"):
        return False
    return not (name and dead.get("operator") and name == dead["operator"])


def clear_tile_step(seq, dead, name, trigger, for_event_id):
    who = dead.get("operator") or "?%s" % (dead.get("role") or "")
    return {"seq": seq, "type": "clear_tile", "do": "retreat_if_alive", "operator": dead.get("operator"),
            "role": dead.get("role"), "tile": list(dead["tile"]), "maa": dead.get("maa"),
            "trigger": dict(trigger or {}), "for_event_id": for_event_id, "for_operator": name,
            "recorded_death": {"seq": dead.get("seq"), "event_id": dead.get("event_id"),
                               "trigger": dict(dead.get("trigger") or {})},
            "why": "%s died on %d,%d in the recording; if %s is still there when this step comes, retreat %s first, "
                   "wait until the tile is free, then deploy %s (user rule 2026-11-11)" % (
                       who, dead["tile"][0], dead["tile"][1], who, who, name or "the next operator")}


def clear_tile_first(step):
    return {"tile": list(step["tile"]), "if_occupied_by": step.get("operator") or "?%s" % (step.get("role") or ""),
            "do": "retreat", "step": step["seq"], "why": step["why"]}


def clear_tile_note(c):
    return "#%d 先清格: 录像里 %s 在 %d,%d 阵亡, 之后 #%s %s 放在同一格; 复现时如果 %s 还活着, 先撤退再部署" % (
        c["seq"], c.get("operator") or "?", c["tile"][0], c["tile"][1], c.get("for_seq", "?"),
        c.get("for_operator") or "?", c.get("operator") or "?")


def apply_clear_tile_rule(plan):
    """the same rule on an existing plan (older plan.json, or after `merge --place`): insert the missing clear_tile
    steps, renumber seq.  Idempotent.  -> list of steps added"""
    acts = plan.get("actions") or []
    out, added, departed = [], [], {}
    for a in acts:
        if a["type"] == "clear_tile":
            out.append(a)
            continue
        if a["type"] == "deploy" and not a.get("summon") and a.get("tile"):
            dead = departed.pop(tuple(a["tile"]), None)
            has = bool(out) and out[-1]["type"] == "clear_tile" and out[-1].get("tile") == list(a["tile"])
            if _needs_clear(dead, a.get("operator")) and not has:
                c = clear_tile_step(0, dead, a.get("operator"), a.get("trigger"), a.get("event_id"))
                out.append(c)
                added.append((c, a))
        elif a["type"] == "retreat" and not a.get("summon") and a.get("tile"):
            departed[tuple(a["tile"])] = a
        out.append(a)
    for i, a in enumerate(out, 1):
        a["seq"] = i
    for c, a in added:
        c["recorded_death"]["seq"] = next((x["seq"] for x in out if x.get("event_id") ==
                                           c["recorded_death"].get("event_id") and x["type"] == "retreat"), None)
    for x in out:                                          # pointers right after renumbering
        if x["type"] == "clear_tile":
            d = next((y for y in out if y.get("event_id") == x.get("for_event_id") and y["type"] == "deploy"), None)
            if d is not None:
                x["for_seq"] = d["seq"]
                d["clear_tile_first"] = clear_tile_first(x)
    for c, _a in added:
        plan.setdefault("notes", []).append(clear_tile_note(c))
    plan["actions"] = out
    plan["clear_tile_rule"] = CLEAR_TILE_RULE
    return [c for c, _ in added]


def refresh_questions(plan):
    """plan["questions"]: every deploy whose direction was not seen (merge keeps the old autopilot entry there
    until the user answers with `merge --dirs`), plus unplaced cards.  Rebuilt after --dirs / --place."""
    qs = []
    for a in plan.get("actions") or []:
        if a["type"] != "deploy" or a.get("summon"):
            continue
        if a.get("direction_source") in facing.TRUSTED:
            a.pop("question", None)
            continue
        hint = "; 按规则暂记 上" if a.get("direction") == "up" and "暂记" not in (a.get("question") or "") else ""
        hint += ("; 路线热度猜 %s" % gd.DIR_CN.get(a.get("direction_guess"))) if a.get("direction_guess") else ""
        qs.append("#%d %s @%d,%d 朝向没看清 (%s%s): 确认后 `recorder.py merge <plan.json> --dirs \"%d=上|下|左|右\"`"
                  % (a["seq"], a.get("operator") or "?", a["tile"][0], a["tile"][1],
                     a.get("question") or a.get("direction_detail") or "?", hint, a["seq"]))
    for u in plan.get("unplaced") or []:
        if u.get("kind") == "tile_unknown":
            qs.append("%s 的格子没认出 (候选 %s): `recorder.py merge <plan.json> --place \"%s=行,列\"`" % (
                u.get("operator") or "?" + (u.get("role") or ""),
                " ".join("%d,%d" % tuple(c["tile"]) for c in u.get("tile_candidates") or []) or "无",
                u.get("operator") or "名字"))
    plan["questions"] = qs
    return qs


def place_unplaced(plan, spec):
    """spec "机械师=3,7;乌啾=1,8" (行,列 like the recorder's tiles): turn confirmed unplaced deploys into deploy
    actions (name_source/tile_source 'user'), keep action order by time and renumber seq.  -> list of placed"""
    smap = gd.stage_map(plan["stage_name"], plan.get("variant")) if plan.get("stage_name") else None
    H = smap["height"] if smap else (plan.get("map") or {}).get("height")
    placed = []
    for part in re.split(r"[;；]", spec or ""):
        if "=" not in part:
            continue
        nm, _, rc = part.partition("=")
        nm = nm.strip()
        m = re.match(r"^\s*(\d+)\s*,\s*(\d+)\s*$", rc)
        if not m:
            raise ValueError("bad tile %r (want 行,列)" % rc)
        tile = [int(m.group(1)), int(m.group(2))]
        u = next((x for x in plan.get("unplaced", []) if x.get("operator") == nm or
                  ("?" + (x.get("role") or "")) == nm), None)
        if u is None:
            raise ValueError("%s is not in plan.unplaced" % nm)
        op = u.get("operator") if u.get("operator") else None
        maa = gd.to_maa(tile, H) if H else None
        kind = gd.tile_kind(gd.tile_at(smap, maa)) if smap else None
        a = {"seq": 0, "event_id": u.get("event_id"), "type": "deploy", "operator": op, "name_source": "user",
             "role": u.get("role"), "tile": tile, "maa": maa, "tile_kind": gd.KIND_CN.get(kind) if kind else None,
             "tile_source": "user", "direction": None, "direction_source": "unknown",
             "trigger": u.get("trigger") or {}, "cost_paid": u.get("cost_paid")}
        plan["actions"].append(a)
        plan["unplaced"].remove(u)
        placed.append(a)
    plan["actions"].sort(key=lambda a: ((a.get("trigger") or {}).get("elapsed_s") or 0, a["seq"] or 1e9))
    for i, a in enumerate(plan["actions"], 1):
        a["seq"] = i
    apply_clear_tile_rule(plan)
    if "confidence" in plan:
        plan["confidence"]["unplaced"] = len(plan["unplaced"])
    return placed


# ------------------------------------------------------------------------------------------------ copilot
def manual_cast(a):
    return a.get("trigger_mode") not in ("auto", "passive") and bool(a.get("touch_press") or a.get("manual") is True)


def cast_label(a):
    if a.get("trigger_mode") in ("auto", "passive"):
        return "自动触发" if a["trigger_mode"] == "auto" else "被动技能"
    if a.get("touch_press"):
        return "触摸已核对"
    return "手动开技已确认" if manual_cast(a) else "就绪标记消失，按键待核"


def copilot_json(plan):
    acts, opers = [], {}
    for a in plan["actions"]:
        if not a.get("maa"):
            continue
        if a["type"] == "deploy" and a.get("operator") and not a.get("summon"):
            d = (a.get("direction") if a.get("direction_source") in facing.TRUSTED else None) or "none"
            d = d.capitalize()
            x = {"type": "Deploy", "name": a["operator"], "location": a["maa"], "direction": d}
            k = (a.get("trigger") or {}).get("kills")
            if k:
                x["kills"] = k
            acts.append(x)
            sq = next((s for s in plan["squad"] if s["name"] == a["operator"]), {})
            opers.setdefault(a["operator"], {"name": a["operator"], "skill": sq.get("skill") or 1,
                                             "skill_usage": 0})
        elif a["type"] == "skill" and manual_cast(a):
            x = {"type": "Skill", "location": a["maa"]}
            k = (a.get("trigger") or {}).get("kills")
            if k:
                x["kills"] = k
            acts.append(x)
        elif a["type"] == "retreat" and a.get("cause") == "retreat":
            x = {"type": "Retreat", "location": a["maa"]}
            k = (a.get("trigger") or {}).get("kills")
            if k:
                x["kills"] = k
            acts.append(x)
    acts.append({"type": "SkillDaemon"})
    rec = plan["recording"]
    return {"version": 3, "minimum_required": "v4.0.0", "stage_name": plan.get("stage_id") or plan.get("stage_id_guess"),
            "doc": {"title": "%s %s — 实战胜利录像 %s" % (plan["stage_name"], plan["variant"], (rec.get("recorded_at") or "")[:10]),
                    "details": "battle_plans/%s.json; 朝向来源 %s; 仅供回放参考 (肉鸽里由用户手打)" %
                               (plan["stage_name"], plan["confidence"]["directions"])},
            "opers": list(opers.values()), "groups": [], "actions": acts}


# ------------------------------------------------------------------------------------------------ markdown
def grid_text(plan, battlemap=None):
    smap = gd.stage_map(plan["stage_name"], plan["variant"]) if plan.get("stage_name") else None
    if not smap:
        return "(没有地图数据)"
    H, W = smap["height"], smap["width"]
    marks = {}
    for a in plan["actions"]:
        if a["type"] == "deploy" and a.get("tile"):
            marks[tuple(a["tile"])] = a["seq"]
    sym = {"MELEE": "近", "RANGED": "高", "ANY": "栏", None: "■"}
    out = ["      " + "".join("%-3d" % c for c in range(W))]
    for r in range(H - 1, -1, -1):
        row = []
        for c in range(W):
            if (r, c) in marks:
                row.append("%-3s" % ("#%d" % marks[(r, c)] if marks[(r, c)] < 10 else marks[(r, c)]))
                continue
            ch = (battlemap or {}).get("cells", {}).get((r, c))
            if not ch:
                t = smap["tiles"][H - 1 - r][c]
                ch = "蓝" if t["tileKey"] == "tile_end" else ("红" if "start" in t["tileKey"] else sym[gd.tile_kind(t)])
            row.append(ch + " ")
        out.append("行%-2d  " % r + "".join(row))
    return "\n".join(out)


ACT_CN = {"deploy": "部署", "skill": "技能", "retreat": "撤退/离场", "clear_tile": "先清格: 还活着就撤退"}
CAUSE_CN = {"retreat": "撤退", "death": "阵亡", "left_field": "离场(原因不明)", "retreat_summon": "撤回召唤物",
            "clear_tile": "先清格(还活着就撤退)"}
SRC_CN = {"observed": "看到箭头", "no_marker+model": "没箭头=朝上,模型确认", "model": "箭头被挡,模型", "inferred": "推断",
          "old_autopilot": "沿用旧脚本", "unknown": "未知,待确认", "user": "确认", "sprite": "小人图像对比(ark)",
          "drag": "拖动"}


def plan_md(plan, merge_report=None, battlemap=None):
    rec, res = plan["recording"], plan["result"]
    kind = {"emergency": "紧急", "normal": "普通", "boss": "boss", "unknown": "?"}.get(plan["variant"], "?")
    when = (rec.get("recorded_at") or "")[:16].replace("T", " ")
    outcome = {"win": "胜利", "loss": "失败"}.get(res["outcome"], "结果不明")
    L = ["# %s（%s %s，第%s层）— %s %s" % (plan["stage_name"], kind, plan.get("stage_id") or plan.get("stage_id_guess") or "?",
                                         plan.get("floor") or "?", outcome, when), ""]
    L.append("结果：%s/%s 击杀，生命 %s→%s（漏 %s），%s。证据 %s（%s）" % (
        res.get("kills"), res.get("total"), res.get("life_start"), res.get("life_end"), leaks_txt(res),
        plan["run"]["speed"], res.get("evidence_frame"), res.get("settlement_text")))
    sq = " ".join("%s%s" % (s["name"], "(S%s)" % s["skill"] if s.get("skill") else "") for s in plan["squad"])
    L.append("编队：%s" % (sq or "?"))
    L.append("")
    L.append("地图（行0在最下；#数字=部署序号）：")
    L.append("```")
    L.append(grid_text(plan, battlemap))
    L.append("```")
    L.append("")
    L.append("| # | 击杀 | 费用 | 时间 | 费用钟 | 动作 | 干员 | 格 行,列 | MAA [x,y] | 朝向 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|")
    for a in plan["actions"]:
        tr = a.get("trigger") or {}
        act = ACT_CN[a["type"]]
        if a["type"] == "skill" and a.get("skill"):
            act += " S%s" % a["skill"]
        if a["type"] == "skill":
            act += "（" + cast_label(a) + "）"
        if a["type"] == "retreat":
            act = CAUSE_CN.get(a.get("cause"), act)
        if a.get("redeploy"):
            act += "(再部署)"
        if a.get("clear_tile_first"):
            act += "(先清格 #%s)" % a["clear_tile_first"].get("step", "?")
        if a["type"] == "clear_tile":
            act = ACT_CN["clear_tile"] + (" → #%s" % a.get("for_seq") if a.get("for_seq") else "")
        if a.get("summon"):
            act = "召唤物" if a["type"] == "deploy" else CAUSE_CN.get(a.get("cause"), "召唤物离场")
        name = a.get("operator") or ("?%s" % (a.get("role") or "") + ("(候选 %s)" % "/".join(a["name_candidates"])
                                                                         if a.get("name_candidates") else ""))
        d = ""
        if a["type"] == "deploy":
            d = "%s%s（%s）" % (gd.DIR_CN.get(a.get("direction"), "?"),
                               "" if a.get("direction_source") in facing.TRUSTED or not a.get("direction") else "?",
                               SRC_CN.get(a.get("direction_source"), "?"))
        L.append("| %d | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            a["seq"], tr.get("kills", "?"), tr.get("cost", "?"), _mmss(tr.get("elapsed_s")), dp_txt(tr), act, name,
            "%d,%d" % tuple(a["tile"]), "[%d,%d]" % tuple(a["maa"]) if a.get("maa") else "", d))
    L.append("")
    L.append("时间 = 墙钟×倍速估算；费用钟 = 费用计时器（按费用算的游戏秒，暂停/拖卡慢放都不算；~ = 一侧读数稀疏，"
             "? = 费用到 99 上限或没读数，只能按墙钟推）。复现时击杀数是主触发，费用钟只作参考。")
    L.append("")
    L.append("ark 回放写法（只供参考，用户自己打时不能执行）：`%s`" % ark_script(plan))
    L.append("")
    if plan.get("questions"):
        L.append("待确认（没确认的朝向不会写进脚本，那一格保留旧脚本条目）：")
        for q in plan["questions"]:
            L.append("- %s" % q)
    L.append("朝向确认：（用户填，例如 `#1 右`；填了以后跑 `python -I recorder.py merge <plan.json> --dirs \"1=右\"` 重写脚本）")
    if merge_report:
        L.append("")
        L.append("MAA 文件：%s" % merge_report.get("summary", ""))
    if plan.get("notes"):
        L.append("")
        L.append("备注：")
        for n in plan["notes"]:
            L.append("- %s" % n)
    L.append("")
    L.append("置信度：%s" % json.dumps(plan.get("confidence"), ensure_ascii=False))
    return "\n".join(L) + "\n"


def ark_script(plan):
    out, last_k = [], 0
    for a in plan["actions"]:
        if a["type"] == "skill" and not manual_cast(a):
            continue
        k = (a.get("trigger") or {}).get("kills") or 0
        if k > last_k:
            out.append("waitkill %d" % k)
            last_k = k
        if a["type"] == "deploy" and a.get("operator") and not a.get("summon"):
            out.append("deploy %s %d,%d %s" % (a["operator"], a["tile"][0], a["tile"][1],
                                              gd.DIR_CN.get(a.get("direction"), "?")
                                              if a.get("direction_source") in facing.TRUSTED else "?"))
        elif a["type"] == "skill":
            out.append("skill %d,%d" % tuple(a["tile"]))
        elif a["type"] == "retreat" and a.get("cause") == "retreat":
            out.append("retreat %d,%d" % tuple(a["tile"]))
        elif a["type"] == "clear_tile":
            out.append("retreat_if_alive %d,%d %s" % (a["tile"][0], a["tile"][1], a.get("operator") or "?"))
    return "; ".join(out)


def leaks_txt(res):
    """「0（只按生命读数，未核实）」 for a recorder 0: life / HUD unchanged is not proof that nothing leaked."""
    lk = res.get("leaks")
    if lk is None:
        return "?"
    if lk == 0 and res.get("zero_leak_verified") is not True:
        return "0（只按生命读数，未核实）"
    return lk


def handover_text(plan):
    """one block the pilot can paste into its formation handover (站位参考 from the user's own win)."""
    deps = [a for a in plan["actions"] if a["type"] == "deploy" and not a.get("summon")]
    parts = []
    for a in deps:
        ct = a.get("clear_tile_first")
        parts.append("%s%s%s@%d,%d%s" % ("(先撤还活着的%s) " % ct.get("if_occupied_by") if ct else "",
                                       "再" if a.get("redeploy") else "", a.get("operator") or "?" + (a.get("role") or ""),
                                       a["tile"][0], a["tile"][1], gd.DIR_CN.get(a.get("direction"), "?")
                                       if a.get("direction_source") in facing.TRUSTED else "?"))
    sk = [a for a in plan["actions"] if a["type"] == "skill" and a.get("trigger_mode") not in ("auto", "passive")]
    res = plan["result"]
    s = "你上次赢这关（%s，%s/%s 击杀，漏 %s）: %s" % ((plan["recording"].get("recorded_at") or "")[:10],
                                              res.get("kills"), res.get("total"), leaks_txt(res),
                                              " → ".join(parts))
    if plan.get("unplaced"):
        s += "（另有 %s 位置没认出）" % "、".join(u.get("operator") or "?" + (u.get("role") or "")
                                        for u in plan["unplaced"])
    if sk:
        casts = []
        for a in sk:
            trigger = a.get("trigger") or {}
            detail = "击杀%s，%s" % (trigger.get("kills", "?"), cast_label(a))
            if trigger.get("dp_time_source") in ("mixed", "dp") and trigger.get("dp_time") is not None:
                detail += "，费用钟约 " + dp_txt(trigger)
            casts.append("%s(%s)" % (a.get("operator") or "%d,%d" % tuple(a["tile"]), detail))
        s += "；技能记录: " + ", ".join(casts)
    return s


# ------------------------------------------------------------------------------------------------ files
def _dump(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(obj, ensure_ascii=False, indent=2, default=_jsonable) + "\n")
    os.replace(tmp, path)


def _jsonable(o):
    if isinstance(o, (set, tuple)):
        return list(o)
    return str(o)


def write_plan_files(plan, plans_dir=PLANS_DIR, battlemap=None, merge_report=None):
    """<stage>.<YYYYMMDD-HHMM>.json/.md (never overwritten) + <stage>.json/.md (= latest win, with attempts[])
    + <stage>.copilot.json.  -> dict of paths.  Refuses anything but a confirmed win."""
    if not confirmed_win(plan):
        raise NotAConfirmedWin("battle_plans are written for confirmed wins only (%s)" % (plan.get("result") or {}))
    os.makedirs(plans_dir, exist_ok=True)
    stage = plan["stage_name"]
    when = plan["recording"].get("recorded_at") or _dt.datetime.now().astimezone().isoformat()
    stamp = re.sub(r"[^0-9]", "", when[:16])
    stamp = stamp[:8] + "-" + stamp[8:12]
    dated = os.path.join(plans_dir, "%s.%s.json" % (stage, stamp))
    n = 1
    while os.path.exists(dated):
        n += 1
        dated = os.path.join(plans_dir, "%s.%s_%d.json" % (stage, stamp, n))
    _dump(dated, plan)
    md = plan_md(plan, merge_report, battlemap)
    with open(dated[:-5] + ".md", "w", encoding="utf-8", newline="\n") as f:
        f.write(md)
    main = os.path.join(plans_dir, stage + ".json")
    attempts = []
    if os.path.exists(main):
        try:
            with open(main, encoding="utf-8") as f:
                attempts = json.load(f).get("attempts", [])
        except (OSError, ValueError):
            attempts = []
    attempts.append({"file": os.path.basename(dated), "outcome": plan["result"]["outcome"],
                     "recorded_at": plan["recording"].get("recorded_at"), "leaks": plan["result"].get("leaks")})
    best = dict(plan)
    best["best"] = os.path.basename(dated)
    best["attempts"] = attempts
    _dump(main, best)
    with open(os.path.join(plans_dir, stage + ".md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(md)
    cop = os.path.join(plans_dir, stage + ".copilot.json")
    _dump(cop, copilot_json(plan))
    return {"dated": dated, "dated_md": dated[:-5] + ".md", "main": main, "md": os.path.join(plans_dir, stage + ".md"),
            "copilot": cop}


def update_index(plan, paths, plans_dir=PLANS_DIR, merge_report=None):
    """battle_plans/index.json (+ index.md): one entry per stage with the user's winning layout as handover text.
    The pilot reads index.json[stages][<stage>].handover to add a 站位参考 line at the formation handover."""
    if not confirmed_win(plan):
        raise NotAConfirmedWin("the index lists confirmed wins only")
    p = os.path.join(plans_dir, "index.json")
    idx = {"format": "blackflow-battle-plans-index/1", "stages": {}}
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                idx = json.load(f)
            if not isinstance(idx, dict):
                raise ValueError("index.json is not an object")
        except (OSError, ValueError):
            # keep the unreadable file instead of silently dropping every other stage's entry
            os.replace(p, p + ".corrupt-" + _dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
            idx = {"format": "blackflow-battle-plans-index/1", "stages": {}}
    idx.setdefault("stages", {})
    idx["updated"] = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
    idx["how_to_use"] = ("pilot: at the formation handover of stage S, if stages[S] exists, print stages[S].handover "
                         "as 站位参考 (the user's own winning layout); details in stages[S].plan / .md")
    idx["stages"][plan["stage_name"]] = {
        "outcome": plan["result"]["outcome"], "recorded_at": plan["recording"].get("recorded_at"),
        "variant": plan["variant"], "stage_id": plan.get("stage_id") or plan.get("stage_id_guess"),
        "floor": plan.get("floor"), "squad": [s["name"] for s in plan["squad"]],
        "skills": {s["name"]: s["skill"] for s in plan["squad"] if s.get("skill")},
        "handover": handover_text(plan),
        "layout": [{"operator": a.get("operator"), "tile": a["tile"], "maa": a.get("maa"), "direction": a.get("direction"),
                    "direction_source": a.get("direction_source"), "kills": (a.get("trigger") or {}).get("kills")}
                   for a in plan["actions"] if a["type"] == "deploy" and not a.get("summon")],
        "plan": os.path.basename(paths["main"]), "md": os.path.basename(paths["md"]),
        "dated": os.path.basename(paths["dated"]),
        "autopilot": (merge_report or {}).get("summary"),
    }
    _dump(p, idx)
    L = ["# 黑流树海 实战胜利站位索引（battlerec 自动生成，勿手改）", "",
         "pilot 交接时按关卡名读 index.json 的 `handover` 当「站位参考」。", ""]
    for s, e in sorted(idx["stages"].items()):
        L.append("## %s  (%s, %s)" % (s, e.get("variant"), (e.get("recorded_at") or "")[:16]))
        L.append(e["handover"])
        L.append("详情：%s；脚本：%s" % (e["md"], e.get("autopilot") or "未合并"))
        L.append("")
    with open(os.path.join(plans_dir, "index.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L))
    return p
