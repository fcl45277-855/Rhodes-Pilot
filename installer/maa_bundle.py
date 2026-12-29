"""Acquire the official Windows CLI and MaaCore only on first use.

All writes stay under the installation's .runtime directory.  Never invoke the
GUI installer, change system PATH, or replace a user's existing MAA setup.
"""
from __future__ import annotations

import hashlib
import http.client
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import time
from typing import Callable, NamedTuple
import urllib.request
from zipfile import ZipFile

Report = Callable[[str], None]


class Package(NamedTuple):
    name: str
    url: str
    size: int
    sha256: str


# GitHub release asset digests. Check both tags, archives and DLL layout on upgrades.
CLI = Package(
    "maa-cli 0.7.5",
    "https://github.com/MaaAssistantArknights/maa-cli/releases/download/v0.7.5/"
    "maa_cli-v0.7.5-x86_64-pc-windows-msvc.zip",
    3464247,
    "b60fa538d13552ff9d344ef36384253a5a3daf717ee878fb8ff22539854aa62d",
)
CORE = Package(
    "MaaCore 6.22.0",
    "https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases/download/"
    "v6.22.0/MAA-v6.22.0-win-x64.zip",
    294969951,
    "197e3b4c35f56ca75e3fc7cf0a6dfd5467f8aace613bd44626448cf6f8b4756c",
)
VERSION = "cli-0.7.5-core-6.22.0"
RESOURCES = (
    "PaddleOCR/rec/keys.txt", "PaddleOCR/rec/inference.onnx", "PaddleOCR/det/inference.onnx",
    "template/QuickSwitch/Menu.png", "template/QuickSwitch/Home.png",
    "template/Battle/BattleFlag/BattleOfficiallyBegin.png",
    "template/Battle/StageDrops/StageDrops-Stars-2.png",
    "template/Battle/StageDrops/StageDrops-Stars-3.png",
)


def _probe(cli: Path, data: Path) -> dict[str, str] | None:
    # The unrelated MAA.exe GUI has the same filename on Windows.
    if not cli.is_file() or (cli.parent / "MAA.dll").is_file():
        return None
    if not (data / "lib/MaaCore.dll").is_file() or not all(
            (data / "resource" / name).is_file() for name in RESOURCES):
        return None
    env = {"MAA_AGENT_CLI": str(cli.resolve()), "MAA_AGENT_DATA_DIR": str(data.resolve()),
           "MAA_DATA_DIR": str(data.resolve())}
    try:
        status = subprocess.run([env["MAA_AGENT_CLI"], "version"], env={**os.environ, **env},
                                capture_output=True, encoding="utf-8", errors="replace",
                                timeout=12, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    if (status.returncode == 0 and re.search(r"maa-cli v?0\.7\.\d+", status.stdout)
            and re.search(r"MaaCore v?6\.\d+\.\d+", status.stdout)):
        return env
    return None


def find_existing(root: Path) -> dict[str, str] | None:
    """Read-only discovery. No downloads, MAA task execution or device interaction."""
    local = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData/Local")
    user_data = Path(os.getenv("MAA_AGENT_DATA_DIR") or os.getenv("MAA_DATA_DIR")
                     or Path.home() / "maa-cli/data")
    for exe in dict.fromkeys((os.getenv("MAA_AGENT_CLI"), shutil.which("maa"),
                             str(local / "Programs/maa-cli/maa.exe"))):
        if exe and (valid := _probe(Path(exe), user_data)):
            return valid
    bundle = root / ".runtime/maa-bundle" / VERSION
    return _probe(bundle / "maa.exe", bundle / "data")


def _download(package: Package, folder: Path, report: Report) -> Path:
    """Use the system proxy and TLS trust. Partial files survive interrupted launches."""
    path = folder / (package.sha256 + ".part")
    for attempt in range(3):
        try:
            offset = path.stat().st_size if path.exists() else 0
            if offset > package.size:
                path.unlink()
                offset = 0
            if offset != package.size:
                headers = {"User-Agent": "Rhodes-Pilot-Windows", "Accept-Encoding": "identity"}
                if offset:
                    headers["Range"] = f"bytes={offset}-"
                report(f"正在下载 {package.name}，共 {package.size / 1e6:.1f} MB")
                request = urllib.request.Request(package.url, headers=headers)
                with urllib.request.urlopen(request, timeout=45) as resp:
                    if resp.status == 200:
                        offset = 0  # The server ignored Range. Do not append to an incomplete file.
                    elif resp.status != 206 or resp.headers.get("Content-Range") != (
                            f"bytes {offset}-{package.size - 1}/{package.size}"):
                        raise OSError("服务器返回的文件范围不符")
                    last = -1
                    with path.open("ab" if offset else "wb") as output:
                        while chunk := resp.read(512 * 1024):
                            offset += len(chunk)
                            if offset > package.size:
                                raise OSError("下载大小不符")
                            output.write(chunk)
                            percent = 100 * offset // package.size
                            if percent > last:
                                report(f"下载 {package.name}  {percent}%")
                                last = percent
                if offset != package.size:
                    raise OSError("下载未完成")
            report(f"正在核对 {package.name} 完整性")
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == package.sha256:
                    return path
            path.unlink()
            raise RuntimeError(f"{package.name} 校验不通过，已拒绝安装。请检查网络后重试。")
        except (OSError, http.client.HTTPException) as error:
            if attempt == 2:
                raise RuntimeError(f"{package.name} 下载中断，请检查网络、代理和磁盘空间后重试。"
                                   "已下载的部分会保留。") from error
            report(f"连接中断，正在重试 {package.name}（{attempt+1}/2）")
            time.sleep(attempt+1)
    raise AssertionError("unexpected retry state")


def _extract(archive: Path, target: Path, core: bool, report: Report) -> None:
    with ZipFile(archive) as source:
        last = -1
        for i, item in enumerate(source.infolist()):
            if item.is_dir():
                continue
            name = item.filename.replace("\\", "/")
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or ":" in name:
                raise ValueError("MAA 压缩包中有无效路径")
            if core and name.startswith("resource/"):
                out = target / "data" / path
            elif core and "/" not in name and name.lower().endswith(".dll") and name != "MAA.dll":
                out = target / "data/lib" / name
            elif not core and name in ("maa.exe", "licenses.md"):
                out = target / name
            else:
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            with source.open(item) as src, out.open("wb") as dst:
                shutil.copyfileobj(src, dst, 512 * 1024)
            if core and (percent := 100 * (i + 1) // len(source.filelist)) > last:
                report(f"解压识别资源  {percent}%")
                last = percent


def prepare(root: Path, report: Report) -> dict[str, str]:
    """Return environment overrides for the application and all subprocesses."""
    if valid := find_existing(root):
        report("已找到可用的 maa-cli、MaaCore 和识别资源")
        return valid
    base = root.resolve() / ".runtime/maa-bundle"
    base.mkdir(parents=True, exist_ok=True)
    target = base / VERSION
    if target.exists():
        raise RuntimeError("已安装的识别资源未通过检查。请检查 VC++ x64 运行库，或将 "
                           f"{target} 移出后重试。")
    archives = [_download(pkg, base, report) for pkg in (CLI, CORE)]
    report("正在安装识别资源")
    with tempfile.TemporaryDirectory(dir=base) as stage:
        temp = Path(stage) / "bundle"
        _extract(archives[0], temp, False, report)
        _extract(archives[1], temp, True, report)
        if not _probe(temp / "maa.exe", temp / "data"):
            raise RuntimeError("无法加载识别组件，请检查 Microsoft Visual C++ x64 运行库后重试。")
        temp.rename(target)
    valid = _probe(target / "maa.exe", target / "data")
    if not valid:
        raise RuntimeError("识别组件安装后自检失败")
    for archive in archives:
        archive.unlink(missing_ok=True)
    report("识别资源安装完成")
    return valid
