"""Read remaining uses from the stars on the same cards as the box inventory."""
from collections import Counter, defaultdict
import re

from . import types as T


def _name(name):
    return T.MOVE_ITEM_ALIASES.get(name, name)


def _receipt(st, hud, step):
    from . import appraisal, parse
    receipt = st.flags.get("part_receipt") or {}
    if (not hud or not st.run_id or st.floor is None or hud.floor != st.floor
            or not receipt.get("verified") or receipt.get("step") != step
            or receipt.get("total") != hud.appraisal or not appraisal.matches(st.parts, hud)
            or st.box_cap != hud.box_cap or st.box_count != hud.box_count
            or not hud.box_cap or not 0 < len(st.parts) <= hud.box_cap
            or st.flags.get("inv_unsure") or st.flags.get("parts_partial") is not False
            or any(p.seen_step != step or _name(p.name) not in parse.OVERLOAD_PART_NAMES for p in st.parts)
            or [(p.name, p.value) for p in st.parts] !=
               [(r["name"], r["value"]) for r in receipt.get("items", [])]):
        return None
    return receipt


def attach(st, hud, step, text):
    """The static '每件N次' description is the capacity, never a reading."""
    rows = [s.strip() for s in text.splitlines() if s.strip().startswith("移动件余次:")]
    if not rows:  # Older controller, retain the normal ledger and panel flow.
        return
    groups = defaultdict(list)
    for part in st.parts:
        name = _name(part.name)
        if name in T.MOVE_ITEMS:
            groups[name].append(part)
    if not groups:
        return
    receipt = _receipt(st, hud, step)
    values = defaultdict(list)
    # Do not use a count supplied only by the HUD or a repaired overlap.
    headers = re.findall(r"(?m)^(?:ok )?parts (\d+)件 \(零件箱写 (\d+)/(\d+) ✓\)", text)
    if (receipt and len(rows) == len(headers) == 1
            and tuple(map(int, headers[0])) == (len(st.parts), hud.box_count, hud.box_cap)):
        for token in rows[0].split(":", 1)[1].split("|"):
            match = re.fullmatch(r"([^=]+)=([0-9]|\?)", token.strip())
            if not match or _name(match[1]) not in groups:
                values.clear()
                break
            values[_name(match[1])].append(None if match[2] == "?" else int(match[2]))
    # Require the whole mover multiset. A clipped duplicate must never be
    # attached to one arbitrary copy just because the other copy was visible.
    if {k:len(v) for k,v in values.items()} != {k:len(v) for k,v in groups.items()}:
        values.clear()
    verified = {}
    for name, parts in groups.items():
        uses = values.get(name, [])
        known = Counter(p.uses_left for p in parts if p.uses_left is not None)
        if (not uses or any(u is None or not 0 < u <= T.MOVE_ITEMS[name].uses for u in uses)
                or known - Counter(uses)
                or (_name(st.loaded_item) == name and hud and hud.loaded_uses is not None
                    and hud.loaded_uses not in uses)):
            for part in parts:
                part.uses_left = None
            st.flags[f"parts_scan_f{st.floor}"] = False
            continue
        # A duplicate group is interchangeable. Preserve the mapping of
        # any previously identified copies and fill only the missing ones.
        spare = iter((Counter(uses) - known).elements())
        for part in parts:
            if part.uses_left is None:
                part.uses_left = next(spare)
        verified[name] = sorted(uses)
    if receipt:
        receipt["stars"] = dict(run_id=st.run_id, floor=st.floor, uses=verified)


def fill_hidden(st, hud, step, stamp, visible, seen):
    """A partial follow-up panel need only cover gaps from the preceding box."""
    if step != stamp + 2 or st.flags.get(f"parts_recheck_f{st.floor}"):
        return seen
    last = st.decisions[-1] if st.decisions else None
    if (not last or last.step != step-1 or last.outcome != "ok" or
            (last.script or "").removeprefix("quiet; ") != "tap 1235,162; ready 3"):
        return seen
    receipt = _receipt(st, hud, stamp)
    stars = (receipt or {}).get("stars", {})
    if stars.get("run_id") != st.run_id or stars.get("floor") != st.floor:
        return seen
    return {**{n:v for n,v in stars["uses"].items() if n not in visible}, **seen}
