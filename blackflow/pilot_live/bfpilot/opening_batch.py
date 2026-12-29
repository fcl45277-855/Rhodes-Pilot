"""One explicit agent choice, bound to the current six-hope opening only."""
from dataclasses import dataclass

from . import types as T

COMBO = "坚不可摧"
DESC = "重装、术师、医疗招募券各一张"
PLAN = (("重装招募券", "机械师", 2), ("术师招募券", "卡达", 0), ("医疗招募券", "诺威尔", 2))
LABEL = "整套开局 · 坚不可摧 → 机械师2、卡达0、诺威尔2（共4希望，留2）→ 进入探索，遇临招或不符重选"


def requested_setting(page, ctx, eligible):
    """Only honor explicit settings, never a fallback squad or a nearby difficulty."""
    st = ctx.state
    if (len(eligible) != 1 or st.floor is not None or st.squad or st.squad_name
            or not st.run_id or (ctx.llm_session or {}).get("run_id") != st.run_id):
        return False
    cmd = eligible[0].action
    if not cmd or cmd.cost or not cmd.xy:
        return False
    if page.kind == T.PageKind.DIFFICULTY:
        wanted = st.flags.get("difficulty_target")
        if (cmd.kind != T.ActKind.CONFIRM or not ctx.config.exact_difficulty or type(wanted) is not int
                or cmd.meta.get("target_level") != wanted
                or (st.pending and (st.pending.kind != "difficulty" or not st.pending.data.get("opened")))):
            return False
        from .policy_opening import parse_difficulty
        view = parse_difficulty(page)
        return (view.middle_direct and not view.conflict and wanted == view.middle
                and wanted not in view.locked and view.select_xy == cmd.xy)
    p = page.payload
    wanted = st.flags.get("squad_override")
    if (page.kind != T.PageKind.CARDS or p.step != "选择分队" or not st.flags.get("_opening_started")
            or not wanted or cmd.target != wanted or not page.hud):
        return False
    cards = [o for o in p.options if o.name == wanted]
    if len(cards) != 1 or not cards[0].desc:
        return False
    pen = st.pending
    if cmd.kind == T.ActKind.CHOOSE_CARD:
        return (not p.selected and not p.confirm_xy and cards[0].xy == cmd.xy
                and (not pen or (pen.kind == "card" and not pen.target and pen.data.get("step") == p.step)))
    return bool(cmd.kind == T.ActKind.CARD_CONFIRM and p.selected == wanted and p.confirm_xy == cmd.xy
                and pen and pen.kind == "card" and pen.created_step == ctx.step-1 and pen.target == wanted
                and pen.data.get("step") == p.step and pen.data.get("picked")
                # Raising a card hides the start of its description behind
                # the confirmation. Require an exact, substantial suffix.
                and (pen.data.get("desc") == cards[0].desc or
                     (len(cards[0].desc) >= 16 and (pen.data.get("desc") or "").endswith(cards[0].desc))))


def applicable(ctx):
    st = ctx.state
    return (st.floor is None and st.squad_name == "文明开化分队"
            and getattr(ctx.config, "recruit_system", "auto") in ("auto", "mechanic")
            and (ctx.llm_session or {}).get("mode") == "agent")


def one(choices, kind, target=None):
    hits = [a for a in choices if a["kind"] == kind and not a.get("cost")
            and (target is None or a.get("target") == target)]
    return hits[0] if len(hits) == 1 else None


def combo(page, choices, allow_scroll):
    p = page.payload
    if (page.kind != T.PageKind.CARDS or p.step != "选择招募组合" or p.selected
            or not page.hud or (page.hud.hope, page.hud.hope_max) != (6, 6)):
        return None
    options = [o for o in p.options if o.name == COMBO]
    if len(options) == 1 and options[0].desc == DESC:
        return one(choices, "choose_card", COMBO)
    if not options and allow_scroll and [o.name for o in p.options] == [
            "先手必胜", "稳扎稳打", "取长补短", "灵活部署"]:
        return one(choices, "scroll", "cards_left")


def offer(page, ctx, choices):
    if page.kind != T.PageKind.CARDS or not applicable(ctx) or ctx.state.squad or ctx.state.pending:
        return None
    first = combo(page, choices, True)
    if first:
        # The original single action remains available. Reuse its vetted
        # control, never accept a coordinate or a script from the reply.
        return dict(first, id=f"A{len(choices)+1}", label=LABEL, reason=LABEL,
                    details=dict(first.get("details", {}), opening_batch=True))


@dataclass
class Order:
    run_id: str
    session: str
    turns: int
    start: int
    phase: str
    index: int = 0
    pages: tuple = ()

    def next(self, ctx, page, choices, confirmation):
        st, session = ctx.state, ctx.llm_session
        if (not applicable(ctx) or (st.run_id, session["id"], session["turns"])
                != (self.run_id, self.session, self.turns) or not self.start < ctx.step <= self.start+32):
            return None
        if self.phase == "combo":
            self.phase = "card_confirm"
            return combo(page, choices, False)
        if self.phase in ("card_confirm", "recruit_confirm"):
            # Only the existing adjacent confirmation verifier can authorize
            # the actual spend. Its receipt includes selected name and delta.
            if not confirmation or confirmation["kind"] != self.phase:
                return None
            if self.phase == "recruit_confirm":
                if confirmation.get("cost") != {"hope": PLAN[self.index][2]}:
                    return None
                self.index += 1
            self.phase = "tickets"
            self.pages = ()
            return confirmation
        if st.recruit_combo != COMBO or confirmation:
            return None
        team = [name for _,name,_ in PLAN[:self.index]]
        if [op.name for op in st.squad] != team:
            return None
        hope = 6 - sum(fee for _,_,fee in PLAN[:self.index])
        p = page.payload
        if self.phase == "tickets":
            if not page.hud or (page.hud.hope, page.hud.hope_max) != (hope, 6):
                return None
            if self.index == len(PLAN):
                if page.kind == T.PageKind.RECRUIT_DONE and p.team == team and p.enter_xy:
                    self.phase = "done"
                    return one(choices, "enter_run")
                return None
            if (page.kind != T.PageKind.TICKETS or p.call_confirm_xy
                    or [r.name for r in p.tickets if not r.used] != [t for t,_,_ in PLAN[self.index:]]):
                return None
            self.phase = "recruit"
            return one(choices, "use_ticket", PLAN[self.index][0])
        ticket, name, fee = PLAN[self.index]
        pen = st.pending
        if (self.phase != "recruit" or page.kind != T.PageKind.RECRUIT or not pen
                or pen.kind != "recruit" or pen.target or not pen.data.get("initial")
                or pen.data.get("ticket") != ticket or p.detail_name or not p.cards
                or (p.hope, p.hope_max) != (hope, 6)
                or any(c.random_direct or (c.temp and not _reserve(c)) for c in p.cards)):
            return None
        names = tuple(c.name for c in p.cards)
        if name not in names:
            if (not p.more_drag or len(self.pages) >= 4 or names in self.pages
                    or any(c.suspect_ocr or not c.name for c in p.cards)):
                return None
            self.pages += (names,)
            return one(choices, "scroll", "recruit_more")
        card = p.cards[names.index(name)]
        if (names.count(name) != 1 or card.hope != fee or card.suspect_ocr or card.lacking_hope
                or card.promoted or not card.level):
            return None
        choice = one(choices, "pick_card", name)
        if choice and choice.get("terms", {}).get("hope") == fee:
            self.phase = "recruit_confirm"
            return choice


def _reserve(card):
    # A clipped reserve at the far edge of the list is never the target.
    return ((card.name or "").startswith("预备干员") or
            (card.name in ("?(名字没认出: 预备干)", "?(名字没认出: 预备)") and card.suspect_ocr and card.xy
             and card.xy[0] >= 1210 and card.level == 55 and card.hope == 0))
