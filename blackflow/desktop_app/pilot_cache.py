"""Prepare CPython's checked-hash cache for repeated pilot launches."""
import importlib.util
from pathlib import Path
import py_compile
import sys


def prepare(pilot: Path, cache: Path) -> int:
    """Only the standalone session process opts in. Leave -B in force elsewhere."""
    if (sys.implementation.name != "cpython" or sys.pycache_prefix is not None
            or not sys.dont_write_bytecode):
        return 0
    try:
        cache.mkdir(parents=True, exist_ok=True)
        modules = [pilot / "pilot.py", *(pilot / "bfpilot").glob("*.py")]
    except OSError:
        return 0
    # Keep generated files private and away from the source tree. Do not
    # change the environment inherited by recording or battle processes.
    sys.pycache_prefix = str(cache.resolve())
    built = 0
    for src in modules:
        try:
            if src.stat().st_size < 32_768:
                continue
            dest = Path(importlib.util.cache_from_source(str(src)))
            try:
                with dest.open("rb") as stream:
                    header = stream.read(16)
            except FileNotFoundError:
                header = b""
            # PEP 552: hash-based + checked. Equal size and timestamps
            # alone do not identify a build after a quick policy edit.
            if (header[:8] == importlib.util.MAGIC_NUMBER + (3).to_bytes(4, "little")
                    and header[8:] == importlib.util.source_hash(src.read_bytes())):
                continue
            py_compile.compile(str(src), doraise=True,
                               invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
            built += 1
        except (OSError, py_compile.PyCompileError):
            # A locked/read-only cache must not prevent resuming the run.
            sys.pycache_prefix = None
            break
    return built
