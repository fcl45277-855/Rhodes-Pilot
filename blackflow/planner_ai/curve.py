"""planner_ai/curve.py - learning curve: how many trained stages does the learned-priors planner need? (offline)

    python curve.py [--draws 5] [--ks 1,2,4,8,all]

For each held-out user_confirmed case and each k: learn the priors from k randomly chosen OTHER stages (draws
times, fixed seed), plan with priors.learned_plan, score against the user's plan (backtest.compare).  Writes
backtest/curve.json and a table into CURVE.md.  No LLM involved; it measures how fast the stage-independent
habits transfer.
"""
from __future__ import annotations

import argparse
import os
import random
import statistics
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backtest as BT    # noqa: E402
import common as C       # noqa: E402
import manifest as MF    # noqa: E402
import plan as P         # noqa: E402
import priors as PR      # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--draws", type=int, default=5)
    ap.add_argument("--ks", default="1,2,4,8,all")
    a = ap.parse_args(argv)
    man = MF.load()
    stages = sorted({e["stage"] for e in man["examples"] if e.get("included") and e.get("steps")})
    cases = BT.cases()
    packs = {c["case"]: C.load_json(os.path.join(BT.BT_DIR, "packs", f"{c['case']}.json")) for c in cases}
    rng = random.Random(20261113)
    rows = []
    for kk in a.ks.split(","):
        scores, valid, tiles, facing = [], 0, [], []
        for c in cases:
            others = [s for s in stages if s != c["stage"]]
            k = len(others) if kk == "all" else min(int(kk), len(others))
            for _ in range(1 if kk == "all" else a.draws):
                keep = set(rng.sample(others, k))
                pr = PR.learn([s for s in stages if s not in keep], manifest=man)
                plan = PR.learned_plan(packs[c["case"]], pr)
                e, _ = P.validate(plan, packs[c["case"]])
                cmp = BT.compare(plan, c["uc"])
                scores.append(cmp["score"])
                valid += not e
                tiles.append(cmp["parts"]["tiles"] or 0)
                facing.append(cmp["parts"]["facing"] or 0)
        rows.append({"k": kk, "runs": len(scores), "score": round(statistics.mean(scores), 3),
                     "score_sd": round(statistics.pstdev(scores), 3), "valid": valid,
                     "tiles": round(statistics.mean(tiles), 3), "facing": round(statistics.mean(facing), 3)})
        print(rows[-1])
    C.dump_json(os.path.join(BT.BT_DIR, "curve.json"), rows)
    L = ["# Learning curve (learned-priors planner, no LLM)", "",
         "Each held-out user win is planned from priors learned on k randomly chosen OTHER stages "
         f"({a.draws} draws per k, seed 20261113), using all user examples of those stages (`train_manifest.json`). "
         "Score = the back-test similarity to the user's own plan (BACKTEST.md). "
         "`python -B curve.py` regenerates this.", "",
         "| trained stages k | runs | mean score | sd | tiles part | facing part | valid |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['k']} | {r['runs']} | {r['score']:.3f} | {r['score_sd']:.3f} | {r['tiles']:.2f} | "
                 f"{r['facing']:.2f} | {r['valid']}/{r['runs']} |")
    with open(os.path.join(C.HERE, "CURVE.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
