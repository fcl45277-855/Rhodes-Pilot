"""Local, single-job MCP worker. No arbitrary command interpolation."""
import runpy
import sys
import traceback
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
    # The worker already has its own interpreter, cwd and redirected streams.
    # Run the very same CLI entry point here instead of booting another Python.
    before = sys.argv
    sys.argv = [str(ROOT / "rhodes.py"), *args]
    try:
        runpy.run_path(sys.argv[0], run_name="__main__")
        rc = 0
    except SystemExit as exc:
        if exc.code is None or isinstance(exc.code, int):
            rc = int(exc.code or 0)
        else:
            print(exc.code, file=sys.stderr)
            rc = 1
    except Exception:
        traceback.print_exc()
        rc = 1
    finally:
        sys.argv = before
    save(folder / "result.json", {"exit_code": rc, "executor": "exited" if rc == 0 else "inspect"})
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
