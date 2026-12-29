"""battlerec v2 vision worker (ark venv python only: cv2 / numpy).  Reads image files, never talks to arkd or the
game, never sends input.  Started by visionlink.py at low priority; models load once.

    ~/.arkfast/venv/Scripts/python.exe -I -B vision_worker.py            JSON lines on stdin / stdout:
        in : {"id": 7, "frame": "<path>.jpg", "stage": "急不可耐", "tiles": [[2,5]], "bg": "<path>|null"}
             {"cmd": "ping"} | {"cmd": "quit"}
        out: {"ready": true, "pid": N} once, then {"id": 7, "ok": true, "res": {...vision.analyze...}}
             or {"id": 7, "ok": false, "error": "..."}
        exits on EOF (the recorder died), "quit", 15 min idle or 3 h in total.
    ~/.arkfast/venv/Scripts/python.exe -I -B vision_worker.py --batch <recording dir> [--stage X] [--force]
        analyses every frame of frames.jsonl (or frames/*.jpg) that vision.jsonl does not have yet and appends
        the results to vision.jsonl (offline re-analysis: `recorder.py summarize <rec> --vision`).
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

IDLE_S, LIFE_S = 900, 3 * 3600


def low_priority():
    if os.name == "nt":
        try:
            import ctypes
            k = ctypes.windll.kernel32
            k.SetPriorityClass(k.GetCurrentProcess(), 0x4000)       # BELOW_NORMAL_PRIORITY_CLASS
        except Exception:  # noqa: BLE001 - best effort
            pass
    else:
        try:
            os.nice(5)
        except OSError:
            pass


def _load():
    import cv2
    cv2.setNumThreads(2)                                            # leave the CPU to the emulator and arkd
    import vision
    return vision


def serve():
    low_priority()
    for st in (sys.stdin, sys.stdout):                  # -I ignores PYTHONIOENCODING: pipes default to the ANSI page
        if hasattr(st, "reconfigure"):
            st.reconfigure(encoding="utf-8", errors="replace")
    out = sys.stdout
    try:
        vision = _load()
    except Exception as ex:  # noqa: BLE001
        out.write(json.dumps({"ready": False, "error": "%s: %s" % (type(ex).__name__, ex)}) + "\n")
        out.flush()
        return 2
    out.write(json.dumps({"ready": True, "pid": os.getpid()}) + "\n")
    out.flush()
    t_start = last = time.time()
    for line in sys.stdin:
        now = time.time()
        if now - last > IDLE_S or now - t_start > LIFE_S:
            break
        last = now
        line = line.strip()
        if not line:
            continue
        try:
            job = json.loads(line)
        except ValueError:
            continue
        if job.get("cmd") == "quit":
            break
        if job.get("cmd") == "ping":
            out.write(json.dumps({"pong": True}) + "\n")
            out.flush()
            continue
        try:
            res = vision.analyze_file(job["frame"], job["stage"], tiles=[tuple(t) for t in job.get("tiles") or []],
                                      bg_path=job.get("bg"), maa=job.get("maa", True))
            msg = {"id": job.get("id"), "ok": "error" not in res, "res": res}
            if "error" in res:
                msg["error"] = res["error"]
        except Exception as ex:  # noqa: BLE001 - one bad frame must not stop the worker
            msg = {"id": job.get("id"), "ok": False, "error": "%s: %s" % (type(ex).__name__, str(ex)[:300])}
        out.write(json.dumps(msg) + "\n")               # ASCII-only lines: no code-page trouble on either side
        out.flush()
    return 0


def batch(rec, stage=None, force=False):
    """offline: analyse the recording's frames that vision.jsonl lacks (or all with --force)."""
    low_priority()
    vision = _load()
    meta = {}
    mp = os.path.join(rec, "meta.json")
    if os.path.exists(mp):
        with open(mp, encoding="utf-8") as f:
            meta = json.load(f)
    frames = []
    fp = os.path.join(rec, "frames.jsonl")
    if os.path.exists(fp):
        with open(fp, encoding="utf-8") as f:
            frames = [json.loads(ln) for ln in f if ln.strip()]
    elif os.path.isdir(os.path.join(rec, "frames")):
        frames = [{"n": i, "file": "frames/" + n} for i, n in enumerate(sorted(os.listdir(os.path.join(rec, "frames"))))
                  if n.lower().endswith(".jpg")]
    stage = stage or meta.get("stage") or (meta.get("args") or {}).get("stage")
    if not stage or stage == "auto":
        st = os.path.join(rec, "state.json")
        if os.path.exists(st):
            with open(st, encoding="utf-8") as f:
                stage = json.load(f).get("stage")
    if not stage:
        print("no stage known for %s; pass --stage" % rec)
        return 2
    vp = os.path.join(rec, "vision.jsonl")
    done = set()
    if os.path.exists(vp) and not force:
        with open(vp, encoding="utf-8") as f:
            for ln in f:
                if ln.strip():
                    done.add(json.loads(ln).get("file"))
    bg = next((fr["file"] for fr in frames if fr.get("reason") == "start"), None)
    n = 0
    with open(vp, "w" if force else "a", encoding="utf-8", newline="\n") as fo:
        for fr in frames:
            if fr["file"] in done:
                continue
            path = os.path.join(rec, fr["file"])
            if not os.path.exists(path):
                continue
            res = vision.analyze_file(path, stage, tiles=fr.get("tiles") or [],
                                      bg_path=os.path.join(rec, bg) if bg else None)
            fo.write(json.dumps({"n": fr.get("n"), "file": fr["file"], "t": fr.get("t"), "res": res},
                                ensure_ascii=False) + "\n")
            n += 1
    print("vision: %d frame(s) analysed -> %s" % (n, vp))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    a = sys.argv[1:]
    if a and a[0] == "--batch":
        st = a[a.index("--stage") + 1] if "--stage" in a else None
        sys.exit(batch(a[1], st, "--force" in a))
    sys.exit(serve())
