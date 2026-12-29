"""Per-unit facing decision from the vision worker's per-frame marker reads (stdlib only).

User rule (2026-11-10): 「可以用每个角色底下的光标识别朝向」「左右下都能看的很清楚，都没有就是朝上」 — every deployed
operator has a direction marker under its feet; left / right / down arrowheads are clearly visible; no arrowhead
means UP (that arrowhead sits behind the body).

decide(obs) with obs = one unit's frames (vision.analyze tile records + "t"), taken >= 1 s after its card left:
  1. arrowheads in clean frames, one direction holding >= 70% of them   -> that direction, source `observed`
     (confidence high with >= 2 votes)
  2. no arrowhead in >= 3 clean, UNOCCLUDED frames and MAA deploy_direction_cls says 上 (p >= 0.6) in the majority
     of them                                                            -> UP, source `no_marker+model`
  3. anything else                                                      -> source `unknown` + a question (never
     written into the autopilot as a fact); when MAA's model consistently says L / R / D (>= 2 frames, >= 60%)
     the question carries it as a hint (`hint`)
v2.1 (EVAL_REPORT.md): a frame whose marker core another unit covers (vision `occluded` >= 0.3: its HP bars,
or its body when it stands right in front, less than 0.65 tw lower) does not vote "no arrowhead" and its MAA read is
not used; and MAA alone no longer decides L / R / D (`model` was 1 of 3 right: 哀悼铁腕 2,9 left; 永无安宁 run 7
7,7 down and 6,7 right both came out 左 with the markers hidden behind / under the neighbour).
Measured on fixtures/facing_labels.tsv (probes/eval_v2.py): arrowhead calls 100% precise, per-unit decisions right
or asked incl. the two UP units (急不可耐 2,5 / 取景胜地 2,2) and `unknown` for 灌水贤者 2,3 (grass).
v2.2b (LIVE_RUN_GAPS #42, user 2026-11-11 「她是特殊干员，浮空时不显示箭头，她小人的图像就是朝右的」): operators in
NO_MARKER_OPS (凯尔希·思衡托) show no marker while floating, so "no arrowhead" says nothing about UP for them: rule 2
and the MAA L/R/D hint are off (MAA said 左 for her right-facing sprite, 永无安宁 6,7); an arrowhead seen still counts.
Their facing comes from ark's sprite source `右(小人图像:和记住的同名干员对比)` (ark update #10 §14), else it is asked.
ark facing sources (`朝向(…)` line, ark #7 / #10): `箭头` arrowhead; `小人图像:…` sprite compared with the remembered
same operator (source `sprite`, trusted when sure and stable); `没看到箭头` without `?` = ark's UP with the model also
saying back view (P(上) >= 0.5); `模型…` / any `?` = needs confirmation (a hint in the question, never a decision).
"""
OCCLUDED = 0.3                      # = vision.OCCLUDED (facing.py stays stdlib-only)
DIR4 = ("右", "下", "左", "上")
CN_EN = {"右": "right", "下": "down", "左": "left", "上": "up"}
EN_CN = {v: k for k, v in CN_EN.items()}
TRUSTED = ("observed", "no_marker+model", "model", "user", "sprite", "drag")   # drag: the user's deploy swipe (dragface)
MIN_GAP_S = 1.0                     # the deploy flash hides the marker right after the drop
# operators with no direction marker in some states: "no arrowhead" is no evidence of UP for them (#42)
NO_MARKER_OPS = {"凯尔希·思衡托": "浮空(开技能)时脚下不显示箭头"}


def no_marker_op(name):
    return bool(name) and name in NO_MARKER_OPS


def ark_src_kind(src):
    """ark `朝向` token source -> arrow | sprite | noarrow | model | other"""
    src = src or ""
    if src.startswith("箭头"):
        return "arrow"
    if src.startswith("小人图像"):
        return "sprite"
    if src.startswith("没看到箭头"):
        return "noarrow"
    if src.startswith("模型"):
        return "model"
    return "other"


def _top(p):
    i = max(range(4), key=lambda k: p[k])
    return DIR4[i], p[i]


def decide(obs, name=None):
    """-> {"dir": right|left|down|up|None, "source": ..., "confidence": high|medium|low|None,
    "arrows": {dir: n}, "clean": n, "noarrow": n, "maa": {dir: n}, "question": str|None}
    Frames flagged `early` (< 1 s after the card left: the deploy flash) vote only with an arrowhead: the flash can
    hide a marker but never draws one (灌水贤者 阿米娅 2,5: her one clean frame came 0.03 s after the card read)."""
    clean = [o for o in obs if o.get("clean")]
    arrows = {}
    for o in obs:                                   # arrowheads also through grass / flash (vision `arrow_ok`)
        if o.get("arrow") and (o.get("clean") or o.get("arrow_ok")):
            arrows[o["arrow"]] = arrows.get(o["arrow"], 0) + 1
    noarrow = [o for o in clean if not o.get("arrow") and not o.get("early")
               and (o.get("occluded") or 0) < OCCLUDED]
    maa = {}
    maa_sure = []
    for o in noarrow:
        if o.get("maa"):
            d, p = _top(o["maa"])
            maa[d] = maa.get(d, 0) + 1
            maa_sure.append((d, p))
    out = {"clean": len(clean), "noarrow": len(noarrow), "arrows": arrows, "maa": maa, "question": None}
    n_arrow = sum(arrows.values())
    if n_arrow:
        best = max(arrows, key=arrows.get)
        if arrows[best] >= 0.7 * n_arrow:
            out.update(dir=CN_EN[best], source="observed", confidence="high" if arrows[best] >= 2 else "medium")
            return out
        out.update(dir=None, source="unknown", confidence=None,
                   question="脚下箭头前后不一致 %s: 请确认朝向" % " ".join("%s×%d" % kv for kv in arrows.items()))
        return out
    if no_marker_op(name):
        # #42: no marker while floating -> neither "no arrowhead = UP" nor MAA's guess (it read her mirrored)
        out.update(dir=None, source="unknown", confidence=None, no_marker_op=True,
                   question="%s %s, 没看到箭头不等于朝上 (%d 张干净画面没箭头); 以 ark 的小人图像对比或你的确认为准, 请确认朝向"
                   % (name, NO_MARKER_OPS[name], len(noarrow)))
        return out
    if len(noarrow) >= 3 and maa_sure:
        ups = sum(1 for d, p in maa_sure if d == "上" and p >= 0.6)
        if ups * 2 > len(noarrow):
            out.update(dir="up", source="no_marker+model", confidence="high" if ups >= 5 else "medium")
            return out
    lrd = [d for d, _ in maa_sure if d != "上"]
    hint = None
    if len(lrd) >= 2:
        best = max(set(lrd), key=lrd.count)
        if lrd.count(best) >= 2 and lrd.count(best) >= 0.6 * len(maa_sure):
            hint = CN_EN[best]                      # MAA alone is a hint for the question, never a decision
    occl = sum(1 for o in clean if not o.get("arrow") and (o.get("occluded") or 0) >= OCCLUDED)
    if occl:
        out["occluded"] = occl
    if hint:
        out["hint"] = hint
    if not clean:
        why = "没有干净的画面(草丛/特效/被遮挡/检测框弱)"
    elif not noarrow and occl:
        why = "%d 张画面里脚下标记被旁边的单位(身体/血条)挡住" % occl
    else:
        why = "%d 张干净画面都没看到箭头, 但模型不确定 (%s)" % (len(noarrow), " ".join("%s×%d" % kv for kv in maa.items())
                                                 or "无模型读数")
    tentative = "up" if len(noarrow) >= 3 and not hint else None
    out.update(dir=tentative, source="unknown", confidence=None,
               question="朝向不确定: %s; %s, 请确认" % (
                   why, ("MAA 模型猜 %s (只作参考)" % EN_CN[hint]) if hint else
                   ("按规则(没箭头=朝上)暂记 上" if tentative else "暂记 ?")))
    return out


def unit_observations(records, tile, t_from, t_to):
    """records: [(t, vision result)] -> this tile's normal-view frames in [t_from, t_to) (t_from = the read where
    the card had left); frames < t_from + MIN_GAP_S are marked `early` (arrowheads only)."""
    key = "%d,%d" % tuple(tile)
    out = []
    for t, res in records:
        if t is None or t < t_from - 0.01 or t >= t_to:
            continue
        if (res or {}).get("view") != "normal":
            continue
        rec = (res.get("tiles") or {}).get(key)
        if rec:
            o = dict(rec)
            o["t"] = t
            if t < t_from + MIN_GAP_S:
                o["early"] = True
            out.append(o)
    return out


ARK_MIN_READS = 3
ARK_SPRITE_MIN = 2


def _stable(votes, n_min, share=0.8):
    n = sum((votes or {}).values())
    if n >= n_min:
        best = max(votes, key=votes.get)
        if best in CN_EN and votes[best] >= share * n:
            return best, votes[best]
    return None


def ark_facing(ev):
    """ark's own `朝向` line is weak evidence (its chevron() misses dim / shield arrowheads and its UP / model
    verdicts include tokens): used only when no frame of this unit was analysed, and only a stable arrowhead verdict
    (箭头 in >= 3 reads, one direction >= 80% of them) -> observed ("ark箭头×n").  ark #7: a sure `上(没看到箭头)`
    (ark's model also says back view) in >= 3 reads -> UP as no_marker+model, never for NO_MARKER_OPS."""
    b = _stable(ev.get("ark_arrow_dirs"), ARK_MIN_READS)
    if b:
        return CN_EN[b[0]], "observed", "ark箭头×%d" % b[1]
    sp = ark_sprite(ev)
    if sp:
        return sp
    up = ev.get("ark_noarrow_up") or 0
    other = sum((ev.get("ark_sprite_dirs") or {}).values()) + sum((ev.get("ark_arrow_dirs") or {}).values())
    if up >= ARK_MIN_READS and not other and not no_marker_op(ev.get("name")):
        return "up", "no_marker+model", "ark没看到箭头×%d" % up
    return None


def ark_sprite(ev):
    """ark #10 sprite source `右(小人图像:和记住的同名干员对比)` (sure, >= 2 reads, one direction >= 80 %) -> (dir,
    "sprite", detail).  The preferred source for NO_MARKER_OPS; for the others it fills in when the frames did not
    decide (never against arrowheads the frames saw)."""
    b = _stable(ev.get("ark_sprite_dirs"), ARK_SPRITE_MIN)
    if b:
        return CN_EN[b[0]], "sprite", "ark小人图像×%d" % b[1]
    return None


def ark_unsure_hint(ev):
    """ark's `?` verdicts (`左?(模型:小人是正面不是背面,箭头被挡住)`) -> a hint text for the question, or None."""
    votes = ev.get("ark_unsure") or {}
    if not votes:
        return None
    best = max(votes, key=votes.get)
    return "ark 猜 %s ×%d (待确认)" % (best, votes[best])
