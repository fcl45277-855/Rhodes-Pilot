"""Pre-battle skill check on the 肉鸽编队 page (user 2026-11-12) — thin CLI over bfpilot.skillset.

    python -I -X utf8 tools/skillcheck.py [--ending II] [--stage 急不可耐]
"""
from __future__ import annotations

import argparse
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from bfpilot.skillset import members, read_skills, skill_names, check_formation   # noqa: E402,F401
from bfpilot import skillset as _S                                              # noqa: E402

ARKD = "http://127.0.0.1:17317/run"
_op = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ark(script: str, timeout: float = 60) -> str:
    r = urllib.request.Request(ARKD, data=script.encode("utf-8"), method="POST")
    with _op.open(r, timeout=timeout) as x:
        return x.read().decode("utf-8", "replace")


def wanted(op, level, ending, stage):
    return _S.wanted(op, level, ending, stage)


def main(argv: list) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ending", default=None)
    ap.add_argument("--stage", default=None)
    a = ap.parse_args(argv)
    lines, bad = check_formation(ark, a.ending, a.stage)
    print(chr(10).join(lines))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
