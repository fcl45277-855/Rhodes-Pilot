"""Overlay-aware policy loading (knowledge audit 2026-11-11).

policy_data.json + every policy_overlays/*.json (sorted by name).  Each area of the knowledge-integration work owns one
overlay file, so parallel edits never clobber policy_data.json.  User-owned keys can never be changed by an overlay.

Overlay file format:
  {"_meta": {"area": ..., "sources": [...]},
   "merge":  {nested dict deep-merged into the base; a non-dict value replaces the base value},
   "append": {"dotted.path.to.list": [items appended, duplicates skipped]}}
A file with neither "merge" nor "append" is treated as a plain merge body (minus "_meta").
"""
import json
import os
from typing import Optional

from bfpilot import types as T

POLICY_DATA_PATH = T.POLICY_DATA_PATH
POLICY_OVERLAYS_DIR = os.path.join(T.PILOT_DIR, "policy_overlays")
# user-owned keys (H-12 skills, approved exceptions, life-game order the user set): overlays may never touch them
POLICY_PROTECTED_PREFIXES = ("skill_prefs.user_fixed", "skill_prefs.never_change_without_user",
                             "skill_prefs.ending_exceptions", "lifegame.priority")


def _protected(dotted: str) -> bool:
    return any(dotted == p or dotted.startswith(p + ".") for p in POLICY_PROTECTED_PREFIXES)


def _guards_protected(dotted: str) -> bool:
    """True when a protected key lives somewhere below ``dotted``."""
    return any(p.startswith(dotted + ".") for p in POLICY_PROTECTED_PREFIXES)


def _deep_merge(base: dict, over: dict, path: str, report: list) -> None:
    for k, v in over.items():
        dotted = f"{path}.{k}" if path else k
        if _protected(dotted):
            report.append(f"refused protected key {dotted}")
            continue
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v, dotted, report)
        elif _guards_protected(dotted):
            report.append(f"refused replacing {dotted} (contains protected keys)")
        else:
            base[k] = v


def _append(raw: dict, dotted: str, items, name: str, report: list) -> None:
    if _protected(dotted) or _guards_protected(dotted):
        report.append(f"{name}: refused protected append {dotted}")
        return
    cur = raw
    keys = dotted.split(".")
    for k in keys[:-1]:
        if not isinstance(cur, dict):
            break
        cur = cur.setdefault(k, {})
    if not isinstance(cur, dict):
        report.append(f"{name}: bad append path {dotted}")
        return
    lst = cur.setdefault(keys[-1], [])
    if not isinstance(lst, list):
        report.append(f"{name}: append target {dotted} is not a list")
        return
    for it in (items if isinstance(items, list) else [items]):
        if it not in lst:
            lst.append(it)


def load_policy_raw(path: Optional[str] = None, overlays_dir: Optional[str] = None,
                    report: Optional[list] = None) -> dict:
    """The base policy plus overlays.  A caller passing its own ``path`` (tests) gets exactly that file unless it
    also passes ``overlays_dir``.  Refusals / unreadable overlays are listed in ``report``."""
    report = [] if report is None else report
    base_path = path or POLICY_DATA_PATH
    try:
        with open(base_path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    if overlays_dir is None:
        if os.path.normcase(os.path.abspath(base_path)) != os.path.normcase(os.path.abspath(POLICY_DATA_PATH)):
            return raw
        overlays_dir = POLICY_OVERLAYS_DIR
    if not overlays_dir or not os.path.isdir(overlays_dir):
        return raw
    for name in sorted(os.listdir(overlays_dir)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(overlays_dir, name), encoding="utf-8") as f:
                ov = json.load(f)
        except (OSError, ValueError) as e:
            report.append(f"{name}: unreadable ({e})")
            continue
        if not isinstance(ov, dict):
            report.append(f"{name}: not an object")
            continue
        structured = "merge" in ov or "append" in ov
        body = ov.get("merge") if structured else {k: v for k, v in ov.items() if k != "_meta"}
        if isinstance(body, dict):
            _deep_merge(raw, body, "", report)
        for dotted, items in ((ov.get("append") or {}).items() if structured else []):
            _append(raw, dotted, items, name, report)
    return raw
