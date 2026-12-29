"""Configure a per-user installation. Never start a game task from this module."""
from pathlib import Path
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, ttk

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import rhodes
from installer import maa_bundle
from setup_local import write_mcp_config

PY = rhodes.BUNDLED
PYW = PY.with_name("pythonw.exe")
OPTIONS = ["-E", "-s", "-B", "-X", "utf8"]
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LOCAL = rhodes.LOCAL
CONFIG = LOCAL / "installed.json"


def locate():
    known = rhodes.manager()
    if known or os.name != "nt":
        return known
    import winreg
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for base in (r"SOFTWARE\Microsoft", r"SOFTWARE\WOW6432Node\Microsoft"):
            try:
                with winreg.OpenKey(hive, base + r"\Windows\CurrentVersion\Uninstall") as parent:
                    for i in range(winreg.QueryInfoKey(parent)[0]):
                        try:
                            with winreg.OpenKey(parent, winreg.EnumKey(parent, i)) as key:
                                if "mumu" not in winreg.QueryValueEx(key, "DisplayName")[0].lower():
                                    continue
                                folder = Path(winreg.QueryValueEx(key, "InstallLocation")[0].strip('"'))
                                if folder.is_absolute():
                                    found = rhodes.first_file(*(folder / part / "MuMuManager.exe"
                                                                for part in ("nx_main", "shell", "")))
                                    if found:
                                        return found
                        except (OSError, TypeError, AttributeError):
                            continue
            except OSError:
                continue


def selected_instance(items, saved, manager, repair=False):
    if not items:
        raise ValueError("没有可用的模拟器实例。请在 MuMu 多开器里创建一个实例后重试。")
    if len(items) == 1:
        return str(items[0]["index"])
    if not repair and str(manager) == saved.get("MUMU_MANAGER"):
        return next((str(x["index"]) for x in items if str(x["index"]) == saved.get("index")), None)


def prepare_gpu(env, report, repair=False):
    """Calibrate once per model revision. Optional GPU setup must never block normal OCR."""
    base = LOCAL / "fastocr"
    receipt, marker = base / "automatic.json", base / "enabled.json"
    script = ROOT / "scripts/setup_fast_ocr.py"
    resource = Path(env["MAA_DATA_DIR"]) / "resource"
    if (os.getenv("ARKFAST_FAST_OCR") == "0" or (base / "disabled").exists()):
        return "已关闭显卡加速，使用原生识别。"
    def verified_device():
        try:
            device = rhodes.read(marker).get("device")
            if (type(device) is int and device >= 0 and (base / "top1.onnx").is_file()
                    and (base / "portraits.onnx").is_file()):
                return device
        except (ValueError, OSError, AttributeError):
            pass
        return None

    try:
        files = [resource / "PaddleOCR" / name for name in
                 ("det/inference.onnx", "rec/inference.onnx", "rec/keys.txt")]
        key = [str(resource), sys.implementation.cache_tag]
        for path in [*files, script, script.with_name("portrait_bounds.py"), ROOT / "recognition/scripts/fastocr.py"]:
            stat = path.stat()
            key.extend([stat.st_size, stat.st_mtime_ns])
        try:
            previous = rhodes.read(receipt)
        except (ValueError, OSError):
            previous = {}
        if not repair and isinstance(previous, dict) and previous.get("key") == key:
            if (device := verified_device()) is not None:
                return f"已配置文字与头像加速，显卡 {device}。"
            if previous.get("enabled") is False:
                return "使用原生识别。可从开始菜单「重新配置」重试显卡测试。"
        report("正在离线测试各显卡的文字与头像识别速度，首次配置最多约一分钟…")
        marker.unlink(missing_ok=True)
        device = None
        try:
            subprocess.run([PY, *OPTIONS, script, "--auto", "--resource", resource],
                           cwd=ROOT, creationflags=HIDDEN, timeout=65, capture_output=True,
                           check=True, env={**os.environ, **env})
            device = verified_device()
            if device is None:
                raise ValueError("未生成有效的显卡配置")
            status = f"文字与头像自检通过，已选择显卡 {device}。"
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            marker.unlink(missing_ok=True)
            status = "显卡测试未通过，已使用原生识别。可从开始菜单「重新配置」重试。"
        rhodes.save(receipt, {"key": key, "enabled": device is not None, "status": status})
        return status
    except OSError:
        env["ARKFAST_FAST_OCR"] = "0"
        return "无法配置显卡，本次使用原生识别。"


def configure(manager, index, env, report):
    report("正在连接 MuMu 并检查识别资源，首次启动模拟器可能需要两分钟…")
    cmd = [PY, *OPTIONS, ROOT / "rhodes.py", "setup", "--launch", "--index", index,
           "--resource", Path(env["MAA_DATA_DIR"]) / "resource", "--doctor"]
    adb = manager.with_name("adb.exe")
    if adb.is_file():
        cmd += ["--adb", adb]
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=250, encoding="utf-8",
                            errors="replace", creationflags=HIDDEN, env={**os.environ, **env})
    if result.returncode:
        detail = (result.stderr or result.stdout or "设备自检未通过").strip()
        (LOCAL / "setup-error.log").write_text(detail, encoding="utf-8")
        raise RuntimeError("连接失败。请确认 MuMu 已完成启动、已开启本地 ADB 连接，再点重试。\n"
                           + detail.splitlines()[-1][:120] + "\n详细信息见 .runtime/setup-error.log")
    rhodes.save(CONFIG, {**env, "index": index})


def start_desktop(env):
    subprocess.Popen([PYW, *OPTIONS, ROOT / "blackflow/desktop_app/app.py"],
                     cwd=ROOT, creationflags=HIDDEN, env={**os.environ, **env})


class Launcher:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.manager = None
        self.index = None
        self.repair = "--repair" in sys.argv
        root.title("Rhodes Pilot  ·  黑流树海")
        root.resizable(False, False)
        frame = ttk.Frame(root, padding=26)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Rhodes Pilot", font=("Microsoft YaHei UI", 19, "bold")).pack(anchor="w")
        ttk.Label(frame, text="明日方舟  /  黑流树海自动决策助手",
                  font=("Microsoft YaHei UI", 10)).pack(anchor="w", pady=(0, 20))
        self.text = tk.StringVar(value="正在检查本地环境…")
        ttk.Label(frame, textvariable=self.text, wraplength=460, justify="left",
                  font=("Microsoft YaHei UI", 10)).pack(fill="x", pady=(0, 12))
        self.progress = ttk.Progressbar(frame, length=460, mode="indeterminate")
        self.progress.pack(fill="x")
        self.controls = ttk.Frame(frame)
        self.controls.pack(fill="x", pady=(16, 0))
        self.root.after(60, self.poll)

    def begin(self):
        for button in self.controls.winfo_children():
            button.destroy()
        self.text.set("正在检查本地环境…")
        self.progress.start(12)
        threading.Thread(target=self.worker, daemon=True).start()

    def worker(self):
        try:
            write_mcp_config(PY)
            self.manager = self.manager or locate()
            if not self.manager:
                self.events.put(("error", "请先安装 MuMu 12，打开本地 ADB 并登录明日方舟。"
                                 "已安装时可选择 MuMu 目录中的 MuMuManager.exe。\n"
                                 "也可以先打开攻略库，离线查攻略、试算路线。"))
                return
            try:
                saved = rhodes.read(CONFIG)
            except (ValueError, OSError):
                saved = {}
            if not isinstance(saved, dict):
                saved = {}
            items = rhodes.devices(self.manager)
            index = self.index or selected_instance(items, saved, self.manager, self.repair)
            if index is None:
                self.events.put(("choose", items))
                return
            report = lambda message: self.events.put(("status", message))
            report("正在检查识别组件。首次安装最多需从 GitHub 下载约 300 MB。")
            env = maa_bundle.prepare(ROOT, report)
            env["MUMU_MANAGER"] = str(self.manager)
            gpu = prepare_gpu(env, report, self.repair)
            item = next((x for x in items if str(x["index"]) == index), {})
            address = "127.0.0.1:" + str(item.get("adb_port", ""))
            if (self.repair or not item.get("is_android_started") or saved != {**env, "index": index}
                    or not (LOCAL / "maa/profiles/default.json").is_file()
                    or not self.connected(address, env)):
                configure(self.manager, index, env, lambda message: report(gpu + "\n" + message))
            report(gpu + "\n配置完成，正在打开助手…")
            start_desktop(env)
            self.events.put(("done", None))
        except Exception as error:
            self.events.put(("error", str(error)[:460] or "准备失败，请检查网络和模拟器后重试。"))

    @staticmethod
    def connected(address, env):
        try:
            device = rhodes.read(LOCAL / "device.json")
            config = rhodes.read(rhodes.ARK / "config.json")
            return (device.get("address") == config.get("address") == address
                    and Path(config.get("adb") or "").is_file()
                    and Path(device.get("resource") or "") == Path(env["MAA_DATA_DIR"]) / "resource"
                    and device["resource"] in config.get("maa_resource", []))
        except (OSError, TypeError, AttributeError, ValueError):
            return False

    def browse(self):
        exe = filedialog.askopenfilename(title="选择 MuMuManager.exe", parent=self.root,
                                         filetypes=[("MuMuManager", "MuMuManager.exe")])
        if exe and Path(exe).name.lower() == "mumumanager.exe":
            self.manager, self.index, self.repair = Path(exe), None, True
            self.begin()

    def library(self):
        subprocess.Popen([PY, *OPTIONS, ROOT / "rhodes.py", "library"], cwd=ROOT,
                         creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))

    def poll(self):
        while not self.events.empty():
            kind, data = self.events.get()
            if kind == "done":
                self.root.destroy()
                return
            if kind == "status":
                self.text.set(data)
                continue
            self.progress.stop()
            if kind == "choose":
                self.text.set("检测到多个 MuMu 实例，请选择安装了明日方舟的那一个。")
                values = [f"{x['index']}  ·  {x.get('name') or 'MuMu'}" for x in data]
                choice = ttk.Combobox(self.controls, values=values, state="readonly", width=32)
                choice.current(0)
                choice.pack(side="left")

                def select(items=data):
                    self.index = str(items[choice.current()]["index"])
                    self.begin()

                ttk.Button(self.controls, text="继续", command=select).pack(side="right")
            else:
                self.text.set(data)
                self.index = None
                for label, callback in [("重试", self.begin), ("选择 MuMu", self.browse),
                                        ("打开攻略库", self.library), ("关闭", self.root.destroy)]:
                    ttk.Button(self.controls, text=label, command=callback).pack(side="left", padx=3)
        self.root.after(80, self.poll)


def main():
    os.chdir(ROOT)
    root = tk.Tk()
    if "--self-test" in sys.argv:
        root.withdraw()
        Launcher(root)
        root.update_idletasks()
        root.destroy()
        assert PY.is_file() and PYW.is_file()
        import cv2, numpy, PIL, mcp
        from maa.controller import AdbController
        write_mcp_config(PY)
        assert rhodes.read(LOCAL / "mcp-client.json")["mcpServers"]["rhodes"]["command"] == str(PY)
        return
    Launcher(root).begin()
    root.mainloop()


if __name__ == "__main__":
    main()
