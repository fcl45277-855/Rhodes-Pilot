"""Client for the vision worker (stdlib).  The ONLY process the recorder starts: the ark venv python running this
folder's vision_worker.py (it reads image files; it has no network code and sends no input).  Low priority,
no console window; it exits by itself when our stdin pipe closes (the recorder ended or was terminated).

    vw = VisionLink.start()              # None when the venv python is missing
    vw.submit(job_id, frame_path, stage, tiles, bg)
    vw.wait_idle(30)                     # finalize: wait for the backlog (bounded)
    vw.results                           # {job_id: result dict}
    vw.close()
"""
import json
import os
import queue
import subprocess
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
VENV_PY = os.path.join(os.path.dirname(os.path.dirname(HERE)), "runtime", "python.exe")
if not os.path.isfile(VENV_PY):
    VENV_PY = os.path.join(os.path.expanduser("~"), ".arkfast", "venv", "Scripts", "python.exe")
WORKER = os.path.join(HERE, "vision_worker.py")
REVIEW = os.path.join(HERE, "review.py")
BELOW_NORMAL, NO_WINDOW = 0x4000, 0x08000000


def worker_argv(*extra):
    """the exact command lines the recorder may run (tests/test_safety.py checks every subprocess use)"""
    return [VENV_PY, "-I", "-B", WORKER] + [str(x) for x in extra]


def review_argv(*extra):
    return [VENV_PY, "-I", "-B", REVIEW] + [str(x) for x in extra]


def available():
    return os.path.exists(VENV_PY) and os.path.exists(WORKER)


class VisionLink:
    """Pipes: jobs go to the worker's stdin from a writer thread (submit() only queues them and never blocks), results
    come back on a reader thread.  The lock guards the counters/results only and is never held across pipe I/O.
    (v2.0 wrote stdin under the same lock the reader needed to store a result: with ~10+ jobs queued the stdin pipe
    filled, the reader blocked on the lock, the worker blocked on its full stdout -> deadlock; the eval froze on 61
    frames, and a live burst of frames could have frozen the record loop.)"""

    def __init__(self, proc, on_result=None):
        self.proc = proc
        self.results = {}
        self.sent = 0
        self.lost = 0                          # jobs whose line could not be written (worker gone)
        self.errors = []
        self.on_result = on_result
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._closing = False
        self.ready_info = None
        self._q = queue.Queue()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        self._writer = threading.Thread(target=self._write, daemon=True)
        self._writer.start()

    @classmethod
    def start(cls, on_result=None, wait_ready=20.0):
        if not available():
            return None
        flags = (BELOW_NORMAL | NO_WINDOW) if os.name == "nt" else 0
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        try:
            proc = subprocess.Popen(worker_argv(), cwd=HERE, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, env=env, creationflags=flags, bufsize=1,
                                    text=True, encoding="utf-8", errors="replace")
        except OSError:
            return None
        vw = cls(proc, on_result)
        if not vw._ready.wait(wait_ready) or not (vw.ready_info or {}).get("ready"):
            vw.close()
            return None
        return vw

    def _read(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "ready" in msg:
                self.ready_info = msg
                self._ready.set()
                continue
            if "id" in msg:
                with self._lock:
                    self.results[msg["id"]] = msg
                if self.on_result:
                    try:
                        self.on_result(msg)
                    except Exception as ex:  # noqa: BLE001 - a writer bug must not kill the reader
                        self.errors.append(str(ex)[:200])
        self._ready.set()

    def _write(self):
        while True:
            item = self._q.get()
            if item is None:
                return
            line, is_job = item
            if is_job and self._closing:
                with self._lock:
                    self.lost += 1
                continue
            try:
                self.proc.stdin.write(line)
                self.proc.stdin.flush()
            except (OSError, ValueError):
                if is_job:
                    with self._lock:
                        self.lost += 1

    def alive(self):
        return self.proc.poll() is None

    def submit(self, job_id, frame, stage, tiles=(), bg=None):
        """queue one frame; never blocks (the writer thread feeds the worker)"""
        if not self.alive() or self._closing:
            return False
        job = {"id": job_id, "frame": frame, "stage": stage, "tiles": [list(t) for t in tiles], "bg": bg}
        with self._lock:
            self.sent += 1
        self._q.put((json.dumps(job) + "\n", True))                     # ASCII-only (escaped) JSON line
        return True

    def backlog(self):
        with self._lock:
            return self.sent - len(self.results) - self.lost

    def wait_idle(self, timeout):
        end = time.time() + timeout
        while self.backlog() > 0 and self.alive() and time.time() < end:
            time.sleep(0.1)
        return self.backlog()

    def close(self):
        self._closing = True                  # queued jobs are dropped, then quit
        self._q.put(('{"cmd": "quit"}\n', False))
        self._q.put(None)
        self._writer.join(timeout=3)
        if self._writer.is_alive():
            # the writer is stuck in a stdin write (a worker that stopped reading); it holds the pipe's buffer lock,
            # so stdin.close() below would block forever: end the worker first, which fails that write
            try:
                self.proc.kill()
            except OSError:
                pass
            self._writer.join(timeout=3)
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self._reader.join(timeout=2)
        try:
            self.proc.stdout.close()
        except (OSError, ValueError):
            pass


def run_batch(rec, stage=None, timeout=600):
    """offline `summarize --vision`: analyse the recording's frames with the worker's batch mode."""
    if not available():
        return "no ark venv python (%s): vision skipped" % VENV_PY
    argv = worker_argv("--batch", rec) + (["--stage", stage] if stage else [])
    p = subprocess.run(argv, cwd=HERE, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, stdin=subprocess.DEVNULL)
    return (p.stdout or "") + (p.stderr or "")[-500:]


def run_review(rec, timeout=600):
    if not available():
        return "no ark venv python (%s): review skipped" % VENV_PY
    p = subprocess.run(review_argv(rec), cwd=HERE, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    return (p.stdout or "") + (p.stderr or "")[-500:]
