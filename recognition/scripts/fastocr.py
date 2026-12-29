"""Optional 1280×720 OCR backend. Same local detector, recognizer and vocabulary as MAA.

Only enabled by scripts/setup_fast_ocr.py in this checkout. Use fixed DirectML
shapes, decode CTC top-1 on the adapter and transfer two scalars per time step.
Keep MAA available for small regions, ambiguous digits and unsupported images.
"""
from __future__ import annotations

import hashlib
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import sys
import threading

BASE = Path(__file__).resolve().parents[2] / ".runtime" / "fastocr"
BATCH = 6
WIDTHS = (320, 640, 1152, 2048)
DETECT = (960, 544)
PANEL_ROI = (810, 100, 470, 480)
VERSION = 2
PORTRAITS = 64


@lru_cache(maxsize=1)
def _input_table():
    """Exactly the original float32 expression for each possible input byte."""
    import numpy as np
    return np.arange(256, dtype=np.float32) * (2/255) - 1


def _normalized(data):
    # Converting a padded 6x2048 batch to float and then doing two full
    # arithmetic passes allocates up to 3 large intermediates on every page.
    import cv2
    return cv2.LUT(data.reshape(-1, data.shape[-1]), _input_table()).reshape(data.shape)


def signature(model, cache):
    paths = [model / k for k in ("det.onnx", "rec.onnx", "keys.txt")] + [cache / "top1.onnx"]
    if (cache / "portraits.onnx").exists():
        paths.append(cache / "portraits.onnx")
    hashes = {}
    for f in paths:
        with f.open("rb") as src:
            value = hashlib.sha256()
            for buf in iter(lambda: src.read(1024 * 1024), b""):
                value.update(buf)
            hashes[f.name] = value.hexdigest()
    return {"version": VERSION, "python": sys.implementation.cache_tag, "sha256": hashes}


def load(model, cache=BASE):
    """Never install packages or swap models while a run is active."""
    spec = cache / "enabled.json"
    if os.environ.get("ARKFAST_FAST_OCR", "1") == "0" or not spec.is_file():
        return None
    config = json.loads(spec.read_text("utf-8"))
    if config["source"] != signature(model, cache):
        raise ValueError("OCR resources changed, re-run scripts/setup_fast_ocr.py")
    return FastOCR(model, cache, int(config["device"]))


def _session(ort, file, device, dims):
    opts = ort.SessionOptions()
    opts.enable_mem_pattern = False
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    opts.log_severity_level = 3
    for i, n in enumerate(dims):
        opts.add_free_dimension_override_by_name("DynamicDimension." + str(i), n)
    provider = "DmlExecutionProvider"
    if provider not in ort.get_available_providers():
        raise RuntimeError("no DirectML provider")
    s = ort.InferenceSession(str(file), sess_options=opts, providers=[(provider, {"device_id": device})])
    if s.get_providers()[0] != provider:
        raise RuntimeError("DirectML initialization failed")
    s.disable_fallback()
    if len(s.get_inputs()) > 1:
        return lambda feeds: s.run(None, feeds)
    name = s.get_inputs()[0].name
    return lambda x: s.run(None, {name: x})


class FastOCR:
    def __init__(self, model, cache, device):
        import numpy as np
        import cv2
        deps = str(cache / "runtime")
        sys.path.insert(0, deps)
        try:
            import onnxruntime as ort
            import pyclipper
        finally:
            sys.path.remove(deps)
        self.ort, self.clip = ort, pyclipper
        self.device, self.model = device, cache / "top1.onnx"
        self.keys = [""] + (model / "keys.txt").read_text("utf-8").splitlines() + [" "]
        self.detector = _session(ort, model / "det.onnx", device, (1, DETECT[1], DETECT[0]))
        self.panel_detector = None
        self.detector_path = model / "det.onnx"
        self.recognizers = {}
        self.digit_recognizer = None
        self._model_locks = {key: threading.Lock() for key in (*WIDTHS, "digits", "panel")}
        self._preparing = False
        # A lookup preserves float32 preprocessing exactly for all 256 byte values.
        self.lut = ((np.arange(256, dtype=np.float32)[:, None, None] - np.float32([.485, .456, .406])*255)
                    / (np.float32([.229, .224, .225])*255))
        self.scale = np.float32([DETECT[0]/1280, DETECT[1]/720])
        self.cache = {}
        self.portraits = None
        self._disabled_portraits = not (cache / "portraits.onnx").exists()

    def _load_shape(self, key):
        """Publish a session only after DirectML successfully built that exact shape."""
        with self._model_locks[key]:
            if key == "digits":
                if self.digit_recognizer is None:
                    self.digit_recognizer = _session(self.ort, self.model, self.device, (1, 320))
            elif key == "panel":
                if self.panel_detector is None:
                    self.panel_detector = _session(self.ort, self.detector_path, self.device, (1, 480, 480))
            elif key not in self.recognizers:
                self.recognizers[key] = _session(self.ort, self.model, self.device, (BATCH, key))

    def prepare_ui(self):
        """Compile common models during device startup. No capture or inference.

        One worker, no queue ahead of an unrelated foreground read. A failed
        warm-up leaves the normal on-demand path and its fallback intact.
        """
        from concurrent.futures import ThreadPoolExecutor
        if self._preparing:
            return

        def prepare():
            for key in (320, 640, "digits", 1152, 2048, "panel"):
                try:
                    self._load_shape(key)
                except Exception:
                    return

        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ui-shapes")
        try:
            pool.submit(prepare)
            self._preparing = True
        finally:
            pool.shutdown(wait=False)

    def portrait_bounds(self, entries, queries):
        """Upper bounds only. Exact OpenCV comparisons still decide the name."""
        import numpy as np
        if self._disabled_portraits or not 1 <= len(queries) <= 10:
            return None
        rows = [j for j, (_, p) in enumerate(entries) if p.shape == (117, 185, 3) and p.dtype == np.uint8]
        if len(rows) < 32:
            return None
        feeds = {}
        for scale, size in enumerate((68, 72, 76)):
            tiles = [q[scale] for q in queries]
            if any(t.shape != (size, size, 3) for t in tiles):
                return None
            array = np.stack(tiles).transpose(0, 3, 1, 2).astype("float64")
            array -= array.mean((2, 3), keepdims=True)
            norm = np.sqrt((array*array).sum((1, 2, 3), keepdims=True))
            if norm.min() < 1:
                return None
            dim = size // 4
            blocks = (array / norm).reshape(len(queries), 3, dim, 4, dim, 4).mean(axis=(3, 5))
            q = np.zeros((10, 3, dim, dim), np.float32)
            q[:len(queries)] = blocks * (16/size)
            residual = np.zeros((1, 10, 1, 1), np.float32)
            residual[0, :len(queries), 0, 0] = np.sqrt(np.maximum(0, 1 - 16*(blocks*blocks).sum((1, 2, 3))))
            feeds["q"+str(size)] = q
            feeds["rq"+str(size)] = residual
        try:
            if self.portraits is None:
                file = self.model.with_name("portraits.onnx")
                self.portraits = _session(self.ort, file, self.device, ())
            out = np.ones((len(entries), len(queries)), np.float32)
            batch = np.zeros((PORTRAITS, 3, 117, 185), np.float32)
            for first in range(0, len(rows), PORTRAITS):
                indices = rows[first:first+PORTRAITS]
                data = np.stack([entries[i][1] for i in indices])
                batch[:len(data)] = data.transpose(0, 3, 1, 2)
                batch *= 1/128
                batch -= 1
                scores = self.portraits(dict(p=batch, **feeds))[0]
                if scores.shape != (PORTRAITS, 10) or not np.isfinite(scores).all():
                    raise ValueError("invalid portrait bounds")
                out[indices] = scores[:len(data), :len(queries)]
            return out
        except Exception:
            self._disabled_portraits = True
            return None

    def _boxes(self, frame):
        import cv2
        import numpy as np
        h0, w0 = frame.shape[:2]
        detector, shape, scale = self.detector, DETECT, self.scale
        if (w0, h0) == PANEL_ROI[2:]:
            if self.panel_detector is None:
                self._load_shape("panel")
            detector, shape, scale = self.panel_detector, (480, 480), np.float32([480/w0, 480/h0])
        small = cv2.LUT(cv2.resize(frame, shape), self.lut)
        prob = detector(np.ascontiguousarray(small.transpose(2, 0, 1)[None]))[0][0, 0]
        if prob.shape != small.shape[:2] or not np.isfinite(prob).all():
            raise ValueError("invalid detector output")
        mask = (prob * 255 >= 77).astype("uint8")
        contours = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]
        clip = self.clip
        for contour in contours:
            if len(contour) < 3:
                continue
            rect = cv2.minAreaRect(contour)
            w, h = rect[1]
            if max(w, h) < 3 or min(w, h) <= 0:
                continue
            x, y, dx, dy = cv2.boundingRect(contour)
            region = np.zeros((dy, dx), dtype="uint8")
            cv2.fillPoly(region, [contour], 1, offset=(-x, -y))
            if cv2.mean(prob[y:y+dy, x:x+dx], region)[0] < .6:
                continue
            offset = clip.PyclipperOffset()
            offset.AddPath(cv2.boxPoints(rect).tolist(), clip.JT_ROUND, clip.ET_CLOSEDPOLYGON)
            poly = offset.Execute(.75*w*h/(w+h))
            if not poly:
                continue
            expanded = cv2.minAreaRect(np.float32(poly[0]))
            if max(expanded[1]) < 5:
                continue
            points = np.floor(cv2.boxPoints(expanded) + .5) / scale
            yield np.clip(points, 0, (w0-1, h0-1)).astype(np.int32)

    @staticmethod
    def _crop(img, points):
        import numpy as np
        import cv2
        pts = points[np.argsort(points[:, 0], kind="stable")]
        a, b = sorted(pts[:2], key=lambda v: v[1])
        c, d = sorted(pts[2:], key=lambda v: v[1])
        x, y = points.min(axis=0).tolist()
        x1, y1 = points.max(axis=0).tolist()
        w, h = int(math.hypot(*(c-a))), int(math.hypot(*(b-a)))
        if min(w, h) <= 4 or min(x1-x, y1-y) <= 0:
            return None
        tile = img[y:y1, x:x1]
        if (h, w) != tile.shape[:2]:
            src = np.float32([a, c, d, b]) - np.float32([x, y])
            dst = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
            tile = cv2.warpPerspective(tile, cv2.getPerspectiveTransform(src, dst), (w, h))
        if h >= w * 1.5:
            tile = cv2.rotate(tile, cv2.ROTATE_90_COUNTERCLOCKWISE)
        return (x, y, x1-x, y1-y), tile

    def _short_line(self, tile, max_chars, confidence):
        """A complete, short CTC sequence. Never return a substring."""
        import numpy as np
        import cv2
        if tile.ndim != 3 or tile.shape[2] != 3 or tile.dtype != np.uint8:
            return None
        h, w = tile.shape[:2]
        if min(h, w) < 8 or h > 160 or w > 256 or 48*w > 320*h or np.ptp(tile) < 16:
            return None
        if self.digit_recognizer is None:
            self._load_shape("digits")
        dx = math.ceil(48*w/h)
        data = np.full((1, 3, 48, 320), 127, dtype=np.uint8)
        data[0, :, :, :dx] = cv2.resize(tile, (dx, 48)).transpose(2, 0, 1)
        idx, score = self.digit_recognizer(_normalized(data))
        if (idx.shape != (1, 40, 1) or idx.shape != score.shape or not np.isfinite(score).all()
                or idx.min() < 0 or idx.max() >= len(self.keys)):
            raise ValueError("invalid UI digit recognizer output")
        keep = idx != 0
        keep[:, 1:] &= idx[:, 1:] != idx[:, :-1]
        ids = idx[keep]
        if not 1 <= len(ids) <= max_chars or score[keep].min() < confidence:
            return None
        value = "".join(self.keys[i] for i in ids)
        return value if len(value) == len(ids) else None

    def digits(self, tile):
        """High-confidence UI counters only. No rotation or fitting a long line."""
        value = self._short_line(tile, 3, .98)
        return value if value and value.isascii() and value.isdigit() else None

    def fraction(self, tile):
        """Only for independently checked crops of the HP fraction in the top bar."""
        value = self._short_line(tile, 5, .98)
        if not value or not value.isascii():
            return None
        hp, _, cap = value.partition("/")
        if (hp.isdigit() and cap.isdigit() and len(hp) <= 2 and len(cap) <= 2
                and not hp.startswith("0") and not cap.startswith("0") and int(hp) <= int(cap)):
            return value
        return None

    def label_hint(self, tile, expected):
        """Only an exact positive hint for a read-only transition probe."""
        if not expected or any(not s or len(s) > 8 for s in expected):
            return None
        text = self._short_line(tile, max(map(len, expected)), .98)
        return text if text in expected else None

    def _decode(self, samples, width):
        import numpy as np
        import cv2
        if width not in self.recognizers:
            self._load_shape(width)
        for start in range(0, len(samples), BATCH):
            chunk = samples[start:start+BATCH]
            batch = np.full((BATCH, 3, 48, width), 127, dtype=np.uint8)
            for j, (_, tile, dx) in enumerate(chunk):
                batch[j, :, :, :dx] = cv2.resize(tile, (dx, 48)).transpose(2, 0, 1)
            idx, score = self.recognizers[width](_normalized(batch))
            if (idx.shape != score.shape or idx.shape[0] != BATCH or idx.shape[2] != 1
                    or not np.isfinite(score).all() or idx.min() < 0 or idx.max() >= len(self.keys)):
                raise ValueError("invalid text recognizer output")
            keep = idx != 0
            keep[:, 1:] &= idx[:, 1:] != idx[:, :-1]
            for n, (key, _, _) in enumerate(chunk):
                ids = idx[n][keep[n]]
                txt = "".join(self.keys[i] for i in ids).strip()
                confidence = float(score[n][keep[n]].sum()/(len(ids) + 1.e-6))
                yield key, (txt, confidence)

    def read(self, img):
        """A changed pixel or a different effective recognition width invalidates reuse."""
        import numpy as np
        if img.shape not in ((720, 1280, 3), (480, 470, 3)) or img.dtype.name != "uint8":
            return None
        crops = [r for p in self._boxes(img) if (r := self._crop(img, p)) is not None]
        crops.sort(key=lambda r: r[1].shape[1] / r[1].shape[0])
        pending, keys, found = {}, [], {}
        for start in range(0, len(crops), BATCH):
            chunk = crops[start:start+BATCH]
            last = chunk[-1][1]
            limit = max(320, int(48 * last.shape[1] / last.shape[0]))
            width = next((w for w in WIDTHS if w >= limit), None)
            if width is None:  # do not truncate an unusually long line
                return None
            for box, tile in chunk:
                dx = min(limit, math.ceil(48 * tile.shape[1] / tile.shape[0]))
                # A slice of the BGR frame is usually strided. Let NumPy
                # copy rows in bulk instead of walking individual bytes.
                key = (box, width, dx, tile.shape, np.ascontiguousarray(tile).tobytes())
                keys.append((box, key))
                if key in self.cache:
                    found[key] = self.cache[key]
                else:
                    pending.setdefault(width, []).append((key, tile, dx))
        for width, batch in pending.items():
            found.update(self._decode(batch, width))
        # At most one frame of crops. Never retain a partial or failed result.
        self.cache = found if len(found) <= 160 else {}
        return [(box, *found[key]) for box, key in keys]
