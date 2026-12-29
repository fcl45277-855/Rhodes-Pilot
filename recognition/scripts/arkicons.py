"""Item icons (collectibles / parts of 黑流树海) by their picture.

An icon is the same sprite wherever it is drawn (收藏品 list, shop card, 零件箱, the 失与得 exchange tiles), only
its size and what lies behind it differ.  So every icon is brought to one form — the art cut free from its
background, its bounding box scaled into a 48x48 square, background zeroed — and compared by zero-mean normalised
correlation, with a little jitter in position and size.

Library: data/rogue_icons.npz  {names: [N], kinds: [N], thumbs: N x 48 x 48 x 3 uint8, src: [N]}; several
exemplars per name (different videos / pages).  Built by dev/tools/relic_build.py from labelled crops.
"""
import os

import numpy as np

SIZE = 64
_LIB = None
_W = None


def thumb(crop, size=SIZE, thr=30):
    """BGR crop with the icon near its centre -> (size x size x 3 uint8, background 0) or None when nothing stands
    out.  The background is what the crop's outer ring looks like; the icon is every blob that reaches into the
    middle of the crop."""
    import cv2
    h, w = crop.shape[:2]
    if h < 40 or w < 40:
        return None
    img = cv2.GaussianBlur(crop, (3, 3), 0).astype(np.int16)
    k = max(3, h // 20)
    ring = np.concatenate([img[:k].reshape(-1, 3), img[-k:].reshape(-1, 3), img[:, :k].reshape(-1, 3), img[:, -k:].reshape(-1, 3)])
    bg = np.median(ring, axis=0)
    m = (np.abs(img - bg).max(axis=2) > thr).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
    cx0, cx1, cy0, cy1 = int(w * 0.3), int(w * 0.7), int(h * 0.3), int(h * 0.7)
    keep = np.zeros_like(m)
    for i in range(1, n):
        x, y, bw, bh, a = st[i]
        if a < 30:
            continue
        if x < cx1 and x + bw > cx0 and y < cy1 and y + bh > cy0 and (lab[cy0:cy1, cx0:cx1] == i).any():
            keep[lab == i] = 1
    if keep.sum() < 150:
        return None
    # the art's dark parts are not background: everything inside the outline belongs to the icon
    cs, _ = cv2.findContours(keep, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(keep, cs, -1, 1, thickness=cv2.FILLED)
    ys, xs = np.nonzero(keep)
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    bw, bh = x1 - x0, y1 - y0
    if max(bw, bh) < 24:
        return None
    art = crop[y0:y1, x0:x1].copy()
    art[keep[y0:y1, x0:x1] == 0] = 0
    s = (size - 4) / float(max(bw, bh))
    nw, nh = max(1, int(round(bw * s))), max(1, int(round(bh * s)))
    art = cv2.resize(art, (nw, nh), interpolation=cv2.INTER_AREA)
    out = np.zeros((size, size, 3), np.uint8)
    ox, oy = (size - nw) // 2, (size - nh) // 2
    out[oy:oy + nh, ox:ox + nw] = art
    return out


def _weight(size):
    """Centre-heavy window: a part's coloured halo (the same for every part of its rarity) and the ragged rim of
    the cut-out count less than the art in the middle."""
    global _W
    if _W is None or _W.shape[0] != size:
        yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
        r2 = (xx - (size - 1) / 2.0) ** 2 + (yy - (size - 1) / 2.0) ** 2
        _W = (0.25 + 0.75 * np.exp(-r2 / (2 * (0.30 * size) ** 2)))[:, :, None]
    return _W


def _vec(t):
    v = (t.astype(np.float32) * _weight(t.shape[0])).reshape(-1)
    v -= v.mean()
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-6 else v


def variants(t):
    """The thumb and slightly shifted / resized copies of it (the cut-out is never exactly the same twice)."""
    import cv2
    out = [t]
    size = t.shape[0]
    for s in (0.84, 0.92, 1.08, 1.16):
        n = int(round(size * s))
        r = cv2.resize(t, (n, n), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
        c = np.zeros_like(t)
        if n <= size:
            o = (size - n) // 2
            c[o:o + n, o:o + n] = r
        else:
            o = (n - size) // 2
            c = r[o:o + size, o:o + size]
        out.append(c)
    base = list(out)
    for dx, dy in ((2, 0), (-2, 0), (0, 2), (0, -2)):
        for b in base[:1]:
            out.append(np.roll(np.roll(b, dx, axis=1), dy, axis=0))
    return out


def load(path=None):
    """-> {"names", "kinds", "mat" (N x D unit vectors)} or None when there is no library."""
    global _LIB
    if _LIB is None or path is not None:
        p = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_icons.npz")
        if not os.path.isfile(p):
            return None
        import json
        with np.load(p, allow_pickle=False) as z:
            thumbs = z["thumbs"]  # decompress only once
            lib = {"names": z["names"].astype(str).tolist(), "kinds": z["kinds"].astype(str).tolist(),
                   "thumbs": thumbs, "alike": json.loads(str(z["alike"])) if "alike" in z.files else {}}
        extra = []
        if path is None:
            try:
                extra = _learned()
            except (ValueError, OSError, RuntimeError):
                pass
        # Avoid re-copying the entire reference matrix for each local exemplar.
        mat = np.empty((len(thumbs)+len(extra), SIZE*SIZE*3), dtype=np.float32)
        for i, image in enumerate(thumbs):
            mat[i] = _vec(image)
        for i, (name, kind, image) in enumerate(extra, len(thumbs)):
            lib["names"].append(name)
            lib["kinds"].append(kind)
            mat[i] = _vec(image)
        lib["mat"] = mat
        if path is not None:
            return lib
        _LIB = lib
    return _LIB


def match(crop, lib=None, kinds=None, top=3):
    """Who is this icon?  -> [(name, score)] best first (one entry per name), [] when the crop shows no icon or
    there is no library.  kinds: only these kinds of the library ("relic", "part", ...)."""
    lib = lib or load()
    if lib is None:
        return []
    t = thumb(crop)
    if t is None:
        return []
    q = np.stack([_vec(v) for v in variants(t)])
    sc = (lib["mat"] @ q.T).max(axis=1)              # (this order: q @ mat.T takes the slow path, 4 s instead of 0.01 s)
    return _rank(lib, sc, kinds, top)


def _rank(lib, sc, kinds, top):
    best = {}
    for i, s in enumerate(sc):
        if kinds and lib["kinds"][i] not in kinds:
            continue
        nm = lib["names"][i]
        if s > best.get(nm, -2):
            best[nm] = float(s)
    return sorted(best.items(), key=lambda kv: -kv[1])[:top]


SCORE_MIN, MARGIN_MIN = 0.88, 0.05      # leave-one-video-out on 6405 crops: 86.8 % accepted, 99.89 % of those right


def identify(crop, lib=None, kinds=None):
    """Name an icon, or say honestly that it cannot be named.
    -> None (no icon in the crop / no library) or {"name": str | None, "or": [look-alike names it could equally
    be], "score", "margin", "best": the top name even when not accepted}.
    Accepted (name set) when the best score is >= SCORE_MIN and it leads every name that is not a known look-alike
    of it by >= MARGIN_MIN.  Look-alikes that score within MARGIN_MIN of the winner are returned in "or": the
    pictures are nearly the same (the 新典训 manuals, the class recruit tickets), so one of them it is."""
    lib = lib or load()
    if lib is None:
        return None
    return _accept(lib, match(crop, lib, kinds, top=8))


def identify_many(crops, lib=None, kinds=None):
    """Compare all tiles against all exemplars at every scale in one matrix pass.
    Cached rankings apply only to unchanged pixels from the previous page and
    are cleared when learning an exemplar. The acceptance thresholds are shared.
    """
    crops = list(crops)
    if not crops:
        return []
    lib = lib or load()
    if lib is None:
        return [None] * len(crops)
    selected = tuple(kinds or ())
    prior = lib.get("_page", {}) if lib is _LIB else {}
    keys, results, pending = [], {}, {}
    for crop in crops:
        key = (selected, crop.shape, crop.dtype.str, crop.tobytes())
        keys.append(key)
        if key in prior:
            results[key] = prior[key]
        elif key not in pending:
            t = thumb(crop)
            if t is None:
                results[key] = []
            else:
                pending[key] = t
    # Bound temporary memory even on an unusually long list of tiles.
    entries = list(pending.items())
    for first in range(0, len(entries), 24):
        batch = entries[first:first+24]
        queries = np.stack([_vec(v) for _, t in batch for v in variants(t)])
        scores = (lib["mat"] @ queries.T).reshape(len(lib["names"]), len(batch), -1).max(axis=2)
        for (key, _), column in zip(batch, scores.T):
            results[key] = _rank(lib, column, selected, 8)
    if lib is _LIB:
        lib["_page"] = results if len(keys) <= 64 else {}
    return [_accept(lib, results[k]) for k in keys]


def _accept(lib, res):
    if not res:
        return None
    top, sc = res[0]
    alike = set(lib.get("alike", {}).get(top, ()))
    rest = [s for n, s in res[1:] if n not in alike]
    margin = sc - (rest[0] if rest else 0.0)
    close = [n for n, s in res[1:] if n in alike and sc - s < MARGIN_MIN]
    ok = sc >= SCORE_MIN and margin >= MARGIN_MIN
    return {"name": top if ok else None, "or": close if ok else [], "score": round(sc, 3), "margin": round(margin, 3), "best": top}


LEARN_DIR = os.path.join(os.environ.get("ARKFAST_HOME") or os.path.expanduser("~/.arkfast"), "cache", "item_icons")
LEARN_MAX = 6                             # pictures kept per name


def learn(name, kind, crop):
    """Keep a picture of an item whose name the game itself just printed (the 失与得 page writes the selected item's
    name): <LEARN_DIR>/<kind>__<name>__<n>.png, added to the library in memory at once.  Nothing is kept when the
    library already knows this very picture (score >= 0.97) or LEARN_MAX pictures of the name are there."""
    if os.environ.get("ARKFAST_OFFLINE"):
        return False
    import cv2
    import re
    t = thumb(crop)
    if t is None or not name:
        return False
    lib = load()
    if lib is not None:
        v = _vec(t)
        idx = [i for i, n in enumerate(lib["names"]) if n == name]
        if idx and float((lib["mat"][idx] @ v).max()) >= 0.97:
            return False
        # A near-exact, contradictory exemplar is more likely to be a
        # shifted list or stale selection than a new spelling for this icon.
        current = identify(crop, lib, (kind,))
        if (current and current["name"] and current["name"] != name
                and current["score"] >= .97):
            return False
    os.makedirs(LEARN_DIR, exist_ok=True)
    safe = re.sub(r'[\/:*?"<>|]', "_", name)
    have = [f for f in os.listdir(LEARN_DIR) if f.startswith(f"{kind}__{safe}__")]
    if len(have) >= LEARN_MAX:
        return False
    cv2.imencode(".png", crop)[1].tofile(os.path.join(LEARN_DIR, f"{kind}__{safe}__{len(have)}.png"))
    if lib is not None:
        lib["names"].append(name)
        lib["kinds"].append(kind)
        lib["mat"] = np.vstack([lib["mat"], _vec(t)[None]])
        lib.pop("_page", None)
    return True


def _learned():
    """[(name, kind, thumb)] of the pictures learn() kept."""
    import cv2
    out = []
    folder = os.environ.get("ARKFAST_ICON_DIR") if os.environ.get("ARKFAST_OFFLINE") else LEARN_DIR
    if not folder or not os.path.isdir(folder):
        return out
    for f in sorted(os.listdir(folder)):
        p = f[:-4].split("__")
        if len(p) != 3 or not f.endswith(".png"):
            continue
        img = cv2.imdecode(np.fromfile(os.path.join(folder, f), dtype=np.uint8), cv2.IMREAD_COLOR)
        t = thumb(img) if img is not None else None
        if t is not None:
            out.append((p[1], p[0], t))
    return out
