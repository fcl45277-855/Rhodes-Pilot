"""Offline acceptance tests. No MuMu, model, network or account required."""
from pathlib import Path
import os
import subprocess
import sys

root = Path(__file__).resolve().parent
env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
env.pop("PYTHONPATH", None)

def run(*args):
    subprocess.run([sys.executable, "-B", "-X", "utf8", *args], cwd=root, env=env, check=True)

if __name__ == "__main__":
    run("rhodes.py", "verify")
    run("-m", "unittest", "discover", "-s", "tests")
    env["PYTHONPATH"] = os.pathsep.join(str(root / "blackflow/pilot_live" / n) for n in (".","tests"))
    run("-m", "unittest", "discover", "-s", "blackflow/pilot_live/tests")
    if "--ui" in sys.argv:
        run("blackflow/desktop_app/app.py", "--selftest")
