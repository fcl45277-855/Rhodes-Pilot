"""Wait for atomic file publication. A wake-up never authorizes a reply."""
from contextlib import contextmanager
from functools import lru_cache
import math
import os
import time


@lru_cache(maxsize=1)
def _windows():
    import ctypes as c
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR
    kernel = c.WinDLL("kernel32")
    first = kernel.FindFirstChangeNotificationW
    first.argtypes = [LPCWSTR, BOOL, DWORD]
    first.restype = HANDLE
    wait = kernel.WaitForSingleObject
    wait.argtypes = [HANDLE, DWORD]
    wait.restype = DWORD
    rearm = kernel.FindNextChangeNotification
    close = kernel.FindCloseChangeNotification
    for fn in (rearm, close):
        fn.argtypes = [HANDLE]
        fn.restype = BOOL
    return first, wait, rearm, close, HANDLE(-1).value


class SourceWatch:
    """One-shot change detectors. A failure always forces a full metadata scan."""

    def __init__(self, directories):
        self.handles = []
        if os.name != "nt":
            return
        try:
            first, self.wait, _, self.close_handle, invalid = _windows()
            for directory, subtree in directories:
                # Filename, directory name, attributes, size, write, creation.
                handle = first(os.fspath(directory), subtree, 1 | 2 | 4 | 8 | 16 | 64)
                if not handle or handle == invalid:
                    self.close()
                    return
                self.handles.append(handle)
        except (ImportError, AttributeError, OSError):
            self.close()

    def unchanged(self):
        try:
            return bool(self.handles) and all(self.wait(h, 0) == 258 for h in self.handles)
        except OSError:
            return False

    def close(self):
        while self.handles:
            self.close_handle(self.handles.pop())


@contextmanager
def publication_wait(directory):
    """Arm before inspecting the file so even a reply during the check wakes us.

    One independent, non-recursive watcher per waiter. Polling remains available
    on other platforms, unavailable directories and unsupported filesystems.
    """
    handle = None
    if directory is not None and os.name == "nt":
        try:
            first, wait, rearm, close, invalid = _windows()
            handle = first(os.fspath(directory), False, 1)  # FILE_NOTIFY_CHANGE_FILE_NAME
            if handle == invalid:
                handle = None
        except (ImportError, AttributeError, OSError):
            pass
    if not handle:
        yield lambda timeout, poll: time.sleep(min(timeout, poll))
        return

    def pause(timeout, poll):
        nonlocal active
        if active:
            result = wait(handle, math.ceil(timeout * 1000))
            if result == 258:  # WAIT_TIMEOUT
                return
            # Rearm *before* re-reading the pointer. A temporary file can
            # signal this handle just before the real rename.
            active = result == 0 and bool(rearm(handle))
            if result == 0:
                return
        time.sleep(min(timeout, poll))

    active = True
    try:
        yield pause
    finally:
        close(handle)
