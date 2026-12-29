"""One-glance review sheets for a recording (ark venv: cv2 / numpy).  Reads the recording's own files only.

    ~/.arkfast/venv/Scripts/python.exe -I -B review.py <recording dir>      (or: recorder.py review <dir>)

writes <rec>/review/
    unit_<seq>_<name>_<r>_<c>.png   that unit's tile crops over time (frame time, arrowhead / clean flags) and the
                                    facing verdict in the title row
    index.md                        one line per unit: verdict, source, frames, the question if any
    labels.tsv                      rows in fixtures/facing_labels.tsv format (stage, frames dir, first, last,
                                    r,c=dir) for the user to correct and append, so the classifier set grows
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import vision  # noqa: E402

DIR_EN_CN = {"right": "右", "left": "左", "down": "下", "up": "上", None: "?"}
LETTER = {"左": "L", "右": "R", "下": "D", "上": "U"}


def _put(img, text, xy, scale=0.45, color=(0, 255, 255)):
    cv2.putText(img, text, xy, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(img, text, xy, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1, cv2.LINE_AA)


def main(rec):
    with open(os.path.join(rec, "plan.json"), encoding="utf-8") as f:
        plan = json.load(f)
    stage = plan.get("stage_name")
    m = vision.stage_map(stage) if stage else None
    if m is None:
        print("no stage map for %r" % stage)
        return 2
    frames = []
    fp = os.path.join(rec, "frames.jsonl")
    if os.path.exists(fp):
        with open(fp, encoding="utf-8") as f:
            frames = [json.loads(ln) for ln in f if ln.strip()]
    vis = {}
    vp = os.path.join(rec, "vision.jsonl")
    if os.path.exists(vp):
        with open(vp, encoding="utf-8") as f:
            for ln in f:
                if ln.strip():
                    d = json.loads(ln)
                    vis[d["file"]] = d.get("res") or {}
    out = os.path.join(rec, "review")
    os.makedirs(out, exist_ok=True)
    index, labels = ["# 朝向核对 (%s)" % stage, ""], []
    t0 = plan.get("recording", {}).get("battle_start_t")
    for a in plan.get("actions") or []:
        if a["type"] != "deploy" or not a.get("tile"):
            continue
        r, c = a["tile"]
        x, y, tw = vision.tile_geom(m, r, c)
        R = int(0.75 * tw)
        t_from = (a.get("window") or {}).get("wall", [None, None])[1] or 0
        crops = []
        used = []
        for fr in frames:
            if fr.get("t") is None or fr["t"] < t_from + 1.0:
                continue
            res = vis.get(fr["file"]) or {}
            rec_t = (res.get("tiles") or {}).get("%d,%d" % (r, c))
            if res.get("view") != "normal" or rec_t is None:
                continue
            img = vision.read(os.path.join(rec, fr["file"]))
            if img is None:
                continue
            crop = img[max(0, y - int(1.3 * R)):y + R, max(0, x - R):x + R].copy()
            if crop.size == 0:
                continue
            crop = cv2.resize(crop, (160, int(160 * crop.shape[0] / max(1, crop.shape[1]))))
            tag = LETTER.get(rec_t.get("arrow"), "-") + ("" if rec_t.get("clean") else "*")
            _put(crop, "%s %s" % (fr["file"].split("_")[1][:6], tag), (3, 14))
            crops.append(crop)
            used.append(fr)
            if len(crops) >= 12:
                break
        d = DIR_EN_CN.get(a.get("direction"))
        head = "#%d %s %d,%d -> %s (%s)" % (a["seq"], a.get("operator") or "?", r, c, d, a.get("direction_source"))
        name = "unit_%02d_%s_%d_%d.png" % (a["seq"], a.get("operator") or "x", r, c)
        if crops:
            h = max(cc.shape[0] for cc in crops)
            crops = [cv2.copyMakeBorder(cc, 0, h - cc.shape[0], 0, 2, cv2.BORDER_CONSTANT) for cc in crops]
            sheet = np.hstack(crops)
            bar = np.zeros((26, sheet.shape[1], 3), np.uint8)
            title = "#%d %d,%d -> %s (%s)" % (a["seq"], r, c, {"right": "R", "left": "L", "down": "D", "up": "U"}.get(
                a.get("direction"), "?"), a.get("direction_source"))           # cv2 cannot draw CJK: see index.md
            _put(bar, title, (4, 18), 0.5)
            cv2.imencode(".png", np.vstack([bar, sheet]))[1].tofile(os.path.join(out, name))
        index.append("- %s  %s 张截图%s%s" % (head, len(used), ("  ![](%s)" % name) if crops else "",
                                            ("  问题: " + a["question"]) if a.get("question") else ""))
        if used:
            first = os.path.basename(used[0]["file"])[:4]
            last = os.path.basename(used[-1]["file"])[:4]
            labels.append("\t".join([stage, os.path.join(rec, "frames").replace("\\", "/"), first, last,
                                     "%d,%d=%s" % (r, c, d if a.get("direction_source") in
                                                   ("observed", "no_marker+model", "model", "user", "sprite") else "?")]))
    with open(os.path.join(out, "index.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(index) + "\n\n(* = 画面不干净，不计票; L/R/D = 看到箭头; - = 没看到箭头)\n")
    with open(os.path.join(out, "labels.tsv"), "w", encoding="utf-8", newline="\n") as f:
        f.write("# 核对后改正方向，追加到 fixtures/facing_labels.tsv\n" + "\n".join(labels) + "\n")
    print("review: %s (%d units)" % (out, len(index) - 2))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1]))
