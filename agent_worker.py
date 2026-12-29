"""Local, single-job MCP worker. No arbitrary command interpolation."""
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID
from rhodes import ROOT, LOCAL, read, save


def main(key):
    folder = LOCAL / "mcp" / UUID(key).hex
    args = read(folder / "request.json")
    if not isinstance(args, list) or not args or args[0] not in {
            "see","ui","doctor","verify","session","launch","setup","consult","plan","context","start",
            "resume","navigate","pause","run","daily","farm","maa"}:
        raise ValueError("Invalid request")
    if args[0]=="maa" and (len(args)<2 or args[1] not in {
            "observe","home","stage","annihilation","run-copilot","poll","verify","cancel","resume","queue","exit-battle"}):
        raise ValueError("Invalid MAA operation")
    rc = subprocess.call([sys.executable, "-u", "-B", "-X", "utf8", ROOT / "rhodes.py", *args],
                         cwd=ROOT, stdin=subprocess.DEVNULL)
    save(folder / "result.json", {"exit_code": rc, "executor": "exited" if rc == 0 else "inspect"})
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
