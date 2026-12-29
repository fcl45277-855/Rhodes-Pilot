"""Resume a confirmed double-cast on an interrupted, already matched first-floor replay."""
from . import autoreplay as ar, battleflow as bf, engine, state, types as T


def checkpoint(st, rp, n, bs, *, spent_window=False):
    rec = st.flags.get("auto_replay_last") or {}
    attempted = n + int(spent_window)
    if (rec.get("outcome") != "handover" or not 1 <= n < len(rp.steps)
            or rec.get("done") != [s.label() for s in rp.steps[:attempted-1]]
            or not rec.get("why","").startswith(rp.steps[attempted-1].label()+":")):
        raise ar.ReplayRefused("中断记录与玩家确认的步骤不符。")
    prev, nxt = rp.steps[n-1:n+1]
    if (prev.kind != "skill" or nxt.kind != "skill" or prev.operator != nxt.operator
            or prev.tile != nxt.tile or "time" not in nxt.trigger or "time" not in prev.trigger
            or any(s.kind != "deploy" for s in rp.steps[:n-1])):
        raise ar.ReplayRefused("只支持开场部署后连续两次释放同一技能的中断点。")
    now = ar.Runner.clock_t(bs)
    if spent_window:
        # The second press was already sent. Never spend another charge to resolve an ambiguous result.
        later = rp.steps[n+1] if n+1 < len(rp.steps) else None
        if (rec.get("confirmed_skill") != n or not later or later.kind != "skill"
                or later.operator == nxt.operator or "time" not in later.trigger
                or not any(s in rec["why"] for s in ("面板关了但这个单位头上还是技能就绪","未核实充能消耗"))
                or now is None or not nxt.trigger["time"]+2 < now < later.trigger["time"]-3):
            raise ar.ReplayRefused("无法核实已尝试的第二次技能或下一步时间。")
    if (not bs.get("paused") or bs.get("panel") or bs.get("stage") != rec["stage"]
            or bs.get("speed") != "2X" or not (bs.get("clock") or {}).get("exact")
            or now is None or (not spent_window and not prev.trigger["time"] <= now <= nxt.trigger["time"]+2)
            or ar._int(bs.get("life")) != (st.life or 0)+(st.shield or 0)):
        raise ar.ReplayRefused("暂停画面、关卡、生命或费用时钟不符合原实录。")
    units = {(u["r"],u["c"]):u for u in bs.get("units",[]) if u.get("sure") and not u.get("unseen")}
    for s in rp.steps[:n-1]:
        if s.card not in rp.required:
            continue
        u = units.get(tuple(s.tile),{})
        if u.get("name") != s.card or u.get("facing") != s.direction:
            raise ar.ReplayRefused(f"{s.card} 的格位或朝向未核实。")
    caster = units.get(tuple(nxt.tile),{})
    if caster.get("name") != nxt.operator or not (spent_window or caster.get("ready")):
        raise ar.ReplayRefused("未确认同一干员还有下一次技能可用。")
    return now


def final_pair(st,rp,n,bs):
    """A no-charge skill missed immediately before a timed summon. Both must still be available."""
    rec = st.flags["auto_replay_last"]
    cast, summon = rp.steps[-2:]
    now = ar.Runner.clock_t(bs)
    skipped = rec.get("unverified_skills",[])
    units = {(u["r"],u["c"]):u for u in bs.get("units",[])}
    owner = units.get(tuple(cast.tile),{})
    # Only the already-authorized 卡达 S2 is a sustained, non-toggle cast here.
    if (rec.get("stage") != "急不可耐" or rec.get("confirmed_skill")!=n
            or rec.get("outcome")!="handover" or not rec["why"].startswith(cast.label()+":")
            or "还是技能就绪" not in rec["why"] or skipped not in ([],[n+1])
            or rec["done"]!=[s.label() for s in rp.steps[:-2] if s.n not in skipped]
            or cast.kind!="skill" or cast.operator!="卡达" or summon.kind!="deploy"
            or summon.card!="结构性原理" or tuple(summon.tile) in units
            or not bs.get("paused") or bs.get("panel") or bs.get("stage")!=rec["stage"]
            or not (bs.get("clock") or {}).get("exact") or now is None
            or abs(summon.trigger["time"]-now)>.55 or now<=cast.trigger["time"]
            or bs.get("speed")!="2X" or ar._int(bs.get("life"))!=(st.life or 0)+(st.shield or 0)
            or not owner.get("ready") or not owner.get("sure") or owner.get("name")!=cast.operator
            or owner.get("skill")!="就绪" or not any(b.get("token")==summon.card and b.get("state")=="可放"
                  and b.get("owner")==summon.operator and b.get("cost",999)<=(ar._int(bs.get("cost")) or 0)
                  for b in bs.get("bar",[]))):
        raise ar.ReplayRefused("最后两步的时钟、干员就绪状态或召唤位置不匹配。")
    for s in rp.steps[:n-1]:
        if s.kind=="deploy" and s.card in rp.required:
            unit=units.get(tuple(s.tile),{})
            if not unit.get("sure") or unit.get("name")!=s.card or unit.get("facing")!=s.direction:
                raise ar.ReplayRefused("当前阵容不符合原实录。")
    return now


def verified_opening(rec):
    if rec.get("features") != []:
        return False
    if "verified_layout" not in rec:
        return rec.get("empty_layout_verified") is True
    return (rec["verified_layout"] == "empty"
            or (rec["verified_layout"] == ar.UPPER_BOX_LAYOUT and ar.upper_box_plan(rec)))


def _matched_replay(client, run_id, log):
    from guide import session_state
    path = str(T.LIVE_STATE_PATH)
    st = state.load_state(path,mode="live")
    if st.run_id != run_id or st.ended or not client.opening_replay_enabled or st.floor != 1:
        raise ar.ReplayRefused("只允许同一局、已开启一层回放的暂停战斗。")
    thread = session_state.bind(st)
    if thread and thread.get("host") and thread["host"] != session_state.host_stamp(thread["id"]):
        raise ar.ReplayRefused("请回到原对话续打。")
    env = engine.Env(client,st,T.PilotConfig(),mode="live",state_path=path,pd=engine.load_pd(),printer=log)
    rec = st.flags.get("auto_replay_last") or {}
    stage, variant = rec.get("stage"),rec.get("variant")
    pb = ar._playbook(stage,variant,rec.get("plan"))
    if (not pb or pb["recording"] not in ar._verified_plans(bf) or rec.get("plan") != pb["plan_file"]
            or not verified_opening(rec)
            or stage != st.flags.get("battle_stage")
            or st.flags.get("battle_stage_floor") != 1 or variant != "normal"
            or st.flags.get("battle_emergency") is not False or st.flags.get("battle_kind_text")!="作战"):
        raise ar.ReplayRefused("本次回放没有可续用的普通关授权或开局布局核对记录。")
    entries,why = ar.personal_candidates(env,None,{"stage":stage},variant,pb)
    if len(entries)!=1:
        raise ar.ReplayRefused(why or "未找到唯一的已授权实录。")
    rp,why = ar.build_replay(entries[0])
    if not rp:
        raise ar.ReplayRefused(why)
    return st, env, rec, pb, rp


def opening_cost_checkpoint(st, rp, bs):
    """Only the untouched, paused first deployment can be retried after a DP shortfall."""
    rec = st.flags.get("auto_replay_last") or {}
    first = rp.steps[0]
    now = ar.Runner.clock_t(bs)
    cost = ar._int(bs.get("cost"))
    cards = [c for c in bs.get("bar", []) if c.get("name") == first.card]
    need = ar._int(cards[0].get("cost")) if len(cards) == 1 else None
    if (first.kind != "deploy" or first.operator != first.card or "time" not in first.trigger
            or rec.get("outcome") != "handover" or rec.get("done") != []
            or not rec.get("why", "").startswith(first.label()+": 没放下")
            or not bs.get("paused") or bs.get("panel") or bs.get("units") != []
            or not bs.get("in_battle") or bs.get("stage") != rec.get("stage")
            or bs.get("speed") != "1X" or ar._int(bs.get("kills")) != 0
            or not (bs.get("clock") or {}).get("exact") or now is None
            or abs(now - first.trigger["time"]) > 1.5
            or ar._int(bs.get("life")) != (st.life or 0)+(st.shield or 0)
            or cost is None or need is None or not 0 <= cost < need <= 99 or need-cost > 5
            or cards[0].get("raised") or cards[0].get("state") != "费用不够"
            or not set(rp.required).issubset({c.get("name") for c in bs.get("bar", [])})):
        raise ar.ReplayRefused("没有确认首步因费用不足未落地，保留暂停。")
    return now, cost, need, bs["kills"]


def resume_opening_cost(client, run_id, log):
    """Attach only to the original pilot's read-only handover wait. It owns settlement and persistence."""
    st, env, rec, pb, rp = _matched_replay(client, run_id, log)
    runner = ar.Runner(env, rp)
    one, two = [opening_cost_checkpoint(st, rp, runner.state(fast=False) or {}) for _ in range(2)]
    if one != two:
        raise ar.ReplayRefused("复读期间战斗已变化。")
    runner.life0 = (st.life or 0)+(st.shield or 0)
    log(f"[续打] {rec['stage']} 首步尚未落地，费用 {two[1]}/{two[2]}。恢复后等实际卡片可放。")
    try:
        text = runner.send(f"tap {ar.PAUSE_XY[0]},{ar.PAUSE_XY[1]}", timeout=15)
        if ar.fail_text(text):
            raise ar.ReplayRefused(ar.fail_text(text))
        runner.timeline()
        runner.watch_to_end()
    except ar._BattleOver:
        log(f"[续打] 战斗画面已结束，完成 {len(runner.done)}/{len(rp.steps)} 步，原会话核对结算。")
    except Exception:
        log(runner.pause())
        log(f"[续打] 已完成 {runner.done}")
        raise


def resume_skill(client, run_id, n, log, *, attempted=False):
    st, env, rec, pb, rp = _matched_replay(client, run_id, log)
    stage, path = rec["stage"], str(T.LIVE_STATE_PATH)
    if attempted and (n != 5 or pb["plan_file"] != "急不可耐_20261204.json"
                      or "褐果: 已点一次，未核实充能消耗" not in rec.get("why","")
                      or rec.get("confirmed_skill") or rec.get("unverified_skills")):
        raise ar.ReplayRefused("没有可跳过的单次点击记录。")
    runner = ar.Runner(env,rp)
    reads = [runner.state(fast=False),runner.state(fast=False)]
    if attempted:
        # The ready diamond blinks while paused. Require two consecutive
        # positive reads, without accepting a clock or kill count change.
        def blinking(frame):
            return any(u.get("name")=="褐果" and u.get("skill")=="就绪" and not u.get("ready")
                       for u in frame.get("units",[]))
        original = reads[0] or {}
        for _ in range(6):
            if not any(blinking(frame or {}) for frame in reads):
                break
            if not all(frame and frame.get("paused") and not frame.get("panel")
                       and frame.get("kills")==original.get("kills") and frame.get("stage")==stage
                       and (frame.get("clock") or {}).get("exact")
                       and runner.clock_t(frame)==runner.clock_t(original) for frame in reads):
                raise ar.ReplayRefused("复核期间战斗状态已变化。")
            reads = [reads[1],runner.state(fast=False)]
    spent = rec.get("confirmed_skill")==n
    final = spent and rec.get("why","").startswith(rp.steps[-2].label()+":")
    times = [final_pair(st,rp,n,bs or {}) if final else checkpoint(st,rp,n,bs or {},spent_window=spent)
             for bs in reads]
    if abs(times[1]-times[0])>.2 or reads[0].get("kills")!=reads[1].get("kills"):
        raise ar.ReplayRefused("战斗仍在变化。")
    runner.life0 = ar._int(reads[-1]["life"])
    cursor = n + int(spent)
    runner.done = list(rec["done"]) if final else [s.label() for s in rp.steps[:n]]
    if spent and not final:
        rec["unverified_skills"] = [cursor]
        log(f"[续打] 第 {cursor} 步已点击，效果未核实，时间已过，不重复操作。")
    if attempted:
        runner.done = list(rec["done"])
        rec["unverified_skills"] = [n]
        log(f"[续打] {stage} · 费用时钟 {times[-1]:.1f} · 第 {n} 步已点击，效果未核实，从下一步继续。")
    elif final:
        log(f"[续打] {stage} · 费用时钟 {times[-1]:.1f} · 卡达仍然就绪，暂停中部署末次召唤物后开技能。")
    else:
        log(f"[续打] {stage} · 费用时钟 {times[-1]:.1f} · 玩家确认第 {n} 步技能已释放，继续第 {cursor+1} 步。")
    rec.update(outcome="resuming", done=runner.done)
    if not attempted:
        rec["confirmed_skill"] = n
    state.save_state(st,path)
    try:
        if final:
            cast, summon = rp.steps[-2:]
            runner.do_deploy(summon,times[-1])
            runner.done.append(summon.label())
            text = runner.send(ar.ark_script(cast),timeout=30)
            if ar.fail_text(text) or "开技能" not in text:
                raise ar.ReplayRefused("未能确认卡达技能。")
            runner.done.append(cast.label())
        else:
            text = runner.send(f"tap {ar.PAUSE_XY[0]},{ar.PAUSE_XY[1]}",timeout=15)
            if ar.fail_text(text):
                raise ar.ReplayRefused(ar.fail_text(text))
            current = runner.state(fast=False)
            if not current or current.get("paused") or current.get("stage") != stage:
                raise ar.ReplayRefused("未确认战斗已恢复。")
            runner.timeline(completed=cursor, skipped=rec.get("unverified_skills",()))
        runner.watch_to_end()
    except ar._BattleOver:
        _,page = engine.observe_and_classify(env)
        if page.scene in ("in_battle","battle_paused","battle_menu"):
            log(runner.pause())
            raise ar.ReplayRefused("战斗画面未结束，已停止。")
    except Exception as exc:
        log(runner.pause())
        rec.update(outcome="handover", why=str(exc), done=runner.done)
        state.save_state(st,path)
        raise
    result = bf.wait_battle(env,bf.BattleSettings(mode="user",recorder=False),battle_seen=True)
    bf.after_battle(st,result)
    rec.update(outcome="ended" if result.kind=="ended" else result.kind,done=runner.done)
    state.save_state(st,path)
    log(f"[续打] {result.message}")
    if result.kind != "ended":
        raise ar.ReplayRefused("等待结算未完成，暂停。")
