"""Retention for the desktop application's own automatic battle recordings."""
import hashlib
import json
import math
import re
import shutil
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SESSIONS = ROOT / "desktop_app" / "userdata" / "sessions"
EVIDENCE = ROOT / "planner_ai" / "zero_leak_evidence.json"
CONFIRMED = ROOT / "battle_plans" / "user_confirmed"
HANDOFFS = ROOT.parent / ".runtime" / "battle-handoff"
RECORDING = re.compile(r"[0-9]{8}-[0-9]{6}_[^/\\]+")
FRAME = re.compile(r"frames/([0-9]{4,})_[0-9]{6}\.[0-9]{3}_[a-z_]+\.jpg")
PREVIEW = re.compile(r"(?:preview|box|buff)-[0-9]+\.jpg")


def _json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def desktop_recording(folder, sessions=SESSIONS):
    folder = Path(folder).absolute()
    base = Path(sessions).absolute()
    if folder.resolve() != folder or base.resolve() != base:
        return False
    parts = folder.relative_to(base).parts if folder.is_relative_to(base) else ()
    return (len(parts) == 4 and parts[1:3] == ("pilot", "battles")
            and RECORDING.fullmatch(parts[3]) is not None)


def leak_reason(folder, result, evidence=EVIDENCE):
    """Prefer the user's count for this exact recording. A missing result or a stale life read is inconclusive."""
    for row in _json(evidence).get("entries", []):
        if (isinstance(row, dict) and row.get("recording") == Path(folder).name
                and row.get("by") == "user" and type(row.get("leaks")) is int
                and row.get("quote") and row["leaks"] >= 0 and row.get("authorization") != "standing"):
            return "本人确认漏怪" if row["leaks"] else None
    note = str(result.get("leaks_note") or "")
    if re.search(r"至少漏过\s*[1-9]|[×x]-[1-9]\d*\s*掉血标记", note):
        return "出现漏怪标记"
    start, end, count = (result.get(k) for k in ("life_start", "life_end", "leaks"))
    if (not note and result.get("outcome") in ("win", "loss")
            and all(type(v) is int for v in (start, end, count)) and start > end >= 0 and count == start - end):
        return f"结算生命 {start}→{end}"
    return None


def _complete_video(folder, info):
    """Check the entire index against the closed stream, without decoding frames."""
    movie, index = folder / "battle.mjpeg", folder / "battle.index.jsonl"
    if (info.get("format") != "mjpeg" or info.get("source") != "MuMu"
            or info.get("manual") is not True or info.get("error") != ""
            or any(not p.is_file() or p.is_symlink() or p.resolve() != p for p in (movie, index))
            or movie.stat().st_size != info.get("bytes") or not info["bytes"]):
        return False
    previous, offset, count = 0, 0, 0
    try:
        with movie.open("rb") as stream, index.open(encoding="utf-8") as rows:
            for line in rows:
                entry = json.loads(line)
                if not isinstance(entry, list) or len(entry) != 3:
                    return False
                stamp, pos, size = entry
                if (type(stamp) not in (float, int) or not math.isfinite(stamp) or stamp < previous
                        or type(pos) is not int or pos != offset or type(size) is not int
                        or size < 4 or offset + size > info["bytes"] or stream.read(2) != b"\xff\xd8"):
                    return False
                previous, offset, count = stamp, offset + size, count + 1
                stream.seek(offset - 2)
                if stream.read(2) != b"\xff\xd9":
                    return False
    except (ValueError, OverflowError):
        return False
    return count == info.get("frames") and offset == info["bytes"]


def _action_complete(step, number):
    tile, trigger = step.get("tile"), step.get("trigger")
    if (type(step.get("n")) is not int or step["n"] != number or not isinstance(step.get("operator"), str)
            or step["operator"].strip().casefold() in ("", "?", "？", "未知", "未识别", "unknown")
            or not isinstance(tile, list) or len(tile) != 2 or any(type(n) is not int or n < 0 for n in tile)
            or not isinstance(trigger, dict)):
        return False
    if step.get("type") == "device_skill":
        gs, frames = step.get("gestures"), step.get("frames")
        if not (tile == [3, 4] and step["operator"] == "侦测器" and step.get("skill_name") == "反隐"
                and "owner" not in step and step.get("min_dp", 0) == 0
                and isinstance(gs, list) and len(gs) == 2 and all(type(i) is int and i > 0 for i in gs)
                and gs[1] == gs[0]+1 and isinstance(frames, list) and len(frames) >= 2
                and all(type(i) is int and i >= 0 for i in frames) and frames[0] < frames[-1]):
            return False
    if step.get("type") == "stage_device":
        gs, frames = step.get("gestures"), step.get("frames")
        if not ("owner" not in step and isinstance(gs, list) and all(type(i) is int and i > 0 for i in gs)
                and isinstance(frames, list) and len(frames) >= 2
                and all(type(x) is int and x >= 0 for x in frames) and frames[0] < frames[-1]):
            return False
        charges = step.get("charges_before"), step.get("charges_after")
        barrier = (step["operator"] == "障碍物" and len(gs) == 1 and charges in ((5, 4), (4, 3))
                   and step.get("direction") == "none" and step.get("placement") == "single_drag")
        worker = (step["operator"] == "罗德岛临时雇员" and len(gs) == 2 and gs[1] == gs[0] + 1
                  and charges == (1, 0) and step.get("min_dp") == 5 and step.get("direction") == "up"
                  and tile == [3, 5] and step.get("target_tile") == [4, 5])
        if not (barrier or worker):
            return False
    if step.get("type") in ("deploy", "summon") and step.get("direction") not in ("left", "right", "up", "down"):
        # 酒神的猫直接落地。仅接受已核对的一次拖放和前后帧，缺方向不作通用豁免。
        gs, frames = step.get("gestures"), step.get("frames")
        if not (step.get("type") == "summon" and step.get("operator") == "本能的召唤"
                and step.get("owner") == "酒神" and step.get("direction") == "none"
                and step.get("placement") == "single_drag" and isinstance(gs, list)
                and len(gs) == 1 and type(gs[0]) is int and gs[0] > 0
                and isinstance(frames, list) and len(frames) >= 2
                and all(type(i) is int and i >= 0 for i in frames) and frames[0] < frames[-1]):
            return False
    return any(type(x) in (int, float) and 0 <= x < math.inf
               for x in (trigger.get("time"), trigger.get("kills")))


def _checked_gestures(folder, plan, report):
    """A truncated touch log can have the expected line count but lose a swipe."""
    expected = report.get("gestures")
    recorded = plan.get("touches")
    if (type(expected) is not int or expected <= 0 or not isinstance(recorded, dict)
            or recorded.get("source") != "touches.jsonl" or recorded.get("gestures") != expected):
        return False
    count = 0
    try:
        with (folder / "touches.jsonl").open(encoding="utf-8") as touches:
            for line in touches:
                if not line.strip():
                    continue
                row = json.loads(line)
                if (not isinstance(row, dict) or any(
                        type(row.get(k)) not in (int, float) or not math.isfinite(row[k])
                        for k in ("t0", "t1", "x0", "y0", "x1", "y1"))
                        or row["t0"] > row["t1"]):
                    return False
                count += 1
    except (ValueError, OverflowError):
        return False
    return count == expected


def _all_touches_reviewed(saved, report):
    """Map each one-based touch to exactly one reviewed action and its video evidence."""
    actions = list(saved["steps"])
    for key in ("preparation", "speed_change"):
        if key in saved:
            actions.append(saved[key])
    ui = saved.get("ui_actions", [])
    if not isinstance(ui, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("reason"), str)
            or not item["reason"].strip() for item in ui):
        return False
    seen = set()
    for item in actions + ui:
        if not isinstance(item, dict):
            return False
        frames, touches = item.get("frames"), item.get("gestures")
        if (not isinstance(frames, list) or not frames
                or any(type(i) is not int or not 0 <= i < report["frames"] for i in frames)
                or not isinstance(touches, list) or not touches):
            return False
        for i in touches:
            if type(i) is not int or not 1 <= i <= report["gestures"] or i in seen:
                return False
            seen.add(i)
    return len(seen) == report["gestures"]


def _device_casts_verified(saved, report, folder):
    casts = [s for s in saved["steps"] if s["type"] == "device_skill"]
    if len(casts) != report.get("device_activations", 0):
        return False
    if not casts:
        return True
    if not (saved.get("replay_status") == "learning_only" and saved.get("stage") == "湖中魇"
            and saved.get("stage_id") == "ro6_e_t_5" and saved.get("variant") == "emergency"):
        return False
    with (folder / "touches.jsonl").open(encoding="utf8") as stream:
        touches = [json.loads(line) for line in stream if line.strip()]
    last = -1
    for cast in casts:
        i, j = cast["gestures"]
        if not (last < i < j <= len(touches)):
            return False
        tap, key = touches[i-1], touches[j-1]
        if not (0 <= key["t0"] - tap["t1"] <= 4 and all(
                0 <= g["t1"] - g["t0"] <= .6
                and math.hypot(g["x1"]-g["x0"], g["y1"]-g["y0"]) < 25 for g in (tap, key))
                and math.hypot(tap["x1"]-586, tap["y1"]-296) <= 32
                and all(740 <= key["x"+k] <= 900 and 320 <= key["y"+k] <= 450 for k in ("0","1"))):
            return False
        last = j
    return True


def _devices_verified(saved, devices, report):
    if len(devices) != report.get("stage_devices", 0):
        return False
    if not devices:
        return True
    if saved.get("replay_status") != "learning_only":
        return False
    stage = saved["stage"], saved["stage_id"], saved["variant"]
    if stage == ("送别仪式", "ro6_n_5_4", "normal"):
        return len(devices) == 1 and devices[0]["operator"] == "罗德岛临时雇员"
    if not all(d["operator"] == "障碍物" for d in devices):
        return False
    if stage == ("焦土之家", "ro6_n_3_5", "normal"):
        return len(devices) == 1 and devices[0]["charges_before"] == 4
    return (stage == ("焦土之家", "ro6_e_3_5", "emergency") and saved.get("floor") == 3
            and [(d["tile"], d["charges_before"], d["charges_after"], d.get("min_dp"))
                 for d in devices] == [([5, 6], 5, 4, 5), ([3, 4], 4, 3, 5)]
            and devices[0]["gestures"][0] < devices[1]["gestures"][0]
            and max(devices[0]["frames"]) < min(devices[1]["frames"]))


def _duel_result(report, result):
    """Timed duel. There is no kill counter. Require an observed opponent exit and settlement."""
    proof = report.get("verification")
    solo = report.get("stage") == "搏杀" and report.get("stage_id") == "ro6_duel_1"
    pair = report.get("stage") == "共斗" and report.get("stage_id") == "ro6_duel_2"
    if not ((solo or pair)
            and report.get("variant") == "duel" and report.get("replay_status") == "learning_only"
            and report.get("authorization") == "standing" and report.get("verified_by") == "agent"
            and result.get("kills") is None and result.get("total") is None
            and isinstance(proof, dict) and proof.get("kills") is None
            and proof.get("opponents") == (2 if pair else 1) and proof.get("perfect") is True
            and proof.get("life_delta") == 0 and proof.get("before") and proof.get("after")
            and proof.get("settlement") and proof.get("life_plus_shield") ==
            [result.get("life_start"), result.get("life_end")]):
        return False
    frames = proof.get("opponent_exit_frames")
    if pair:
        # Require a visible before/after for each opponent and a complete preparation log.
        exits = proof.get("opponent_exit_windows")
        prep = report.get("preparation")
        required = report.get("required")
        if not (isinstance(exits, list) and len(exits) == 2
                and all(isinstance(win, list) and len(win) == 2 for win in exits)
                and frames == exits[0] + exits[1]
                and isinstance(required, dict) and len(required) == 2
                and isinstance(prep, dict) and prep.get("gestures") == [1, 2, 3, 4, 5]
                and isinstance(prep.get("operators"), list) and len(prep["operators"]) == 2
                and all(name in prep["operators"] for name in required)):
            return False
    return (isinstance(frames, list) and len(frames) >= 2
            and type(report.get("frames")) is int
            and all(type(i) is int and 0 <= i < report["frames"] for i in frames)
            and frames == sorted(set(frames)))


def _same_authorization(source, report, result):
    """Standing permission to learn is not a player statement about a particular win."""
    if "standing" not in (source.get("authorization"), report.get("authorization")):
        return True
    if not isinstance(result, dict) or result.get("leaks_note"):
        return False
    proof = source.get("verification")
    return (source.get("authorization") == report.get("authorization") == "standing"
            and source.get("verified_by") == report.get("verified_by") == "agent"
            and source.get("quote") == report.get("quote") and report.get("by") == "user"
            and isinstance(proof, dict) and report.get("verification") == proof
            and proof.get("recording") == report.get("recording") and proof.get("manual") is True
            and bool(proof.get("handover") and proof.get("settlement") and proof.get("result"))
            and (proof.get("kills") == f"{result.get('kills')}/{result.get('total')}"
                 or _duel_result(report, result))
            and proof.get("life_plus_shield") == [result.get("life_start"), result.get("life_end")])


def _reviewed_tail(folder, result, report, video):
    """Verify a late counter transition on the 1280x720 HUD without changing OCR."""
    proof = report.get("verification") or {}
    total = result.get("total")
    if not (isinstance(proof, dict) and report.get("authorization") == "standing"
            and report.get("verified_by") == "agent" and report.get("replay_status") == "learning_only"
            and type(total) is int and 11 <= total <= 99 and type(result.get("kills")) is int
            and proof.get("final_video_kills") == total
            and proof.get("recording") == folder.name):
        return False
    # The wider 40/40 counter changes BOTH digits. Require the last OCR frame
    # and four consecutive complete frames with an independently reviewed finish.
    rollover = total == 40 and 37 <= result["kills"] <= 39
    if not rollover and (not total % 10 or result["kills"] != total - 1):
        return False
    count, origin, shift = (5, 543, 42) if rollover else (4, 545, 38)
    try:
        import io
        import numpy as np
        from PIL import Image
        settlement = proof.get("settlement")
        if not isinstance(settlement, str) or not re.fullmatch(r"raw/[0-9]+_trivial\.txt", settlement):
            return False
        text = (folder.parent.parent / settlement).read_text("utf8")
        if not all(k in text for k in (str(report.get("stage")) + "(成功通过)", "本次作战生命变化0", "完美的战术")):
            return False
        rows = (folder / "battle.index.jsonl").read_text("utf8").splitlines()
        hashes = proof["tail_sha256"]
        if len(rows) != video["frames"] or len(rows) < count or len(hashes) != count:
            return False
        if rollover:
            if proof.get("mission_complete_frame") != len(rows) - 4:
                return False
            stamp = json.loads(rows[-count])[0]
            with (folder / "snapshots.jsonl").open(encoding="utf8") as snapshots:
                if not any(isinstance(s, dict) and s.get("t") == stamp
                           and f"击杀={result['kills']}/{total} 生命={result['life_end']} " in str(s.get("raw"))
                           for s in map(json.loads, snapshots)):
                    return False
        with (folder / "battle.mjpeg").open("rb") as stream:
            last = None
            for i, row in enumerate(rows[-count:]):
                t, offset, size = json.loads(row)
                if not 0 < size <= 4000000 or (last and (t <= last[0] or offset != last[1])):
                    return False
                last = t, offset + size
                stream.seek(offset)
                data = stream.read(size)
                if len(data) != size or hashlib.sha256(data).hexdigest() != hashes[i]:
                    return False
                with Image.open(io.BytesIO(data)) as im:
                    if im.size != (1280, 720):
                        return False
                    hud = np.asarray(im.crop((origin, 20, origin+shift+29, 41)).convert("L"), dtype=float)
                # Align the half-pixel offset, then compare each glyph separately.
                for x in (0, 14):
                    left = hud[:, x:x+14]
                    right = (hud[:, x+shift:x+shift+14] + hud[:, x+shift+1:x+shift+15]) / 2
                    if min(left.std(), right.std()) < 35:
                        return False
                    score = np.corrcoef(left.ravel(), right.ravel())[0, 1]
                    changed = i == 0 and (rollover or x == 14)
                    if not (score < .85 if changed else score > .96):
                        return False
            return last[1] == video["bytes"] == stream.seek(0, 2)
    except (ImportError, OSError, TypeError, ValueError, IndexError, KeyError, OverflowError):
        return False


def _recognized(folder, plan, report, video, evidence, confirmed):
    """A win alone cannot tell us whether a summon or a manual skill was missed."""
    result = plan.get("result") or {}
    recording = plan.get("recording")
    if (not isinstance(recording, dict) or recording.get("rec_dirs") != [folder.as_posix()]
            or not isinstance(result, dict) or result.get("outcome") != "win"
            or result.get("win_confirmed") != "result_page" or type(result.get("leaks")) is not int
            or result["leaks"] != 0 or leak_reason(folder, result, evidence)
            or ((not result.get("total") or result.get("total") != result.get("kills"))
                and not _duel_result(report, result) and not _reviewed_tail(folder, result, report, video))
            or not result.get("life_start") or result.get("life_start") != result.get("life_end")
            or video.get("manual") is not True or video.get("source") != "MuMu" or video.get("error") != ""
            or video.get("format") != "mjpeg" or not video.get("frames") or not video.get("bytes")
            or report.get("recognized") is not True or report.get("unresolved") != []
            or report.get("recording") != folder.name or report.get("frames") != video.get("frames")
            or not report.get("stage") or report["stage"] != plan.get("stage_name")
            or any(not report.get(k) or report[k] != plan.get(k) for k in ("stage_id", "floor", "variant"))):
        return False
    if not _checked_gestures(folder, plan, report):
        return False
    for row in _json(evidence).get("entries", []):
        if (not isinstance(row, dict) or row.get("recording") != folder.name or row.get("by") != "user"
                or type(row.get("leaks")) is not int or row["leaks"] or not row.get("quote")):
            continue
        if not _same_authorization(row, report, result):
            continue
        name = row.get("uc")
        if (not isinstance(name, str) or Path(name).name != name or not name.endswith(".json")
                or report.get("user_confirmed", name) != name):
            continue
        saved = _json(Path(confirmed) / name)
        if report.get("stage_id") == "ro6_duel_2" and saved.get("preparation") != report.get("preparation"):
            continue
        if (not result.get("total") or result.get("kills") != result.get("total")) and (saved.get("replay_status") != "learning_only"
                or (saved.get("reviewed_result") or {}).get("verification") != report.get("verification")):
            continue
        steps = saved.get("steps")
        if (not isinstance(steps, list) or not steps or len(steps) != report.get("steps")
                or any(not isinstance(a, dict) for a in steps) or saved.get("result_outcome") != "win"
                or not _all_touches_reviewed(saved, report)
                or any(not report.get(k) or saved.get(k) != report[k] for k in ("stage", "stage_id", "variant", "box_layout"))
                or saved.get("floor", report["floor"]) != report["floor"]
                or not isinstance(report.get("required"), dict) or not report["required"]
                or report["required"] != saved.get("skills")
                or not isinstance(report.get("elite"), dict) or report["elite"] != saved.get("elite")
                or any(type(v) is not int or not 0 <= v <= 3 for v in report["required"].values())
                or any(type(v) is not int or not 0 <= v <= 2 for v in report["elite"].values())
                or set(report["required"]) != set(report["elite"])):
            continue
        types = [a.get("type") for a in steps]
        if (any(not _action_complete(a, i) for i, a in enumerate(steps, 1))
                or {a["operator"] for a in steps if a.get("type") == "deploy"} != set(report["required"])):
            continue
        devices = [a for a in steps if a["type"] == "stage_device"]
        if not _devices_verified(saved, devices, report) or not _device_casts_verified(saved, report, folder):
            continue
        owners = {a["operator"]: a.get("owner") for a in steps if a.get("type") == "summon"}
        # Automatic shadows have no deployment gesture. A retreat still needs evidence on that tile.
        shadow = [a for a in steps if a.get("origin") == "automatic_summon" or a.get("operator") == "魂灵之影"]
        if shadow:
            events = saved.get("observed_events")
            if saved.get("replay_status") != "learning_only" or not isinstance(events, list):
                continue

            def verified_shadow(a):
                deployed = [s for s in steps[:a["n"]-1] if s["type"] == "deploy" and s["operator"] == "维什戴尔"]
                earlier = [s for s in shadow if s["tile"] == a["tile"] and s["n"] < a["n"]]
                if earlier:
                    # A second removal on the same tile needs a new cast and separate arrival frames.
                    last = earlier[-1]
                    deployed = [s for s in steps[last["n"]:a["n"]-1] if s["type"] in ("deploy", "skill")
                                and s["operator"] == "维什戴尔" and min(s["frames"]) > max(last["frames"])]
                return (a["type"] == "retreat" and a.get("origin") == "automatic_summon"
                        and a["operator"] == "魂灵之影" and a.get("owner") == "维什戴尔"
                        and a["operator"] not in owners and len(a["gestures"]) == 2 and len(a["frames"]) >= 2
                        and a["frames"][0] < a["frames"][-1] and deployed and any(
                            isinstance(event, dict) and event.get("kind") == "automatic_summon"
                            and all(event.get(k) == a[k] for k in ("operator", "owner", "tile"))
                            and isinstance(event.get("frames"), list) and event["frames"]
                            and all(type(i) is int and deployed[-1]["frames"][0] <= i < a["frames"][-1]
                                    for i in event["frames"]) for event in events))
            if not all(verified_shadow(a) for a in shadow):
                continue
            owners["魂灵之影"] = "维什戴尔"
        if (owners != report.get("summon_owner") or any(
                not isinstance(a.get("owner", a["operator"]), str)
                or a.get("owner", a["operator"]) not in report["required"]
                or a.get("owner") != owners.get(a["operator"]) for a in steps
                if a["type"] not in ("stage_device", "device_skill"))):
            continue
        if (all(t in ("deploy", "summon", "retreat", "skill", "stop_skill", "stage_device", "device_skill") for t in types)
                and types.count("deploy") + types.count("summon") + len(devices) == report.get("deploys")
                and types.count("skill") + types.count("stop_skill") == report.get("skills")
                and types.count("skill") == report.get("skill_activations")
                and types.count("retreat") == report.get("retreats")
                and types.count("summon") == report.get("summons")
                and types.count("stop_skill") == report.get("skill_stops")):
            return True
    return False


def _files_for_cleanup(folder, packet):
    """Use the recorder's manifest. Never follow screenshot paths from the shared capture cache."""
    files = [folder / "battle.mjpeg", folder / "battle.index.jsonl"]
    squad = folder / "opening-formation.jpg"
    recorded = _json(folder / "battle.video.json").get("formation")
    if recorded and squad.exists():
        if (not isinstance(recorded, dict) or squad.is_symlink() or squad.resolve() != squad
                or not squad.is_file() or squad.stat().st_size > 4 << 20
                or hashlib.sha256(squad.read_bytes()).hexdigest() != recorded.get("sha256")):
            return None
        files.append(squad)
    manifest = folder / "frames.jsonl"
    if manifest.is_file():
        with manifest.open(encoding="utf-8") as entries:
            for line in entries:
                try:
                    entry = json.loads(line)
                except ValueError:
                    return None
                match = FRAME.fullmatch(str(entry.get("file"))) if isinstance(entry, dict) else None
                if not match or int(match[1]) != entry.get("n"):
                    return None
                files.append(folder / entry["file"])
    # Copy names can still contain the pre-rename "_pending" directory.
    # Only consider the recorder's local copy, never the shared cache or a supplied path.
    plan = _json(folder / "plan.json")
    stage = plan.get("stage_name")
    for action in plan.get("actions") or []:
        if not isinstance(action, dict) or not isinstance(action.get("facing_ask_copy"), str):
            continue
        name = Path(action["facing_ask_copy"]).name
        if (isinstance(stage, str) and re.fullmatch(re.escape(stage) + r"_[0-9]+_[0-9]+_[0-9]{6}\.jpg", name)
                and Path(str(action.get("facing_ask"))).name == name):
            local = folder / "facing_ask" / name
            if local not in files:
                files.append(local)
    files.extend(p for p in packet.iterdir() if PREVIEW.fullmatch(p.name))
    for path in files:
        if path.is_symlink() or path.resolve() != path or (path.exists() and not path.is_file()):
            return None
    return [p for p in files if p.is_file()]


def _receipt(path, data):
    # Publish the check first, so a sharing violation or crash between unlinks is recoverable.
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as handle:
        tmp = Path(handle.name)
        json.dump(data, handle, ensure_ascii=False, indent=2)
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _release_files(folder, packet, info, report):
    receipt = packet / "video-cleaned.json"
    if receipt.resolve() != receipt or receipt.is_symlink():
        return
    prior = _json(receipt)
    if prior.get("phase") == "deleted":
        return
    files = _files_for_cleanup(folder, packet)
    if files is None:
        return
    audit = dict(recording=folder.name, deleted_frames=info["frames"], deleted_bytes=info["bytes"],
                 matched_steps=report["steps"], saved_plan=True)
    matching = all(prior.get(k) == v for k, v in audit.items())
    stamps = {f"{p.parent.name}/{p.name}": [p.stat().st_size, p.stat().st_mtime_ns] for p in files}
    if _complete_video(folder, info):
        audit["previews"] = sum(p.parent == packet for p in files)
        audit["facing_copies"] = sum(p.parent == folder / "facing_ask" for p in files)
        audit["keyframes"] = sum(p.parent == folder / "frames" for p in files)
        audit["released_bytes"] = sum(p.stat().st_size for p in files)
    elif matching and prior.get("phase") == "verified":
        known = prior.get("files")
        if not isinstance(known, dict) or any(known.get(k) != v for k, v in stamps.items()):
            return
        audit = {k: v for k, v in prior.items() if k != "files"}
    elif matching and "phase" not in prior and all(p.suffix == ".jpg" for p in files):
        # A previous release created a verified receipt for just the movie and its index.
        audit["previews"] = prior.get("previews", 0) + sum(p.parent == packet for p in files)
        audit["keyframes"] = sum(p.parent == folder / "frames" for p in files)
    else:
        return
    _receipt(receipt, dict(audit, phase="verified", files=stamps))
    for p in files:
        if p.is_symlink() or p.resolve() != p or stamps[f"{p.parent.name}/{p.name}"] != [
                p.stat().st_size, p.stat().st_mtime_ns]:
            return
        p.unlink(missing_ok=True)
    _receipt(receipt, dict(audit, phase="deleted"))
    return f"已核对 {folder.name} 的 {report['steps']} 步操作，已删除临时录屏和抽帧"


def release_video(folder, sessions=SESSIONS, evidence=EVIDENCE, handoffs=HANDOFFS, confirmed=CONFIRMED):
    """Keep the imported script and review evidence after releasing its temporary images."""
    folder = Path(folder).absolute()
    if (not desktop_recording(folder, sessions)
            or not all((folder / name).is_file() for name in
                       ("summary.txt", "snapshots.jsonl", "battle.video.json", "touches.jsonl"))):
        return None
    args = _json(folder / "meta.json").get("args")
    if (not isinstance(args, dict) or args.get("cmd") != "record" or not args.get("out")
            or Path(args["out"]).resolve() != folder.parent):
        return None
    plan, info = _json(folder / "plan.json"), _json(folder / "battle.video.json")
    for packet in Path(handoffs).absolute().glob("*/recognition.json"):
        if packet.resolve() != packet.absolute():
            continue
        handoff = _json(packet.with_name("handoff.json"))
        if (handoff.get("recording") != str(folder) or handoff.get("by") != "user"
                or not handoff.get("quote") or type(handoff.get("leaks")) is not int or handoff["leaks"] != 0):
            continue
        report = _json(packet)
        if (all(handoff.get(k) == report.get(k) for k in ("variant", "stage", "floor"))
                and _same_authorization(handoff, report, plan.get("result") or {})
                and _recognized(folder, plan, report, info, evidence, confirmed)):
            return _release_files(folder, packet.parent, info, report)
    return None


def release_ready(sessions=SESSIONS, evidence=EVIDENCE, handoffs=HANDOFFS, confirmed=CONFIRMED):
    """Review only completed handoffs. No enumeration of live recordings on the UI path."""
    for report in Path(handoffs).absolute().glob("*/recognition.json"):
        try:
            if report.resolve() != report or _json(report.with_name("video-cleaned.json")).get("phase") == "deleted":
                continue
            name = _json(report.with_name("handoff.json")).get("recording")
            if not isinstance(name, str) or not Path(name).is_absolute():
                continue
            message = release_video(Path(name), sessions, evidence, handoffs, confirmed)
            if message:
                yield message
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            yield f"录像清理稍后重试（{report.parent.name}，{exc}）"


def _discard_log(folder, sessions):
    """One recorder log can contain several visits. Never remove a shared log."""
    if not desktop_recording(folder, sessions):
        return
    suffix = "_" + folder.name.split("_", 1)[1] + "_recorder.txt"
    for path in folder.parent.glob("*_recorder.txt"):
        if (path.is_symlink() or path.resolve() != path or not path.is_file()
                or not path.name.endswith(suffix) or not path.name[:-len(suffix)].isdigit()):
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        starts = [line for line in text.splitlines() if line.startswith("recording to ")]
        if len(starts) == 1 and starts[0].startswith(f"recording to {folder}  ("):
            path.unlink()


def discard_completed(folder, sessions=SESSIONS, evidence=EVIDENCE):
    folder = Path(folder).absolute()
    if (not desktop_recording(folder, sessions) or not folder.is_dir()
            or not any((folder / f).is_file() for f in ("summary.txt", "context.json"))):
        return None
    meta = _json(folder / "meta.json").get("args") or {}
    if (meta.get("cmd") != "record" or not meta.get("out")
            or Path(meta["out"]).resolve() != folder.parent or not (folder / "snapshots.jsonl").is_file()):
        return None
    result = _json(folder / "plan.json").get("result") or {}
    if not result:
        # An interrupted recorder can still have captured the red HUD badge.
        with (folder / "snapshots.jsonl").open(encoding="utf-8", errors="replace") as snaps:
            for line in snaps:
                if '"leak_badge"' not in line:
                    continue
                try:
                    snap = json.loads(line)
                except ValueError:
                    continue
                if isinstance(snap, dict) and re.fullmatch(r"[×xX]?-[1-9]\d*", str(snap.get("leak_badge"))):
                    result = {"leaks_note": "录像出现漏怪标记，至少漏过 1 个"}
                    break
    reason = leak_reason(folder, result, evidence)
    if not reason:
        return release_video(folder, sessions, evidence)
    # Move the fully identified recording out of the library before erasing its frames.
    # A locked frame can then be retried without ever matching a different fight.
    trash = folder.with_name(".discard-" + folder.name)
    if trash.exists():
        raise FileExistsError(trash)
    folder.rename(trash)
    erase_discarded(trash, sessions)
    return f"已删除漏怪录像 {folder.name}（{reason}）"


def erase_discarded(path, sessions):
    path = Path(path).absolute()
    if (path.name.startswith(".discard-") and path.resolve() == path
            and desktop_recording(path.with_name(path.name[len(".discard-"):]), sessions)):
        _discard_log(path.with_name(path.name[len(".discard-"):]), sessions)
        shutil.rmtree(path)


def sweep(sessions=SESSIONS):
    for folder in Path(sessions).glob("*/pilot/battles/*"):
        try:
            if folder.name.startswith(".discard-"):
                erase_discarded(folder, sessions)
            elif (folder / "summary.txt").is_file() or (folder / "context.json").is_file():
                message = discard_completed(folder, sessions)
                if message:
                    yield message
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            yield f"录像清理稍后重试（{folder.name}，{exc}）"


if __name__ == "__main__":
    for message in release_ready():
        print(message)
