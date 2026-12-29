"""Project touch positions onto the normal or deployment camera of a recorded stage."""
import importlib.util
import math
from functools import lru_cache
from pathlib import Path

@lru_cache(maxsize=1)
def _geometry():
    path = Path(__file__).resolve().parents[2] / "recognition/scripts/arkbattle.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("recorded_tile_geometry", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@lru_cache(maxsize=48)
def tile_centers(stage_name, side=False):
    """Map each (row from bottom, column) to its center during selection or regular play."""
    if not stage_name:
        return {}
    try:
        geometry = _geometry()
        stage = geometry.find_stage(stage_name) if geometry else None
        if stage:
            return {(r, c): geometry.tile_xy(stage, r, c, side=side)
                    for r in range(stage["h"]) for c in range(stage["w"])}
    except (ImportError, OSError, KeyError, TypeError, ValueError):
        pass
    return {}


def nearest_tile(x, y, centers):
    # Reject near boundaries and taps too far from a deployable cell. Compare to ALL map cells, including empty ones.
    nearest = sorted((math.hypot(x - cx, y - cy), tile) for tile, (cx, cy) in centers.items())
    if not nearest or nearest[0][0] > 32 or (len(nearest) > 1 and nearest[1][0] - nearest[0][0] < 12):
        return None
    return nearest[0][1]
