"""bfpilot.replay_formation - before a replayed battle, put the required operators onto the formation.

For replaying the user's own hand-played zero-leak recordings (陌生旅伴 etc.): the replay only needs the operators the
recording actually used (deployed / operated; a summon belongs to its summoner).  The coordinator has already checked
that this run has recruited every one of them; this module only moves them from the squad onto the battle formation.

    prepare(env, page, required, sleep=time.sleep, *, keep=(), pager=None) -> (formation_page, reason)

reason == ''  : the final formation page was read back and every required operator is on it.  formation_page is
                that verified page (its start_xy is the page's own 开始行动 — this module never taps it).
reason != ''  : do NOT start the battle; hand over.  formation_page is the last formation page observed when the
                screen is (still) a formation page, else None (e.g. stuck on the squad-pick page).

Each tap uses the coordinate the current page printed and is granted one at a time through
autoreplay.granted_taps and sent with ArkClient.post_replay (live client only; nothing else in the protocol):
  - an empty slot (+) of the formation page             -> must open the battle-side squad-pick page
  - the required operator's card on the squad-pick page  -> the left panel must then show 查看中=<him>
  - 确认 (near 1182,676) of the squad-pick page           -> back on the formation, read back
  - when the formation is full: the member card of one operator the recording does NOT need, his card on the
    squad-pick page (deselect) and 确认 — the formation read back without him, everybody else unchanged.
Never: 开始行动 / 快捷编队 / 清空选择 / 招募 / 放弃 / skills, nothing on a recruit-type squad-pick page, no second tap
after an unexpected page.  The selection state of a squad-pick card is not printed by ark (no blue-border read),
so it is never guessed: membership comes only from formation pages, and a card is tapped only when its operator is
NOT on the formation just read (selecting) or IS the one being removed (deselecting).  Every change is verified on
the next formation page (count, the added / removed one, all others unchanged).

For off-screen recruits, scroll inside the recognized candidate grid, re-read the page, and look up the name again.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Iterable, Optional

from bfpilot import autoreplay as AR
from bfpilot import types as T
from bfpilot.types import PageKind

PAGE_TRIES = 5                     # observes while waiting for the next page (transitions skipped)
POLL_S = 1.0
MAX_PAGES = 4                      # pager calls per operator
CONFIRM_XY, CONFIRM_R = AR.CONFIRM_XY, AR.CONFIRM_R
START_GUARD_R = 85                 # never tap this close to 开始行动 (START_ZONE r=70 + margin; 确认 is ~102 px away)
QUICK_GUARD_R = 60                 # nor 快捷编队
BATTLE_PICK_VARIANTS = ("viewing", "none_selected")    # temp_recruit / boost_recruit pages are recruits: never here
REQUIRE_VIEWING = True             # after tapping a card the left panel must show that operator before 确认
PREFIX = "[补编队] "


class _Stop(Exception):
    """Hand over: reason in args[0]; .page = the formation page the screen is still on (or None)."""

    def __init__(self, why: str, page: Any = None):
        super().__init__(why)
        self.page = page


# ------------------------------------------------------------------------------------------------------------
# names
# ------------------------------------------------------------------------------------------------------------
def base(s: Any) -> str:
    return AR._base(s)


def same_op(required: Any, read: Any) -> bool:
    """A read name is that required operator: equal, or (formation OCR, run 22) the tail of it with >= 3 glyphs —
    the same tolerance as autoreplay.match."""
    r, m = base(required), base(read)
    return bool(r) and bool(m) and (r == m or (len(m) >= 3 and r.endswith(m)))


def _resembles(a: Any, b: Any) -> bool:
    return same_op(a, b) or same_op(b, a)


def missing_ops(fp: Any, required: Iterable[Any]) -> list:
    names = [m.name for m in getattr(fp, "members", None) or []]
    return [base(op) for op in dict.fromkeys(base(x) for x in required if base(x))
            if not any(same_op(op, n) for n in names)]


def _member_names(fp: Any) -> list:
    return [base(m.name) for m in getattr(fp, "members", None) or []]


# ------------------------------------------------------------------------------------------------------------
# page checks
# ------------------------------------------------------------------------------------------------------------
def _far(xy: Any, ref: Any, r: float) -> bool:
    return not ref or (int(xy[0]) - int(ref[0])) ** 2 + (int(xy[1]) - int(ref[1])) ** 2 > r * r


def _safe_xy(xy: Any, fp: Any = None) -> bool:
    """A coordinate this module may tap: a real point, away from 开始行动 (the page's and the default) / 快捷编队."""
    if not xy or len(tuple(xy)) != 2:
        return False
    x, y = int(xy[0]), int(xy[1])
    if not (0 < x < 1280 and 0 < y < 720):
        return False
    starts = [AR.START_DEFAULT, AR.START_ZONE[0], getattr(fp, "start_xy", None)]
    if not all(_far((x, y), s, START_GUARD_R) for s in starts if s):
        return False
    return _far((x, y), getattr(fp, "quick_xy", None) or (1003, 35), QUICK_GUARD_R)


def check_formation(page: Any) -> str:
    """'' when the page is a completely read pre-battle formation page, else why not."""
    if page is None or getattr(page, "kind", None) != PageKind.FORMATION:
        return f"当前不是编队页（{getattr(getattr(page, 'kind', None), 'value', page)}）"
    fp = page.payload
    if not isinstance(fp, T.FormationPage):
        return "编队页没有解析结果"
    if not fp.start_xy:
        return "编队页没读到开始行动（不是战前编队？）"
    if fp.count is None or fp.cap is None:
        return "编队页没读到人数 n/上限"
    names = _member_names(fp)
    if len(names) != fp.count or any(not n for n in names):
        return f"编队页人数 {fp.count}/{fp.cap}，但只读到 {len(names)} 张成员卡（{'、'.join(names)}）：看不清"
    if len(set(names)) != len(names):
        return f"编队页成员名重复（{'、'.join(names)}）：看不清"
    if any(not m.xy or tuple(m.xy) == (0, 0) for m in fp.members):
        return "编队页有成员卡没读到坐标"
    return ""


def check_pick(page: Any) -> str:
    if page is None or getattr(page, "kind", None) != PageKind.SQUAD_PICK:
        return f"不是选人页（{getattr(getattr(page, 'kind', None), 'value', page)}）"
    sp = page.payload
    if getattr(sp, "variant", None) not in BATTLE_PICK_VARIANTS:
        return f"选人页是 {getattr(sp, 'variant', None)}（招募类页面，不在这里点）"
    ok = getattr(sp, "confirm_xy", None)
    if not AR._near(ok, CONFIRM_XY, CONFIRM_R):
        return f"选人页没读到「确认@{CONFIRM_XY[0]},{CONFIRM_XY[1]}」附近的确认（读到 {ok}）"
    return ""


def verify(page: Any, required: Iterable[Any]) -> str:
    """Final read-back: '' when the page is a fully read formation with every required operator on it."""
    why = check_formation(page)
    if why:
        return why
    miss = missing_ops(page.payload, required)
    return f"编队里没有 {'、'.join(miss)}" if miss else ""


# ------------------------------------------------------------------------------------------------------------
# the session
# ------------------------------------------------------------------------------------------------------------
class _Session:
    def __init__(self, env: Any, sleep: Callable[[float], None], pager: Optional[Callable] = None):
        self.env, self.sleep, self.pager = env, sleep, pager
        self.runner = AR.Runner(env, None, sleep=sleep)       # transport only (replay_check + post_replay)
        self.formation: Any = None                            # last formation page seen
        self.taps: list = []

    def emit(self, line: str) -> None:
        try:
            from bfpilot import battleflow as BF
            BF._emit(self.env, PREFIX + line)
        except Exception:
            pass

    def stop(self, why: str, on_formation: bool = False):
        raise _Stop(why, self.formation if on_formation else None)

    def tap(self, xy: Any, what: str, fp: Any = None) -> None:
        if not _safe_xy(xy, fp):
            self.stop(f"{what}@{xy} 不是可点的位置（离开始行动/快捷编队太近或越界），没点")
        x, y = int(xy[0]), int(xy[1])
        self.emit(f"点 {what}@{x},{y}")
        try:
            with AR.granted_taps((x, y)):
                text = self.runner.send(f"tap {x},{y}", timeout=30)
        except Exception as e:
            self.stop(f"点 {what}@{x},{y} 没发出去: {type(e).__name__}: {e}")
        self.taps.append((x, y))
        bad = AR.fail_text(text)
        if bad:
            self.stop(f"点 {what}@{x},{y} 失败: {bad[:200]}")

    def observe(self) -> Any:
        from bfpilot import engine as E
        try:
            _, page = E.observe_and_classify(self.env)
        except Exception as e:
            self.stop(f"看不了画面: {type(e).__name__}: {e}")
        if getattr(page, "kind", None) == PageKind.FORMATION:
            self.formation = page
        return page

    def wait(self, kind: PageKind, after: str) -> Any:
        """Read-only observes until a page of `kind` (transitions skipped).  Anything else -> stop, no more input."""
        page = None
        for _ in range(PAGE_TRIES):
            self.sleep(POLL_S)
            page = self.observe()
            if page.kind == kind:
                return page
            if page.kind not in (PageKind.TRIVIAL, PageKind.UNKNOWN):
                break
        seen = getattr(getattr(page, "kind", None), "value", None)
        self.formation = page if getattr(page, "kind", None) == PageKind.FORMATION else None
        self.stop(f"{after}后没到{'编队页' if kind == PageKind.FORMATION else '选人页'}（看到 {seen}），没再点别的",
                  on_formation=self.formation is not None)

    # -- squad-pick ------------------------------------------------------------------------------------------
    def find_card(self, page: Any, op: str, members: list) -> tuple[Any, Any]:
        """-> (page, card) for `op` on the battle-side squad-pick page (pager pages when given)."""
        attempted = set()
        for i in range(MAX_PAGES * 2 + 1):
            why = check_pick(page)
            if why:
                self.stop(why)
            cands = list(getattr(page.payload, "candidates", None) or [])
            hits = [c for c in cands if base(c.name) == op]
            if len(hits) > 1:
                self.stop(f"选人页上 {op} 出现了 {len(hits)} 次：看不清，没点")
            if hits:
                c = hits[0]
                if not c.xy or tuple(c.xy) == (0, 0):
                    self.stop(f"选人页上 {op} 没有坐标")
                return page, c
            names = tuple(base(c.name) for c in cands)
            near = [n for n in names if _resembles(op, n)]
            if near:
                self.stop(f"选人页上只读到相近的名字 {'、'.join(near)}，不是 {op}：看不清，没点")
            if self.pager:
                key = (names, "next")
                if key in attempted or i >= MAX_PAGES:
                    self.stop(f"选人页翻到底也没找到 {op}")
                attempted.add(key)
                sent = self.pager(self.env, page)
            else:
                scroll = getattr(self.env.client, "post", None)
                if not callable(scroll):
                    self.stop(f"选人页可见列表没有 {op}，没有登记的翻页操作")
                # Ark's selector identifies the right-hand card grid inside x=560..1200, y=140..640.
                # Keep the entire gesture inside measured card extents. Some layouts scroll vertically.
                points = [c.xy for c in cands if c.xy and 560 <= c.xy[0] <= 1200 and 140 <= c.xy[1] <= 640]
                if not points:
                    self.stop("未读到可滚动的干员列表")
                xs, ys = zip(*points)
                x, y = (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2
                gestures = []
                if max(xs) - min(xs) >= 160:
                    gestures.append(f"swipe {max(xs)},{y} {min(xs)},{y}")
                if max(ys) - min(ys) >= 160:
                    gestures.append(f"swipe {x},{max(ys)} {x},{min(ys)}")
                gesture = next((g for g in gestures if (names, g) not in attempted), None)
                if gesture is None:
                    self.stop(f"选人页未找到 {op}，已核对当前可滚动的列表")
                attempted.add((names, gesture))
                result = scroll(gesture, timeout=30)
                sent = bool(result) and not AR.fail_text(result)
            if not sent:
                self.stop(f"选人页翻页失败，未确认 {op}")
            page = self.wait(PageKind.SQUAD_PICK, "翻页")
        self.stop(f"选人页没找到 {op}")

    def confirm(self, page: Any, after: str) -> Any:
        ok = page.payload.confirm_xy
        self.tap(ok, "确认")
        return self.wait(PageKind.FORMATION, f"{after}点了确认")

    # -- formation edits ----------------------------------------------------------------------------------------
    def add(self, fpage: Any, op: str) -> Any:
        fp = fpage.payload
        before = _member_names(fp)
        slot = next((s for s in fp.empty_slots or [] if _safe_xy(s, fp)), None)
        if slot is None:
            self.stop(f"编队 {fp.count}/{fp.cap} 没读到可点的空位(+)，没法补 {op}", on_formation=True)
        self.tap(slot, "空位(+)", fp)
        pick = self.wait(PageKind.SQUAD_PICK, "点了空位(+)")
        pick, card = self.find_card(pick, op, before)
        if any(_resembles(base(card.name), n) for n in before):
            self.stop(f"{op} 像是已经在编队里（{'、'.join(before)}），不点以免取消选中")
        self.tap(card.xy, f"选人页 {op}")
        if REQUIRE_VIEWING:
            pick2 = self.wait(PageKind.SQUAD_PICK, f"点了 {op}")
            why = check_pick(pick2)
            if why:
                self.stop(why)
            viewing = getattr(pick2.payload, "viewing", None)
            if not viewing or base(viewing) != op:
                self.stop(f"点了 {op} 后左侧显示的是 {viewing}（不是 {op}），没点确认")
            pick = pick2
        new = self.confirm(pick, f"选了 {op} ")
        why = check_formation(new)
        if why:
            self.stop(f"补 {op} 后{why}", on_formation=True)
        after = _member_names(new.payload)
        lost = [n for n in before if n not in after]
        if lost:
            self.stop(f"补 {op} 后编队里少了 {'、'.join(lost)}", on_formation=True)
        if not any(same_op(op, n) for n in after) or new.payload.count != len(before) + 1:
            self.stop(f"补 {op} 后编队没有变成 {len(before) + 1} 人且含 {op}（读到 {'、'.join(after)}）",
                      on_formation=True)
        self.emit(f"{op} 已入队（{new.payload.count}/{new.payload.cap}）")
        return new

    def remove(self, fpage: Any, member: Any) -> Any:
        fp = fpage.payload
        name = base(member.name)
        before = _member_names(fp)
        self.tap(member.xy, f"成员卡 {name}", fp)
        pick = self.wait(PageKind.SQUAD_PICK, f"点了编队里的 {name}")
        why = check_pick(pick)
        if why:
            self.stop(why)
        viewing = getattr(pick.payload, "viewing", None)
        if not viewing or base(viewing) != name:
            self.stop(f"点了编队里的 {name}，选人页左侧显示的是 {viewing}，没再点")
        pick, card = self.find_card(pick, name, before)
        self.tap(card.xy, f"选人页 {name}（取消选中）")
        pick2 = self.wait(PageKind.SQUAD_PICK, f"取消选中 {name}")
        why = check_pick(pick2)
        if why:
            self.stop(why)
        new = self.confirm(pick2, f"取消选中 {name} ")
        why = check_formation(new)
        if why:
            self.stop(f"移出 {name} 后{why}", on_formation=True)
        after = _member_names(new.payload)
        if name in after:
            self.stop(f"{name} 还在编队里（取消选中没成功）", on_formation=True)
        lost = [n for n in before if n != name and n not in after]
        if lost or new.payload.count != len(before) - 1:
            self.stop(f"移出 {name} 后编队变了别的（之前 {'、'.join(before)}，现在 {'、'.join(after)}）",
                      on_formation=True)
        self.emit(f"{name} 已移出编队（这关录像用不到）")
        return new


def _victims(fp: Any, required: list, keep: Iterable[Any]) -> list:
    """Members the recording does not need (and not in keep), the ones to replace first: temporary (应急) ones, then
    from the end of the formation."""
    protect = list(required) + [base(k) for k in keep if base(k)]
    out = [m for m in fp.members if not any(_resembles(p, m.name) for p in protect)]
    return sorted(out, key=lambda m: (not m.temp, -fp.members.index(m)))


def _note(env: Any, page: Any) -> None:
    try:
        from bfpilot import emergency_ops as EM
        EM.note_formation(env.state, page)
    except Exception:
        pass


def prepare(env: Any, page: Any, required: Iterable[Any], sleep: Callable[[float], None] = time.sleep, *,
            keep: Iterable[Any] = (), pager: Optional[Callable[[Any, Any], bool]] = None) -> tuple[Any, str]:
    """Put every required operator onto the formation.  -> (formation_page, '') verified, or (page_or_None, why)."""
    req = list(dict.fromkeys(base(x) for x in (required or []) if base(x)))
    if not req:
        return None, "没有给出本局录像要用的干员"
    why = check_formation(page)
    if why:
        return (page if getattr(page, "kind", None) == PageKind.FORMATION else None), why
    fp = page.payload
    miss = missing_ops(fp, req)
    if not miss:
        return page, ""
    if len(req) > fp.cap:
        return page, f"录像要用 {len(req)} 名干员，编队上限只有 {fp.cap}"
    victims = _victims(fp, req, keep)
    free = fp.cap - fp.count
    if len(miss) > free + len(victims):
        return page, (f"缺 {'、'.join(miss)}，空位 {free} 个、可替换的未要求干员 {len(victims)} 名，不够")
    if not hasattr(getattr(env, "client", None), "post_replay"):
        return page, f"缺 {'、'.join(miss)}：当前客户端不能发补编队点击（只在实机 post_replay 下操作）"
    s = _Session(env, sleep, pager)
    s.formation = page
    s.emit(f"本局录像要用 {'、'.join(req)}；编队缺 {'、'.join(miss)}，开始补入（不点开始行动）")
    cur = page
    try:
        for op in miss:
            cfp = cur.payload
            if cfp.count >= cfp.cap:
                vs = _victims(cfp, req, keep)
                if not vs:
                    s.stop(f"编队已满（{cfp.count}/{cfp.cap}），没有可替换的未要求干员，补不了 {op}", on_formation=True)
                cur = s.remove(cur, vs[0])
                _note(env, cur)
            cur = s.add(cur, op)
            _note(env, cur)
        why = verify(cur, req)
        if why:
            s.stop(f"补完后复核：{why}", on_formation=True)
    except _Stop as st:
        s.emit(f"交还：{st.args[0]}")
        return st.page, str(st.args[0])
    s.emit(f"复核通过：{'、'.join(req)} 都在编队里（{cur.payload.count}/{cur.payload.cap}）")
    return cur, ""
