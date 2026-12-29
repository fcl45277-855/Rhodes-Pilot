"""Temporary MuMu-only Motion JPEG capture for a manual battle.

Reuse the exact frames seen by the tracker. Sampling between polls never
replaces a scheduled OCR read. No audio, host display or secondary controller.
"""
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time


class BattleVideo:
    def __init__(self, folder, *, gap=.20, limit=384 << 20, release_copies=False, still_interval=0):
        self.folder = Path(folder)
        self.gap, self.limit = gap, limit
        self.due = self.count = self.size = 0
        self.stream = self.index = None
        self.error = ""
        self.shots = (Path(os.environ.get("ARKFAST_HOME", Path.home()/".arkfast"))/"shots").resolve()
        # ark keeps about 40 recent shots. These refer only to frames that
        # this recorder requested and successfully copied into the movie.
        self.copies = deque(maxlen=48) if release_copies else None
        self.still_interval = still_interval
        self.last_image, self.last_stamp = None, 0
        self.formation = None

    def remember_formation(self, source, stamp):
        """Keep only the last squad screen. Never insert it in the battle timeline."""
        if self.count:
            return
        self.formation = None
        if not source:
            return
        try:
            path = Path(source)
            if (path.parent.resolve() != self.shots or path.is_symlink()
                    or path.suffix.lower() != ".jpg" or path.stat().st_size > 4 << 20):
                return
            data = path.read_bytes()
            if data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
                self.formation = stamp, data
        except OSError:
            return

    def add(self, source, stamp):
        if self.error or not source:
            return
        try:
            path = Path(source)
            if path.parent.resolve() != self.shots or path.is_symlink() or path.suffix.lower() != ".jpg":
                return
            data = path.read_bytes()
            if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
                return
            # A paused handover can last minutes. Keep the timestamps of
            # every changed frame, plus periodic samples of identical bytes.
            repeated = (self.still_interval > 0 and 0 <= stamp - self.last_stamp < self.still_interval
                        and data == self.last_image)
            if not repeated and (self.size + len(data) > self.limit or (
                    self.count % 48 == 0 and shutil.disk_usage(self.folder).free < 512 << 20)):
                self.error = "达到录像空间限制，继续记录操作"
                return
            if not self.stream:
                self.stream = (self.folder/"battle.mjpeg").open("xb")
                self.index = (self.folder/"battle.index.jsonl").open("x", encoding="utf-8")
            if not repeated:
                self.stream.write(data)
                self.index.write(json.dumps([stamp, self.size, len(data)])+"\n")
                if self.still_interval > 0:
                    self.last_image, self.last_stamp = data, stamp
            if self.copies is not None and re.fullmatch(r"[0-9]{6}_[0-9]{3}\.jpg", path.name):
                try:
                    current = path.stat()
                    if current.st_size == len(data) and abs(current.st_mtime - stamp) <= 3:
                        offset = self.size - len(data) if repeated else self.size
                        self.copies.append((path.absolute(), current.st_mtime_ns, offset, len(data)))
                except OSError:
                    pass  # The capture service can retire an old frame at any time.
            if repeated:
                return
            self.size += len(data)
            self.count += 1
            if self.count % 10 == 1:
                self.stream.flush()
                self.index.flush()
        except OSError as exc:
            self.error = str(exc)
        finally:
            self.due = time.time() + self.gap

    def idle(self, ark, deadline):
        now = time.time()
        if self.error or now < self.due or deadline - now < .10:
            return
        try:
            self.add(ark.shot(), time.time())
        except (ConnectionError, OSError):
            self.due = time.time() + self.gap

    def _release_copies(self):
        # Recheck the exact contents after closing the recording. Never scan
        # or bulk-clear a cache shared with a player's own screenshots.
        if not self.copies or self.error:
            return
        try:
            with (self.folder / "battle.mjpeg").open("rb") as movie:
                for path, mtime, offset, length in self.copies:
                    try:
                        if path.parent != self.shots or path.resolve() != path or path.is_symlink():
                            continue
                        stat = path.stat()
                        if stat.st_mtime_ns != mtime or stat.st_size != length:
                            continue
                        movie.seek(offset)
                        if movie.read(length) == path.read_bytes() and path.stat().st_mtime_ns == mtime:
                            path.unlink()
                    except OSError:
                        continue
        except OSError:
            return
        self.copies.clear()

    def close(self):
        for handle in (self.stream, self.index):
            if handle:
                try:
                    handle.close()
                except OSError as exc:
                    self.error = str(exc)
        self._release_copies()
        info = {"format": "mjpeg", "frames": self.count, "bytes": self.size,
                "error": self.error, "source": "MuMu", "manual": True}
        if self.count and self.formation:
            stamp, data = self.formation
            try:
                with (self.folder / "opening-formation.jpg").open("xb") as out:
                    out.write(data)
                info["formation"] = {"t": stamp, "sha256": hashlib.sha256(data).hexdigest()}
            except OSError as exc:
                info["formation_error"] = str(exc)
        self.formation = None
        return info
