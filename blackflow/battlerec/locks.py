"""Inter-process locks (stdlib).  The OS drops the lock when the process dies, so a crash never leaves a stale
lock behind.  Windows: msvcrt.locking on byte 0; elsewhere fcntl.flock.

    with FileLock(path, wait=0):     # raises LockBusy when another process holds it
        ...
"""
import os
import time

try:
    import msvcrt
except ImportError:                    # pragma: no cover - non-Windows
    msvcrt = None
    import fcntl


class LockBusy(RuntimeError):
    pass


class FileLock:
    def __init__(self, path, wait=0.0):
        self.path, self.wait, self.f = path, wait, None

    def acquire(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        f = open(self.path, "a+b")
        end = time.time() + self.wait
        while True:
            try:
                f.seek(0)
                if msvcrt:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() >= end:
                    f.close()
                    raise LockBusy("%s is held by another process" % self.path)
                time.sleep(0.2)
        self.f = f
        return self

    def release(self):
        if not self.f:
            return
        try:
            self.f.seek(0)
            if msvcrt:
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(self.f.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self.f.close()
        self.f = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False
