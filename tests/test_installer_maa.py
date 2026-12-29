"""Offline tests for first-use setup. Never invokes a real device, MAA or network."""
import hashlib
import io
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from installer import maa_bundle as bundle


class Response(io.BytesIO):
    def __init__(self, data, status=200, content_range=None):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Range": content_range}


class MaaInstall(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "测试安装"
        self.root.mkdir()
        self.data = b"content"
        self.pkg = bundle.Package("test", "https://example.invalid/test.zip",
                                  len(self.data), hashlib.sha256(self.data).hexdigest())
        self.cache = self.root / (self.pkg.sha256 + ".part")
        self.messages = []

    def test_resume_with_content_range_and_hash(self):
        self.cache.write_bytes(b"con")
        with patch.object(bundle.urllib.request, "urlopen",
                          return_value=Response(b"tent", 206, "bytes 3-6/7")) as fetch:
            saved = bundle._download(self.pkg, self.root, self.messages.append)
            self.assertEqual(fetch.call_args.args[0].get_header("Range"), "bytes=3-")
            self.assertEqual(saved.read_bytes(), self.data)
            bundle._download(self.pkg, self.root, self.messages.append)
            self.assertEqual(fetch.call_count, 1)

    def test_range_ignored_replaces_partial_download(self):
        self.cache.write_bytes(b"xyz")
        with patch.object(bundle.urllib.request, "urlopen", return_value=Response(self.data)):
            saved = bundle._download(self.pkg, self.root, self.messages.append)
            self.assertEqual(saved.read_bytes(), self.data)

    def test_partial_file_retained_after_network_failure(self):
        with patch.object(bundle.urllib.request, "urlopen",
                          side_effect=[Response(b"con"), TimeoutError(), TimeoutError()]), \
                patch.object(bundle.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "下载中断"):
                bundle._download(self.pkg, self.root, self.messages.append)
        self.assertEqual(self.cache.read_bytes(), b"con")

    def test_bad_hash_never_accepted(self):
        self.cache.write_bytes(b"invalid")
        with patch.object(bundle.urllib.request, "urlopen") as fetch:
            with self.assertRaisesRegex(RuntimeError, "校验不通过"):
                bundle._download(self.pkg, self.root, self.messages.append)
            fetch.assert_not_called()
        self.assertFalse(self.cache.exists())

    def test_zip_paths_checked(self):
        for bad in ("../out", r"resource\..\out", "resource/C:/out", "/absolute"):
            with self.subTest(bad=bad):
                with ZipFile(self.cache, "w") as archive:
                    archive.writestr(bad, b"data")
                with self.assertRaises(ValueError):
                    bundle._extract(self.cache, self.root / "new", True, self.messages.append)
                self.assertFalse((self.root / "new").exists())

    def test_reuses_existing_install(self):
        env = {"MAA_AGENT_CLI": "existing"}
        with patch.object(bundle, "find_existing", return_value=env), \
                patch.object(bundle, "_download") as download:
            self.assertEqual(bundle.prepare(self.root, self.messages.append), env)
            download.assert_not_called()
        self.assertFalse((self.root / ".runtime").exists())

    def test_installs_cli_resources_and_library_together(self):
        cli, core = self.root / "cli.zip", self.root / "core.zip"
        with ZipFile(cli, "w") as archive:
            archive.writestr("maa.exe", b"command line")
            archive.writestr("licenses.md", b"upstream")
        with ZipFile(core, "w") as archive:
            archive.writestr("MaaCore.dll", b"core")
            archive.writestr("MAA.exe", b"GUI")
            archive.writestr("MAA.dll", b"GUI")
            for path in bundle.RESOURCES:
                archive.writestr("resource/" + path, b"model")
        ok = SimpleNamespace(returncode=0, stdout="maa-cli v0.7.5\nMaaCore v6.22.0\n")
        with patch.object(bundle, "_download", side_effect=[cli, core]) as download, \
                patch.object(bundle.subprocess, "run", return_value=ok) as run, \
                patch.object(bundle.shutil, "which", return_value=None), \
                patch.dict(bundle.os.environ, {"LOCALAPPDATA": str(self.root),
                                              "MAA_AGENT_DATA_DIR": str(self.root / "not-set")}):
            result = bundle.prepare(self.root, self.messages.append)
            self.assertEqual(bundle.find_existing(self.root), result)
            self.assertEqual(download.call_count, 2)
            self.assertTrue(all(c.args[0][1:] == ["version"] for c in run.call_args_list))
        self.assertEqual(result["MAA_AGENT_DATA_DIR"], result["MAA_DATA_DIR"])
        self.assertEqual(Path(result["MAA_AGENT_CLI"]).read_bytes(), b"command line")
        data = Path(result["MAA_DATA_DIR"])
        self.assertEqual((data / "lib/MaaCore.dll").read_bytes(), b"core")
        self.assertTrue((data.parent / "licenses.md").is_file())
        self.assertFalse((data / "lib/MAA.dll").exists())

    def test_missing_resources_or_gui_never_started(self):
        exe = self.root / "maa.exe"
        exe.touch()
        with patch.object(bundle.subprocess, "run") as run:
            self.assertIsNone(bundle._probe(exe, self.root))
            (self.root / "MAA.dll").touch()
            self.assertIsNone(bundle._probe(exe, self.root))
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
