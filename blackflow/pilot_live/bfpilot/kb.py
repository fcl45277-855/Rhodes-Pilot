"""bfpilot.kb - the read-only knowledge base handed to the policies as ctx.kb (BUG-MZ-02, 2026-11-13).

engine.load_kb() used to look for policy_common.Kb, which policy_common deliberately never defines (its docstring:
policy_events / policy_ops / engine switch on hasattr(policy_common, ...)), so ctx.kb was always None and every
`_kb_item` fallback (policy_loot.item_category for a name outside the static tables, the 加工品-hint PASSIVE check)
was dead code.

This Kb is deliberately NARROW: it implements only `item(name)` — one row of blackflow.db rc_scrap (the 44 rogue_6
parts: MOVE / GOODS / PASSIVE) as a dict, loaded once into memory (no connection is kept).  The other names the
policies probe with hasattr() — identify_event / event_options / maa_default / guide_advice (policy_events),
relic_scores (policy_loot), op / stage (policy_ops) — are NOT defined, so those decisions stay exactly as before.
Adding one of them later changes event / relic / recruit decisions and needs its own review + full test run.

Pure read: the DB is opened read-only (types.DB_URI, mode=ro); any error → an empty table (item() returns None).
"""
from __future__ import annotations

import sqlite3
from typing import Optional

from bfpilot import types as T

SCRAP_COLUMNS = ("id", "name", "scrap_type", "type_name", "rarity", "sell_price", "uses", "ap_cost", "costs_ap",
                 "move_pattern", "max_distance", "carry_to_next_zone", "passive_trigger_node", "goods_growth_trigger",
                 "goods_growth_delta")


def _strip(name: str) -> str:
    return "".join(str(name or "").split()).strip("“”\"'「」")


class Kb:
    """Read-only rc_scrap lookup: Kb().item('种荚') → {'name': '种荚', 'scrap_type': 'GOODS', 'type_name': '自然物', …}."""

    def __init__(self, uri: str = T.DB_URI) -> None:
        self.uri = uri
        self._scrap: dict[str, dict] = {}
        self._relics: Optional[dict[str, dict]] = None
        self.error: Optional[str] = None
        try:
            con = sqlite3.connect(uri, uri=True)
            try:
                cols = ", ".join(SCRAP_COLUMNS)
                for row in con.execute(f"SELECT {cols} FROM rc_scrap"):
                    d = dict(zip(SCRAP_COLUMNS, row))
                    if d.get("name"):
                        self._scrap.setdefault(_strip(d["name"]), d)
            finally:
                con.close()
        except Exception as e:                         # noqa: BLE001 - a missing / locked DB = no fallback, never a crash
            self.error = f"{type(e).__name__}: {e}"
            self._scrap = {}

    def item(self, name: str) -> Optional[dict]:
        """The rc_scrap row of a part name (copy), or None."""
        row = self._scrap.get(_strip(name))
        return dict(row) if row is not None else None

    def relic(self, name: str) -> Optional[dict]:
        """audit 2026-11-14 #10: {'name', 'rarity', 'usage'} of a collectible (blackflow.db rc_relics, read-only, loaded on
        first use), or None.  Used only to score a collectible no table names (policy_loot.unknown_relic_effect_score)."""
        if self._relics is None:
            self._relics = {}
            try:
                con = sqlite3.connect(self.uri, uri=True)
                try:
                    for nm, rar, usage in con.execute("SELECT name, rarity, usage_plain FROM rc_relics"):
                        if nm:
                            self._relics.setdefault(_strip(nm), {"name": nm, "rarity": rar, "usage": usage or ""})
                finally:
                    con.close()
            except Exception as e:                     # noqa: BLE001 - no table = no fallback
                self.error = self.error or f"{type(e).__name__}: {e}"
        row = self._relics.get(_strip(name))
        return dict(row) if row is not None else None

    def __len__(self) -> int:
        return len(self._scrap)
