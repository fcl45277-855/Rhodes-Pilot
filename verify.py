"""Verify the extracted release without accessing a live emulator."""
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
BF = ROOT / "blackflow"
sys.dont_write_bytecode = True
sys.path.insert(0, str(BF / "desktop_app"))
import session
from bfpilot import autoreplay, battleflow, engine, types as T

def check(condition, detail):
    if not condition:
        raise ValueError(detail)

def main():
    with sqlite3.connect((BF / "blackflow.db").as_uri() + "?mode=ro", uri=True) as db:
        check(db.execute("pragma quick_check").fetchone()[0] == "ok", "数据库完整性异常")
    squads = session.squads()
    check(all(s in squads for s in ("多边贸易分队","文明开化分队")), "缺少分队")
    cfg = session.settings({})
    check(cfg["ending"] == "I" and cfg["angelina_f1_auto"] and not cfg["record"], "会话默认值异常")
    manual = session.runtime_config(session.settings({"angelina_f1_auto": False}))
    check(manual["manual_battles_only"] and not manual["angelina_f1_auto"], "未遵守手动战斗设置")
    pd = engine.load_pd()
    entries = autoreplay.entries(pd)
    files = list((BF / "battle_plans/user_confirmed").glob("*.json"))
    check(len(files) >= 13, "缺少战斗方案")
    # Learning samples have a separate index. They must never be attached to an auto-replay entry.
    shared = BF / "planner_ai/shared_playbooks.json"
    learned = json.loads(shared.read_text(encoding="utf-8"))["zero_leak_samples"].get("learning_only", {})
    check(set(learned) <= {f.name for f in files}, "缺少已登记的手打学习样本")
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        if f.name in learned or data.get("replay_status") == "learning_only":
            steps, errors = autoreplay.steps_from_user_confirmed(data, {}, review_only=True)
            check(data.get("replay_status") == "learning_only" and data.get("result_outcome") == "win"
                  and learned.get(f.name) == data.get("dated_plan")
                  and data.get("dated_plan") in battleflow.zero_leak_allowlist(shared)
                  and type(data.get("floor")) is int and data["floor"] >= 1 and steps and not errors
                  and {s.operator for s in steps if s.note != "关卡装置"} == set(data["skills"]) == set(data["elite"]),
                  "手打学习样本登记或操作不完整 " + f.name)
            check(not any(e.get("plan_file") == f.name for e in entries)
                  and all(pair[1] != f.name for pair in autoreplay.PERSONAL_PLAYBOOKS.values())
                  and f.name not in autoreplay.OPENING_PLAN_FILES.values(), "学习样本误接入自动战斗 " + f.name)
        else:
            check(data.get("steps") and any(e["plan_file"] == f.name and e["stage"] == data["stage"]
                                           for e in entries), "未挂接战斗方案 " + f.name)
        for feature in autoreplay.stage_feature_checks(pd,data["stage"]):
            for ref in feature.get("approved_layouts", []) or [feature.get("baseline")]:
                if ref:
                    check((BF / "battle_plans" / ref).is_file(), f"缺少地图变体识别参考 {ref}")
    print(f"已检查 {len(files)} 份战斗方案及其箱位参考")
    for stage in autoreplay.OPENING_RECORDINGS:
        st = T.RunState(floor=1, life=6, squad=[T.OperatorEntry("予愿安洁莉娜", source="initial")])
        st.flags.update(battle_stage_floor=1,battle_stage=stage,battle_emergency=False,battle_kind_text="作战")
        names = ["予愿安洁莉娜","深海色","冬时"]
        page = T.Page(T.PageKind.FORMATION, payload=T.FormationPage(members=[T.Member(n) for n in names]))
        bc = battleflow.battle_context(st,page)
        candidates,why = autoreplay.opening_candidates(SimpleNamespace(state=st,pd=pd),page,bc,"normal")
        replay,why2 = autoreplay.match(pd,page,bc,"normal",candidates=candidates)
        check(replay and replay.steps, f"{stage} 未能加载：{why} {why2}")
        print(f"{stage} · {len(replay.steps)} 步")
    chapters = list((ROOT/"knowledge/integrated").glob("[0-9]*.md"))
    sources = list((ROOT/"knowledge/sources").glob("*.md"))
    overlays = list((BF/"pilot_live/policy_overlays").glob("*.json"))
    check(len(chapters) == 6 and sources and overlays and entries,"缺少知识资料")
    for file in (BF/"pilot_live/specs").glob("*.json"):
        json.loads(file.read_text(encoding="utf-8-sig"))
    print(f"离线检查通过 · {len(squads)} 个分队，{len(overlays)} 份追加规则，6 章手册，{len(sources)} 篇来源笔记")

if __name__ == "__main__":
    main()

