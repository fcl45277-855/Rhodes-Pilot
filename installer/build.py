"""Build a local installer from the public Git index and a clean portable Python."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NAME = "Rhodes-Pilot-Setup-x64.exe"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT).decode("utf-8").strip()


def build(runtime, compiler, out):
    if git("remote", "get-url", "origin").removesuffix(".git") not in (
        "https://github.com/fcl45277-855/Rhodes-Pilot",
        "git@github.com:fcl45277-855/Rhodes-Pilot",
    ):
        raise ValueError("Build only in a separate checkout of the public repository")
    if git("diff", "--name-only"):
        raise ValueError("Unstaged changes in checkout")
    names = git("ls-files", "-z").split("\0")
    for rel in names:
        if (set(Path(rel).parts) & {".runtime", "userdata", ".env", ".venv", "__pycache__",
                                    "recordings", "runtime", "sessions", ".codex"}
                or rel.endswith((".log", ".mjpeg", ".pyc", ".mp4")) or (ROOT / rel).is_symlink()):
            raise ValueError(f"Unexpected file in public tree: {rel}")
    if not (runtime / "pythonw.exe").is_file() or not (runtime / "LICENSE.txt").is_file():
        raise ValueError("Supply an extracted Python standalone distribution")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rp-", dir=out) as tmp:
        stage = Path(tmp)
        app = stage / "app"
        git("checkout-index", "--all", "--prefix=" + app.as_posix() + "/")
        shutil.copytree(runtime, stage / "runtime", ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "*.pyo", "*.pdb", "Scripts", "pip.exe"))
        python = stage / "runtime/python.exe"
        subprocess.run([python, "-I", "-B", "-m", "pip", "check"], check=True)
        subprocess.run([python, "-I", "-B", "-c",
                        "import tkinter, cv2, numpy, PIL, mcp; from maa.controller import AdbController"],
                       check=True)
        subprocess.run([compiler, "/Q", "/O" + str(out), "/DStage=" + str(stage),
                        app / "installer/RhodesPilot.iss"], check=True)
    with (out / NAME).open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    (out / "SHA256SUMS.txt").write_bytes(f"{digest}  {NAME}\n".encode("ascii"))
    print(NAME, (out / NAME).stat().st_size, digest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("runtime", "compiler", "out"):
        parser.add_argument("--" + name, required=True, type=lambda arg: Path(arg).resolve())
    build(**vars(parser.parse_args()))
