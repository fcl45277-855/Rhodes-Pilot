"""Bounded battle tile comparison.
Run with the ark venv (cv2 + numpy; the pilot's python has neither), read-only:
    ~/.arkfast/venv/Scripts/python.exe -I tools/tile_probe.py <shot.jpg> <baseline.jpg> <cx,cy> [w,h]
prints one JSON line: {"diff": mean abs grey diff of the best-aligned ROI (0-255), "shift": [dx,dy], ...}.
The ROI is w×h (default 64×48) centred on cx,cy (1280×720 tap coords); the shot ROI is slid ±6 px over the
baseline to absorb a little camera jitter, and the smallest diff wins.
"""
import json
import sys

import cv2
import numpy as np

SLIDE = 6


def grey(path):
    if str(path).endswith(".npz"):
        with np.load(path, allow_pickle=False) as data:
            return data["grey"]
    try:                                   # cv2.imread cannot open non-ASCII paths on Windows (遗忘时间/…)
        img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    except OSError:
        img = None
    if img is None:
        raise SystemExit(json.dumps({"error": f"cannot read {path}"}))
    if img.shape[1] != 1280 or img.shape[0] != 720:
        img = cv2.resize(img, (1280, 720), interpolation=cv2.INTER_AREA)
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return cv2.GaussianBlur(g, (5, 5), 0)


def probe(shot, base, cx, cy, w=64, h=48):
    a, b = grey(shot), grey(base)
    return region_diff(a, b, cx, cy, w, h)


def region_diff(a, b, cx, cy, w=64, h=48):
    x0, y0 = cx - w // 2, cy - h // 2
    ref = b[y0:y0 + h, x0:x0 + w]
    best = None
    for dy in range(-SLIDE, SLIDE + 1, 2):
        for dx in range(-SLIDE, SLIDE + 1, 2):
            roi = a[y0 + dy:y0 + dy + h, x0 + dx:x0 + dx + w]
            if roi.shape != ref.shape:
                continue
            d = float(np.mean(np.abs(roi - ref)))
            if best is None or d < best[0]:
                best = (d, dx, dy)
    return {"diff": round(best[0], 2), "shift": [best[1], best[2]], "roi": [x0, y0, w, h]}


def main(argv):
    if len(argv) == 6 and argv[1] in ("--yiwang", "--paired-slots"):
        # Check the two occupied slots against their own recorded colors.
        points = json.loads(argv[3])
        image = cv2.imdecode(np.fromfile(argv[2], dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape != (720, 1280, 3):
            raise ValueError("未取得完整开局帧")
        shot = cv2.GaussianBlur(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32), (5, 5), 0)
        empty, gold = grey(argv[4]), grey(argv[5])
        scores = [[region_diff(shot, ref, *xy)["diff"] for xy in points] for ref in [empty, gold]]
        with np.load(argv[5], allow_pickle=False) as data:
            colors = data["colors"]
        for i, (x, y) in enumerate(points[:2]):
            roi = cv2.GaussianBlur(image[y-24:y+24, x-32:x+32], (5, 5), 0)
            scores[1][i] = max(scores[1][i], float(cv2.absdiff(roi, colors[i]).mean()))
        print(json.dumps(scores))
        return
    if len(argv) >= 5 and argv[1] == "--layouts":
        # Compare every random slot and a static camera control on the same frame.
        shot = grey(argv[2])
        points = json.loads(argv[3])
        scores = []
        for path in argv[4:]:
            ref = grey(path)
            scores.append([region_diff(shot, ref, *xy)["diff"] for xy in points])
        print(json.dumps(scores))
        return
    if len(argv) < 4:
        raise SystemExit(__doc__)
    cx, cy = (int(v) for v in argv[3].split(","))
    w, h = (int(v) for v in argv[4].split(",")) if len(argv) > 4 else (64, 48)
    print(json.dumps(probe(argv[1], argv[2], cx, cy, w, h)))


if __name__ == "__main__":
    main(sys.argv)
