"""The private pilot cache must be optional and follow source edits."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch

from blackflow.desktop_app import pilot_cache


@skipUnless(sys.implementation.name == "cpython", "CPython bytecode")
class SessionStartup(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.src = self.root / "bfpilot" / "sample.py"
        self.src.parent.mkdir()
        self.src.write_text("VALUE = 1\n#" + "a"*40000, encoding="utf8")
        (self.root / "pilot.py").write_text("pass\n", encoding="utf8")
        self.cache = self.root / ".runtime" / "cache"
        self.enterContext(patch.multiple(sys, pycache_prefix=None, dont_write_bytecode=True))

    def launch(self):
        sys.pycache_prefix = None
        return pilot_cache.prepare(self.root, self.cache)

    def test_warm_resume_and_equal_size_edit(self):
        self.assertEqual(self.launch(), 1)
        target = Path(importlib.util.cache_from_source(str(self.src)))
        self.assertTrue(target.is_relative_to(self.cache))
        self.assertEqual(self.launch(), 0)
        stat = self.src.stat()
        self.src.write_text(self.src.read_text("utf8").replace("= 1", "= 2"), encoding="utf8")
        os.utime(self.src, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(self.src.stat().st_size, stat.st_size)
        self.assertEqual(self.launch(), 1)
        spec = importlib.util.spec_from_file_location("sample", self.src)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.VALUE, 2)
        self.assertFalse((self.src.parent / "__pycache__").exists())

    def test_cache_unavailable_or_custom_prefix(self):
        with patch.object(pilot_cache.py_compile, "compile", side_effect=PermissionError):
            self.assertEqual(self.launch(), 0)
        self.assertIsNone(sys.pycache_prefix)
        sys.pycache_prefix = str(self.root / "custom")
        self.assertEqual(pilot_cache.prepare(self.root, self.cache), 0)
        self.assertEqual(sys.pycache_prefix, str(self.root / "custom"))
