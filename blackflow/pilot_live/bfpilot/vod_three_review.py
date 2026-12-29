"""三部旧视频运行决策复核（2026-12-03）：BV1aGng6qEio（Zackrein / 萧然Q 文明开化教学局）、BV1VA8a6xE93（凉笙づ 多边贸易均藏200，
DLC0）、BV1LbnR6eEKL（真人不露相 学集裁判08 多边贸易 DLC1）.

Almost every executable decision of the three videos was already wired (squad profiles, 47_macro_plan MB2-* / MR3-mb_tutorials-*,
89n / 89t / 30_shop / 60_battle; see ../knowledge/sources/三部旧视频_运行决策复核_20261203.md).  This module carries the
gaps that review found and that do not conflict with a user rule:

  VOD3-MB-RN-01  多边贸易 结局Ⅳ 四层：熄日余径挖宝（余径作战 / 凶戾）只在本层诡意行商（绿店）进过之后才考虑
                 (真人不露相 BV1LbnR6eEKL 14:48–14:58 「在4层买过绿商店之后才考虑分一些步数去挖」).  Here: the var
                 ``remnant_f4_shop_first`` (True = a known, unvisited 诡意行商 on this floor's main map and none visited yet);
                 the node modifier row VOD3-MB-RN-01 in policy_overlays/89u_vod_three_review.json sets the 余径 value to 0
                 while it is True.  A floor whose 绿店 is not on the known map is not gated (no evidence either way).

  VOD3-MB-MOSS-01 (data only, 89u rule_overrides MB2-135): 没有板藤时离店前卖多生苔藓 — but keep them with ≥2 苔藓, and from
                 三层 on (凉笙 BV1VA8a6xE93 33:12–33:21 「苔藓仅在黄商店中增值速度较快，在没有多个苔藓或者板藤互相配合的对局中，
                 离开黄商店之前就可以卖掉苔藓」, section 中后期 = 三层以后).

Pure functions; nothing here sends input.  VOD3_ON switches the module's code off (the data rows then never fire: the var
stays unset and a modifier whose condition is unknown does not apply)."""
from __future__ import annotations

from typing import Any, Iterable, Optional

VOD3_ON = True
MB = "多边贸易"
RN01_ID = "VOD3-MB-RN-01"
RN01_CITES = ["VOD3-MB-RN-01", "真人不露相 BV1LbnR6eEKL 14:48–14:58", "MR3-mb_tutorials-028"]
RN01_VAR = "remnant_f4_shop_first"


def _profile(ctx: Any) -> str:
    try:
        from bfpilot import policy_nodes as _pn
        return str(_pn.squad_profile(ctx) or "")
    except Exception:                                   # noqa: BLE001
        return str(getattr(getattr(ctx, "state", None), "squad_name", "") or "")


def _strange_visited(ctx: Any, floor: int, g: Any) -> bool:
    try:
        from bfpilot import policy_nodes as _pn
        return bool(_pn.strange_visited_on_floor(ctx, floor, g))
    except Exception:                                   # noqa: BLE001
        return False


def _strange_kind() -> Any:
    from bfpilot import types as T
    return T.NodeKind.STRANGE_SHOP


def open_strange_cells(g: Any, remnant: Iterable[Any]) -> list:
    """Unvisited 诡意行商 cells of the main map (the 余径 island's own shop does not count)."""
    rem = set(remnant or ())
    sk = _strange_kind()
    return sorted(c for c, gn in (getattr(g, "nodes", None) or {}).items()
                  if gn.kind == sk and not gn.visited and c not in rem)


def remnant_floor4_shop_first(ctx: Any, g: Any, remnant: Iterable[Any], vars: dict,
                              floor: Optional[int] = None) -> Optional[bool]:
    """VOD3-MB-RN-01: sets vars[remnant_f4_shop_first] (and returns it).  Only 多边贸易, 结局Ⅳ, floor 4, with 余径 cells:
    True = this floor's 诡意行商 is on the main map, not visited yet → the 余径 dig waits; False = visited / not on the
    known map.  Other squads / floors / endings: the var is left alone (None returned)."""
    if not VOD3_ON or g is None:
        return None
    floor = vars.get("floor") if floor is None else floor
    ending = vars.get("target_ending") or getattr(getattr(ctx, "state", None), "target_ending", None)
    if floor != 4 or ending != "IV" or not remnant:
        return None
    if _profile(ctx) != MB:
        return None
    if _strange_visited(ctx, 4, g):
        vars[RN01_VAR] = False
        return False
    vars[RN01_VAR] = bool(open_strange_cells(g, remnant))
    return vars[RN01_VAR]


def rn01_note(vars: dict) -> str:
    """One line for logs / the route brief when the gate holds ('' otherwise)."""
    if vars.get(RN01_VAR) is True:
        return ("多边贸易Ⅳ四层：本层绿店还没进 → 先进绿店再考虑分步数去余径挖宝"
                "（VOD3-MB-RN-01 真人不露相 BV1LbnR6eEKL 14:58）")
    return ""
