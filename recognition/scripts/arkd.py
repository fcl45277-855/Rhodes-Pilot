#!/usr/bin/env python
"""arkd - fast local eyes and hands for Arknights.

A long-lived daemon that keeps MaaFramework connected to the emulator, keeps the
OCR model warm, and executes small scripts (tap / wait / swipe / see ...) at
machine speed. The agent talks to it through the `ark` client and reads compact
text instead of screenshots.

All coordinates are in MAA's normalized 1280x720 space.
"""
import json
import os
import re
import sys as _sys
_sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
if __package__:
    from . import arknav
else:
    import arknav

HOME = Path(os.environ.get("ARKFAST_HOME", Path.home() / ".arkfast"))
SKILL = Path(__file__).resolve().parents[1]
PORT = int(os.environ.get("ARKFAST_PORT", "17317"))
W, H = 1280, 720

REGIONS = {
    "top": (0, 0, W, 180), "bottom": (0, 540, W, 180),
    "left": (0, 0, 640, H), "right": (640, 0, 640, H),
    "tl": (0, 0, 640, 360), "tr": (640, 0, 640, 360),
    "bl": (0, 360, 640, 360), "br": (640, 360, 640, 360),
    "center": (320, 180, 640, 360), "all": (0, 0, W, H),
}
KEYS = {"back": 4, "home": 3, "esc": 111, "enter": 66}
GOTO = {
    "home": "首页", "terminal": "终端", "squad": "编队", "operator": "干员",
    "shop": "采购中心", "recruit": "公开招募", "gacha": "干员寻访",
    "mission": "任务", "base": "基建", "depot": "仓库", "friend": "好友",
    "archive": "档案",
}


# Icon-only controls that OCR cannot see: (template files, roi, threshold)
WIDGETS = {
    "back": (["Return.png", "Return-White.png"], (0, 0, 180, 80), 0.7),
    "menu": (["Menu.png"], (190, 0, 160, 140), 0.85),
    "confirm": (["PopupConfirm.png"], (630, 380, 650, 200), 0.8),
    "cancel": (["PopupCancel.png"], (0, 380, 650, 200), 0.8),
    "close": (["CloseAnno.png"], (1000, 0, 280, 220), 0.8),
    "skip": (["SkipThePreBattlePlot.png", "RecruitSkip.png", "GachaSkip.png"], (1080, 0, 200, 150), 0.8),
    "loading": (["LoadingIcon.png"], (480, 210, 320, 280), 0.8),
}
QUICK_TPL = {"首页": "Home.png", "终端": "Terminal.png", "干员": "OperBox.png", "采购中心": "Mall.png",
             "公开招募": "Recruit.png", "干员寻访": "Gacha.png", "基建": "Infrast.png"}


# Short Chinese aliases for icon-only buttons, resolved to MAA task nodes / templates.
ALIASES = {
    "升级": "OperProgress@LevelUpPageEnter", "升级选最高": "OperProgress@LevelUpPageSelectMax",
    "升级确认": "OperProgress@LevelUpPageConfirm", "升级确认2": "OperProgress@LevelUpPageConfirm2",
    "精英化": "OperProgress@EliteUpPageEnter", "精英化确认": "OperProgress@EliteUpPageConfirm",
    "技能升级": "OperProgress@SkillUpgrade", "技能升级确认": "OperProgress@SkillUpConfirm",
    "专精": "OperProgress@MasteryPageEnter", "专精确认": "InfrastTrainingConfirm",
    "专精技能1": "OperProgress@MasterySelectSkill1", "专精技能2": "OperProgress@MasterySelectSkill2",
    "专精技能3": "OperProgress@MasterySelectSkill3", "专精协助者": "OperProgress@MasterySelectTrainer",
    "加工加": "MiniGame@MaterialSynthesis@Increase", "加工减": "MiniGame@MaterialSynthesis@Decrease",
    "加工开始": "MiniGame@MaterialSynthesis@Start", "加工换人": "MiniGame@MaterialSynthesis@OpenOperatorList",
    "加工返回上级": "MiniGame@MaterialSynthesis@HasParent",
    "编队开始": "StartButton2", "代理指挥开": "UsePrts", "代理指挥关": "NotUsePrts",
    "切突袭": "ChangeToRaidDifficulty", "切普通": "ChangeToNormalDifficulty",
    "干员档案": "OperOpenInformationMenu",
    "职业展开": "BattleQuickFormationExpandRole", "职业收起": "BattleQuickFormationCollapseRole",
    "职业全部": "BattleQuickFormationRole-All", "职业先锋": "BattleQuickFormationRole-Pioneer",
    "职业近卫": "BattleQuickFormationRole-Warrior", "职业重装": "BattleQuickFormationRole-Tank",
    "职业狙击": "BattleQuickFormationRole-Sniper", "职业术师": "BattleQuickFormationRole-Caster",
    "职业医疗": "BattleQuickFormationRole-Medic", "职业辅助": "BattleQuickFormationRole-Support",
    "职业特种": "BattleQuickFormationRole-Special",
    "肉鸽确认": "BlackFlow@Roguelike@LastRewardConfirm", "肉鸽开始探索": "BlackFlow@Roguelike@StartExplore",
    "肉鸽继续探索": "BlackFlow@Roguelike@Continue", "肉鸽放弃": "BlackFlow@Roguelike@Abandon",
    "肉鸽放弃确认": "BlackFlow@Roguelike@AbandonConfirm", "肉鸽出发": "BlackFlow@Roguelike@MovePreviewEnter",
    "肉鸽关闭事件": "BlackFlow@Roguelike@CloseEvent", "肉鸽关闭藏品": "BlackFlow@Roguelike@CloseCollection",
    "肉鸽地图缩小": "BlackFlow@Roguelike@MapPrepare-ZoomOut", "肉鸽招募确认": "BlackFlow@Roguelike@ChooseOperConfirm",
    "肉鸽离开商店": "BlackFlow@Roguelike@StageTraderLeave", "肉鸽离开确认": "BlackFlow@Roguelike@StageTraderLeaveConfirm",
    "肉鸽购买确认": "BlackFlow@Roguelike@CultivateBuyConfirm", "肉鸽出售确认": "BlackFlow@Roguelike@CultivateSellConfirm",
    "肉鸽商店刷新": "BlackFlow@Roguelike@CultivateRefresh", "肉鸽离开招募": "BlackFlow@Roguelike@EmployLeave",
    "快捷编队": "BattleQuickFormation", "编队清空": "BattleQuickFormationClear", "编队确认": "BattleQuickFormationConfirm",
}


# goto: scene that proves arrival (only scenes whose rules were verified on the real device)
DEST_SCENE = {"首页": "home", "终端": "terminal", "基建": "base_overview", "公开招募": "recruit",
              "干员": "oper_list", "干员寻访": "gacha"}
BASE_SUB = {"base_room", "workshop", "workshop_recipes", "base_oper_select", "training_select",
            "training_confirm", "base_drone_confirm"}
# list screens and the directions to scroll when a target is off-page (forward first, then back)
LIST_SCENES = {"oper_list": ("left", "right"), "oper_select": ("left", "right"), "base_oper_select": ("left", "right"),
               "workshop_recipes": ("up", "down"), "stage_map": ("left", "right")}
TIP_SCENES = {"rogue_main", "rogue_run", "rogue_recruit", "rogue_difficulty", "training_select", "training_confirm", "oper_detail", "oper_list", "workshop", "workshop_recipes", "module_detail", "module_upgrade",
              "oper_select", "base_oper_select", "formation"}


class Fail(Exception):
    """A step could not be completed; the script stops and the screen is dumped."""


def log(*a):
    try:
        p = HOME / "arkd.log"
        if p.exists() and p.stat().st_size > 2_000_000:
            p.replace(HOME / "arkd.log.1")
        with open(p, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a) + "\n")
    except OSError:
        pass


# MaaFramework's own debug log, maafw.log: every recognition at TRACE level, about 1 MB a minute while busy.
# MaaFW 5.x renames it to maafw.bak.<time>.log at 16 MB and never deletes the backups. That once filled C:
# (12 GB in one scratch ARKFAST_HOME, 6.7 GB in ~/.arkfast/framework/debug), so the log is OFF by default.
# When it is turned on, only the newest few backups are kept. Environment variables win over config.json:
#   ARKFAST_MAA_LOG=1             config.json "maa_log": true      write maafw.log
#   ARKFAST_MAA_LOG_DIR=D:/logs   "maa_log_dir": "D:/logs"         <dir>/arkd<port>/maafw.log
#                                                                  (default <ARKFAST_HOME>/framework/debug)
#   ARKFAST_MAA_LOG_KEEP=2        "maa_log_keep": 2                backups kept: at most about (n+1) x 16 MB
def maa_log_settings(cfg):
    env = (os.environ.get("ARKFAST_MAA_LOG") or "").strip().lower()
    on = (env not in ("0", "false", "no", "off")) if env else bool(cfg.get("maa_log", False))
    base = os.environ.get("ARKFAST_MAA_LOG_DIR") or cfg.get("maa_log_dir")
    d = Path(base) / f"arkd{PORT}" if base else HOME / "framework" / "debug"
    try:
        keep = max(0, int(os.environ.get("ARKFAST_MAA_LOG_KEEP") or cfg.get("maa_log_keep", 2)))
    except (TypeError, ValueError):
        keep = 2
    return on, d, keep


def prune_maa_logs(d, keep):
    """Deletes all but the newest `keep` maafw.bak.*.log in d (MaaFW never deletes them itself)."""
    try:
        baks = sorted(Path(d).glob("maafw.bak.*.log"), key=lambda p: p.stat().st_mtime)
    except OSError:
        return 0
    n = 0
    for p in baks[:max(0, len(baks) - keep)]:
        try:
            p.unlink()
            n += 1
        except OSError:
            pass
    return n


def _offline_controller():
    """ARKFAST_OFFLINE: a controller with a blank 1280x720 screen whose inputs do nothing (offline `load` tests)."""
    import numpy as np
    from maa.controller import CustomController

    class Offline(CustomController):
        def connect(self): return True
        def request_uuid(self): return "arkfast-offline"
        def start_app(self, intent): return True
        def stop_app(self, intent): return True
        def screencap(self): return np.zeros((720, 1280, 3), np.uint8)
        def click(self, x, y): return True
        def swipe(self, x1, y1, x2, y2, duration): return True
        def touch_down(self, contact, x, y, pressure): return True
        def touch_move(self, contact, x, y, pressure): return True
        def touch_up(self, contact): return True
        def click_key(self, keycode): return True
        def input_text(self, text): return True
        def key_down(self, keycode): return True
        def key_up(self, keycode): return True

    ctrl = Offline()
    ctrl.post_connection().wait()
    return ctrl


def norm(s):
    return unicodedata.normalize("NFKC", s).replace(" ", "").lower()


def meaningful(s):
    return any(unicodedata.category(c)[0] in "LN" for c in s)


def load_config():
    cfg = {"adb": None, "address": None, "maa_resource": None, "ocr_device": "auto",
           "min_score": 0.6, "settle_max": 1.5, "find_timeout": 4.0}
    p = HOME / "config.json"
    if p.exists():
        cfg.update(json.loads(p.read_text(encoding="utf-8")))
    if not cfg["adb"] or not cfg["address"]:
        prof = Path.home() / "maa-cli/config/profiles/default.json"
        if prof.exists():
            conn = json.loads(prof.read_text(encoding="utf-8")).get("connection", {})
            cfg["adb"] = cfg["adb"] or conn.get("adb_path")
            cfg["address"] = cfg["address"] or conn.get("address") or conn.get("device")
    if not cfg["maa_resource"]:
        roots = [Path.home() / "maa-cli/data/resource", Path.home() / "maa-cli/data/MaaResource/resource",
                 Path("D:/maa/resource")]
        cfg["maa_resource"] = [str(r) for r in roots if r.is_dir()]
    if isinstance(cfg["maa_resource"], str):
        cfg["maa_resource"] = [cfg["maa_resource"]]
    return cfg


# --------------------------------------------------------------------------
# MAA task nodes: reuse MAA's own templates, texts and regions by name.
# --------------------------------------------------------------------------
class Nodes:
    def __init__(self, roots):
        self.tasks, self.tpl = {}, {}
        for root in roots:
            root = Path(root)
            for f in sorted((root / "tasks").rglob("*.json")) if (root / "tasks").is_dir() else []:
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(data, dict):
                    for k, v in data.items():
                        if isinstance(v, dict):
                            self.tasks[k] = v
            if (root / "template").is_dir():
                for p in (root / "template").rglob("*.png"):
                    self.tpl[p.name] = p
        self._cache, self._img = {}, {}

    def get(self, name, depth=0):
        if name in self._cache:
            return self._cache[name]
        if depth > 12:
            return None
        raw, base = self.tasks.get(name), None
        if raw is not None and raw.get("baseTask"):
            base = self.get(raw["baseTask"], depth + 1)
        elif "@" in name:
            base = self.get(name.split("@", 1)[1], depth + 1)
        if raw is None and base is None:
            return None
        node = dict(base or {})
        node.update(raw or {})
        if node.get("algorithm", "MatchTemplate") == "MatchTemplate":
            if not (raw and "template" in raw):
                own = name + ".png"
                node["template"] = own if own in self.tpl else (base or {}).get("template", own)
        self._cache[name] = node
        return node

    def image(self, fname):
        import cv2
        import numpy as np
        fname = fname.replace("\\", "/").split("/")[-1]
        if fname not in self._img:
            p = self.tpl.get(fname)
            self._img[fname] = None if p is None else cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        return self._img[fname]

    def search(self, kw, limit=40):
        kw = kw.lower()
        out = []
        for name, raw in self.tasks.items():
            texts = raw.get("text") if isinstance(raw.get("text"), list) else []
            if kw in name.lower() or any(kw in str(t).lower() for t in texts):
                n = self.get(name) or {}
                algo = n.get("algorithm", "MatchTemplate")
                desc = f"@{name}  {algo}"
                if algo == "OcrDetect" and n.get("text"):
                    desc += " text=" + "/".join(map(str, n["text"][:4]))
                if n.get("roi"):
                    desc += " roi=" + ",".join(map(str, n["roi"]))
                if n.get("action"):
                    desc += " " + n["action"]
                out.append(desc)
                if len(out) >= limit:
                    break
        for fname, path in self.tpl.items():
            if len(out) >= limit + 15:
                break
            if kw in fname.lower():
                out.append(f"@{fname[:-4]}  template-file ({path.parent.name}/)")
        return out


# --------------------------------------------------------------------------
# Engine: screenshot / OCR / template match / touch
# --------------------------------------------------------------------------
_input_meter = threading.local()


def _mark_input():
    """One monotonic timestamp per opted-in HTTP worker, including when the UI lock is released."""
    if getattr(_input_meter, "first", 0) is None:
        _input_meter.first = time.perf_counter_ns()


def _team_transition(words):
    """Two mutually exclusive squad layers are visible during the fade."""
    if not any(d["t"] == "快捷编队" and 850 <= d["x"] <= 1030 and d["y"] < 60 for d in words):
        return False
    if any(d["t"] == "确认" and d["x"] > 1060 and d["y"] > 620 for d in words):
        return True
    left = {d["t"] for d in words if d["x"] < 305 and 295 < d["y"] < 350}
    return "技能" in left and ("分支+" in left or "分支" in left)


class Engine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.frame = None        # last screenshot (BGR 720x1280)
        self.words = None        # full-screen OCR of self.frame, or None
        self.dirty = True        # an action happened since the last screenshot
        self.dry = False
        self.frozen = None       # image loaded from a file (offline analysis); implies dry
        self._ocr_memo = None    # (frame, words) of the last full-screen OCR
        self.tipped = set()      # scenes whose doc pointer was already shown
        self._gray_tpl = {}
        self.fast_layout = None  # e.g. "oper_select": left detail panel is skipped by OCR
        self.stats = {"cap": 0, "ocr": 0, "tap": 0, "cap_ms": 0.0, "ocr_ms": 0.0, "ocr_reuse": 0, "ocr_partial": 0}
        self.nodes = Nodes(cfg["maa_resource"])
        self.scenes = self._load_json(SKILL / "data/scenes.json", [])
        self.points_path = HOME / "points.json"
        self.points = self._load_json(self.points_path, {})
        self._init_framework()
        if not os.environ.get("ARKFAST_OFFLINE"):
            from concurrent.futures import ThreadPoolExecutor
            self._atlas_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ui-archive")

    @staticmethod
    def _load_json(path, default):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    def _init_framework(self):
        import shutil
        from maa.define import LoggingLevelEnum
        from maa.resource import Resource
        from maa.tasker import Tasker
        from maa.toolkit import Toolkit
        Tasker.set_stdout_level(LoggingLevelEnum.Off)
        # init_option() applies <framework>/config/maa_option.json, and homes made before this change say
        # "logging": true there. Rewrite it on every boot; maafw.log is switched on below only when asked for.
        fw = HOME / "framework"
        (fw / "config").mkdir(parents=True, exist_ok=True)
        (fw / "config/maa_option.json").write_text(json.dumps(
            {"logging": False, "save_draw": False, "save_on_error": False, "stdout_level": 0, "draw_quality": 85},
            indent=4), encoding="utf-8")
        Toolkit.init_option(str(fw))
        Tasker.set_save_draw(False)
        Tasker.set_save_on_error(False)
        Tasker.set_debug_mode(False)
        self.maa_log, self.maa_log_dir, self.maa_log_keep = maa_log_settings(self.cfg)
        if self.maa_log:
            self.maa_log_dir.mkdir(parents=True, exist_ok=True)
            n = prune_maa_logs(self.maa_log_dir, self.maa_log_keep)
            Tasker.set_log_dir(str(self.maa_log_dir))
            log("maafw.log on:", self.maa_log_dir, f"keep {self.maa_log_keep} backups, pruned {n}")
        bundle = HOME / "bundle"
        model = bundle / "model/ocr"
        model.mkdir(parents=True, exist_ok=True)
        (bundle / "image").mkdir(exist_ok=True)
        (bundle / "pipeline").mkdir(exist_ok=True)
        src = next((Path(r) / "PaddleOCR" for r in self.cfg["maa_resource"] if (Path(r) / "PaddleOCR/rec/keys.txt").exists()), None)
        if src is None and not (model / "rec.onnx").exists():
            raise RuntimeError("MAA OCR model not found; set maa_resource in ~/.arkfast/config.json")
        if src is not None:
            for s, n in (("det/inference.onnx", "det.onnx"), ("rec/inference.onnx", "rec.onnx"), ("rec/keys.txt", "keys.txt")):
                if not (model / n).exists() or (model / n).stat().st_mtime < (src / s).stat().st_mtime:
                    shutil.copy2(src / s, model / n)
        (bundle / "pipeline/arkfast.json").write_text('{"ArkfastNoop":{"recognition":"DirectHit","action":"DoNothing"}}', encoding="utf-8")
        self.resource = Resource()
        dev = self.cfg.get("ocr_device", "auto")
        ok = False
        if dev in ("auto", "dml", "gpu"):
            try:
                ok = bool(self.resource.use_directml())
            except Exception:
                ok = False
        if not ok:
            self.resource.use_cpu()
        self.ocr_device = "directml" if ok else "cpu"
        self.resource.post_bundle(bundle).wait()
        self.resource_cpu = None
        if ok:
            try:
                self.resource_cpu = Resource()
                self.resource_cpu.use_cpu()
                self.resource_cpu.post_bundle(bundle).wait()
            except Exception as ex:
                log("cpu ocr engine unavailable", ex)
                self.resource_cpu = None
        self.fast_ocr = None
        self._ui_digits = False
        self._digits_disabled = False
        if ok:
            try:
                import fastocr
                self.fast_ocr = fastocr.load(model)
                if self.fast_ocr is not None:
                    log("fixed shape full-screen OCR enabled on DirectML", self.fast_ocr.device)
                    if not os.environ.get("ARKFAST_OFFLINE"):
                        try:
                            self.fast_ocr.prepare_ui()
                        except Exception as exc:
                            log("UI models will load on demand:", exc)
            except Exception as ex:
                log("optional OCR unavailable, continuing with native MAA:", ex)
        self.connect()
        # warm the OCR model so the first real call is fast
        try:
            self.ocr(self.cap())
        except Exception as e:  # device may be asleep; stay up and retry on demand
            log("warmup failed", e)

    def connect(self):
        from maa.controller import AdbController
        from maa.tasker import Tasker
        from maa.toolkit import Toolkit
        if os.environ.get("ARKFAST_OFFLINE"):
            # test-only daemon for `load <frame>; see` without the emulator: blank screen, every input is a no-op
            self._bind(_offline_controller())
            log("connected offline (ARKFAST_OFFLINE): only `load` frames are meaningful")
            return
        adb, addr = self.cfg["adb"], self.cfg["address"]
        if not adb or not addr:
            raise RuntimeError("No ADB path/address; set them in ~/.arkfast/config.json")
        try:
            subprocess.run([adb, "connect", addr], capture_output=True, timeout=8,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            pass
        dev = None
        try:
            dev = next((d for d in Toolkit.find_adb_devices() if d.address == addr), None)
        except Exception:
            dev = None
        ctrl = None
        if dev is not None:
            # Emulator extras give MuMu direct screencap (~15ms). Input stays on MaaFramework's
            # default methods (MaaTouch first), the same path maa-cli / Maa-Agent use on this device.
            from maa.define import MaaAdbInputMethodEnum
            ctrl = AdbController(dev.adb_path, dev.address, dev.screencap_methods,
                                 MaaAdbInputMethodEnum.Default, dev.config)
            ctrl.post_connection().wait()
            if not ctrl.connected:
                log("extras connection failed; falling back to plain ADB")
                ctrl, dev = None, None
        if ctrl is None:
            ctrl = AdbController(adb, addr)
            ctrl.post_connection().wait()
        if not ctrl.connected:
            raise RuntimeError(f"Cannot connect to {addr}; is the emulator running?")
        self._bind(ctrl)
        log("connected", addr, "extras" if dev is not None else "plain")

    def _bind(self, ctrl):
        from maa.tasker import Tasker
        self.controller = ctrl
        self.tasker = Tasker()
        self.tasker.bind(self.resource, ctrl)
        if not self.tasker.inited:
            raise RuntimeError("MaaFramework tasker failed to initialize")
        self.tasker_cpu = None
        if getattr(self, "resource_cpu", None) is not None:
            try:
                self.tasker_cpu = Tasker()
                self.tasker_cpu.bind(self.resource_cpu, ctrl)
                if not self.tasker_cpu.inited:
                    self.tasker_cpu = None
            except Exception as ex:
                log("cpu tasker unavailable", ex)
                self.tasker_cpu = None
        self.frame, self.words, self.dirty = None, None, True
        self._ocr_memo = None
        self._region_cache = {}
        self._icon_cache = {}
        self._map_readout = None

    # ---- eyes -------------------------------------------------------------
    def cap(self):
        if self.frozen is not None:
            if self.frame is not self.frozen:
                self.frame, self.words = self.frozen, None
            self.dirty = False
            return self.frame
        t = time.perf_counter()
        img = None
        for attempt in range(2):
            job = self.controller.post_screencap()
            job.wait()
            img = job.get()
            if img is not None:
                break
            log("screencap failed; reconnecting")
            self.connect()
        if img is None:
            raise Fail("screencap failed (emulator not reachable)")
        if img.shape[0] != H or img.shape[1] != W:
            raise Fail(f"unexpected screenshot size {img.shape[1]}x{img.shape[0]}; the game must be landscape 16:9")
        self.stats["cap"] += 1
        self.stats["cap_ms"] += (time.perf_counter() - t) * 1000
        # A controller may write the next capture into the same ndarray.
        # Identity alone must never carry a grey map into a new capture.
        self._gray_of = None
        self.frame, self.words, self.dirty = img, None, False
        self._capture_tick = (id(img), time.perf_counter())
        self._prepared_map = None
        self._exact_ocr = None
        self.frame_t = time.time()                        # (arkclock.now: a reading carries its frame's time)
        if getattr(self, "dp_clock", None) is not None:   # a battle clock exists: this frame is a timer reading
            try:
                import arkclock
                self.gt_frame = id(img)
                arkclock.tick(self, img, self.frame_t)
            except Exception:
                pass
        return img

    @staticmethod
    def _non_battle_page(words):
        """A dark dialog can look like two disabled combat controls and an
        empty DP bar. Require two distinct, high-confidence non-combat lines."""
        labels = [w["t"] for w in words if w["s"] >= .84]
        pairs = (
            ("本次探索不再提示", "本次战斗后离开"),
            ("是否跳过剧情", "跳过"),
            ("通过层数", "通过步数"),
            ("特勤经验转化", "特勤干员"),
            ("零件箱", "行动力"),
            ("OPERATION", "ISW-"),
            ("已留存招募券", "尽头节点使用"),
            ("进入黑潭", "未萌生的摇篮"),
            # Results, pre-battle roster, forced pursuit and title screens
            # can all have a dark strip in the position of the DP gauge.
            ("本次作战", "完美的战术"),
            ("快捷编队", "编队上限"),
            ("你耗尽了所有行动力", "无路可逃"),
            ("黑流树海中的道路危机四伏", "通过提升干员等级"),
            ("开始唤醒", "ARKNIGHTS"),
        )
        return any(i != j for a, b in pairs for i, line in enumerate(labels) if a in line
                   for j, other in enumerate(labels) if b in other)

    def _fast_words(self, img, roi=(0, 0, W, H)):
        """Optional full screen path. Retain native battle, small ROI and digit reads."""
        fast = getattr(self, "fast_ocr", None)
        if fast is None:
            return None
        try:
            import arkclock
            clock = arkclock.time_state(img)
            if clock is not None and (clock.get("sure") is not False or roi != (0, 0, W, H)
                                      or clock.get("paused") or clock.get("speed") or clock.get("sel")):
                return None
            left, top, width, height = roi
            tile = img[top:top+height, left:left+width]
            result = fast.read(tile)
            if result is None:
                return None
            words = [dict(t=t, n=norm(t), x=x+left, y=y+top, w=w, h=h, s=s)
                     for (x, y, w, h), t, s in result
                     if t and s >= self.cfg["min_score"] and meaningful(t)]
            if clock is not None and not self._non_battle_page(words):
                return None
            if not words and img[::8, ::8].std() > 24:
                return None
            self.stats["ocr_fast"] = self.stats.get("ocr_fast", 0) + 1
            return words
        except Exception as ex:
            self.fast_ocr = None
            log("fixed shape OCR failed, falling back to MAA:", ex)
            return None

    def _ocr_raw(self, img, roi, cpu=False):
        """One OCR call on a region; returns filtered word dicts."""
        roi = tuple(int(v) for v in roi)
        words = self._fast_words(img, roi) if not cpu and roi in ((0, 0, W, H), (810, 100, 470, 480)) else None
        if words is None:
            words = self._native_words(img, roi, cpu)
        self.stats["ocr"] += 1
        if self.stats["ocr"] % 50 == 0:
            for t in (self.tasker, self.tasker_cpu):
                try:
                    t.clear_cache()
                except Exception:
                    pass
        return words

    def _native_words(self, img, roi, cpu=False):
        from maa.pipeline import JOCR
        # Small regions go to the CPU engine: no GPU round trip, and no DirectML re-compilation for
        # every new region shape. The full screen (a fixed, always-warm shape) stays on DirectML.
        tasker = self.tasker_cpu if (self.tasker_cpu is not None and (cpu or roi[2] * roi[3] <= 50000)) else self.tasker
        job = tasker.post_recognition("OCR", JOCR(roi=roi, threshold=0.3), img)
        job.wait()
        raw = []
        try:
            detail = job.get()
            try:
                reco = detail.nodes[-1].recognition
            except Exception:
                reco = tasker.get_node_detail(detail.node_id_list[-1]).recognition
            if reco is not None and reco.raw_detail:
                raw = reco.raw_detail.get("all", []) or []
        except Exception as e:
            log("ocr detail error", e)
        words = []
        for r in raw:
            text = (r.get("text") or "").strip()
            if not text or r.get("score", 0) < self.cfg["min_score"] or not meaningful(text):
                continue
            x, y, w, h = r["box"]
            words.append({"t": text, "n": norm(text), "x": x, "y": y, "w": w, "h": h, "s": r.get("score", 0)})
        return words

    def ocr_line(self, img, roi):
        """Recognition only (no text detection) on a tight box: for stylised digits the detector misses."""
        return self._read_region(img, roi, line=True)

    def _read_region(self, img, roi, *, line=False):
        """Only identical region pixels with identical coordinates may reuse an OCR reading."""
        import numpy as np
        x, y, w, h = map(int, roi)
        exact = 0 <= x < x+w <= img.shape[1] and 0 <= y < y+h <= img.shape[0] and w*h <= 200000
        if exact:
            if not hasattr(self, "_region_cache"):
                self._region_cache = {}
            key = line, (line and getattr(self, '_ui_digits', False)), img.shape, x, y, w, h
            pixels = img[y:y+h, x:x+w]
            previous = self._region_cache.get(key)
            if previous is not None and np.array_equal(previous[0], pixels):
                self.stats["ocr_reuse"] += 1
                return previous[1] if line else [d.copy() for d in previous[1]]
        value = self._line_raw(img, roi) if line else self._ocr_raw(img, roi)
        if exact and value:
            if len(self._region_cache) >= 12 and key not in self._region_cache:
                del self._region_cache[next(iter(self._region_cache))]
            self._region_cache[key] = pixels.copy(), value if line else [d.copy() for d in value]
        return value

    def _allow_ui_digits(self, scene):
        if (scene not in ("rogue_run", "rogue_recruit") or getattr(self, "fast_ocr", None) is None
                or getattr(self, "_digits_disabled", False)):
            return False
        try:
            import arkclock
            return arkclock.time_state(self.frame) is None
        except Exception:
            return False

    def _line_raw(self, img, roi):
        if getattr(self, "_ui_digits", False) and getattr(self, "fast_ocr", None) is not None:
            x, y, w, h = map(int, roi)
            if 0 <= x < x+w <= img.shape[1] and 0 <= y < y+h <= img.shape[0]:
                try:
                    tile = img[y:y+h, x:x+w]
                    if (x, y, w, h) in ((158, 30, 80, 28), (160, 29, 75, 28), (171, 30, 64, 27)):
                        # _recover_run_life still requires the independently
                        # isolated numerator and agreement of multiple crops.
                        value = self.fast_ocr.fraction(tile)
                    else:
                        value = self.fast_ocr.digits(tile)
                    if value is not None:
                        self.stats["fast_digits"] = self.stats.get("fast_digits", 0) + 1
                        return value
                except Exception as ex:
                    self._digits_disabled = True
                    self._ui_digits = False
                    log("UI digit acceleration failed, falling back to MAA:", ex)
        return self._line_native(img, roi)

    def _line_native(self, img, roi):
        from maa.pipeline import JOCR
        tasker = self.tasker_cpu or self.tasker
        roi = tuple(int(v) for v in roi)
        x, y, w, h = roi
        if (getattr(self, "dp_clock", None) is None and img.shape == (H, W, 3)
                and 0 <= x < x+w <= W and 0 <= y < y+h <= H and min(w,h) >= 8 and w*h <= 50000):
            # Recognition-only reads have no detector, coordinates or
            # surrounding context to translate. Pass the identical BGR tile
            # over the native boundary instead of copying 2.7 MB per digit.
            img = img[y:y+h,x:x+w].copy()
            roi = (0, 0, w, h)
        job = tasker.post_recognition("OCR", JOCR(roi=roi, threshold=0.3, only_rec=True), img)
        job.wait()
        try:
            detail = job.get()
            try:
                reco = detail.nodes[-1].recognition
            except Exception:
                reco = tasker.get_node_detail(detail.node_id_list[-1]).recognition
            raw = (reco.raw_detail.get("all", []) if reco is not None and reco.raw_detail else []) or []
            return "".join(r.get("text", "") for r in raw).strip()
        except Exception:
            return ""

    def _changed_rects(self, old, new, words, ignore):
        """Rectangles (x,y,w,h) covering what changed between two frames, or None if too much changed."""
        import cv2
        import numpy as np
        # One pixel can turn a price, counter or checkbox into a different
        # answer. Compare all channels at native resolution, including odd rows.
        if old.shape != (H, W, 3) or new.shape != old.shape:
            return None
        # The full comparison below rejects changes in >20 distinct blocks.
        # A single changed pixel in each of 21 blocks already proves that.
        # Sparse sampling may only force a full read, never authorize reuse.
        if not ignore and np.count_nonzero(np.any(
                old[60::120, 80::160] != new[60::120, 80::160], axis=2)) > 20:
            return None
        delta = cv2.absdiff(old, new)
        d = cv2.bitwise_not(cv2.inRange(delta, (0, 0, 0), (0, 0, 0)))
        for ix, iy, iw, ih in ignore:
            d[iy:iy+ih, ix:ix+iw] = 0
        changed = cv2.countNonZero(d)
        if not changed:
            return []
        if changed > .15 * W * H:
            return None
        blocks = d.reshape(6, 120, 8, 160).any(axis=(1, 3))
        if blocks.sum() > 20:
            return None
        seen, rects = np.zeros_like(blocks), []
        for by in range(6):
            for bx in range(8):
                if not blocks[by, bx] or seen[by, bx]:
                    continue
                stack, comp = [(by, bx)], []
                seen[by, bx] = True
                while stack:
                    cy, cx = stack.pop()
                    comp.append((cy, cx))
                    for ny, nx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)):
                        if 0 <= ny < 6 and 0 <= nx < 8 and blocks[ny, nx] and not seen[ny, nx]:
                            seen[ny, nx] = True
                            stack.append((ny, nx))
                y0, y1 = min(c[0] for c in comp)*120, (max(c[0] for c in comp)+1)*120
                x0, x1 = min(c[1] for c in comp)*160, (max(c[1] for c in comp)+1)*160
                x, y, w, h = cv2.boundingRect(d[y0:y1, x0:x1])
                rx0, ry0 = x0+x-15, y0+y-15
                rx1, ry1 = x0+x+w+15, y0+y+h+15
                while True:                             # never cut a previous word or duplicate it across two regions
                    bounds = rx0, ry0, rx1, ry1
                    for wd in words:
                        if wd["x"] < rx1 and wd["x"] + wd["w"] > rx0 and wd["y"] < ry1 and wd["y"] + wd["h"] > ry0:
                            rx0, ry0 = min(rx0, wd["x"] - 6), min(ry0, wd["y"] - 6)
                            rx1, ry1 = max(rx1, wd["x"] + wd["w"] + 6), max(ry1, wd["y"] + wd["h"] + 6)
                    if bounds == (rx0, ry0, rx1, ry1):
                        break
                rx0, ry0, rx1, ry1 = max(0, rx0), max(0, ry0), min(W, rx1), min(H, ry1)
                if any(x < rx1 and x+w > rx0 and y < ry1 and y+h > ry0 for x, y, w, h in rects):
                    return None
                rects.append((rx0, ry0, rx1 - rx0, ry1 - ry0))
        if len(rects) > 3 or sum(r[2] * r[3] for r in rects) > 0.15 * W * H:
            return None      # a big change is cheaper as one full-screen pass on the GPU
        return rects

    def _layout(self, img):
        """Cheap pre-check (templates only) for screens whose expensive parts can be skipped."""
        # During a dump the fixed button icons can be read on another thread.
        if not hasattr(self, "_layout_cache"):
            self._layout_cache = {}
        if self.match_gray(img, ["BattleQuickFormationClear.png"], 0.8, (334, 605, 286, 115),
                           cache=self._layout_cache):
            return "oper_select"
        return None

    def ocr(self, img, roi=None):
        import numpy as np
        t = time.perf_counter()
        if roi is not None:
            words = self._read_region(img, roi)
            words.sort(key=lambda d: (d["y"] + d["h"] // 2, d["x"]))
            self.stats["ocr_ms"] += (time.perf_counter() - t) * 1000
            return words
        memo = self._ocr_memo
        if (memo is not None and memo[0].shape == img.shape
                and np.array_equal(memo[0][::120, ::160], img[::120, ::160])
                and np.array_equal(memo[0], img)):
            self.stats["ocr_reuse"] += 1
            words = [w.copy() for w in memo[1]]
            if img is self.frame:
                self.words = words
                self._exact_ocr = memo
            self.stats["ocr_ms"] += (time.perf_counter() - t) * 1000
            return words
        layout = self._layout(img)
        ignore = [(0, 205, 385, 515)] if layout == "oper_select" else []
        words = None
        if memo is not None and memo[0].shape == img.shape and memo[2] == layout:
            rects = self._changed_rects(memo[0], img, memo[1], ignore)
            if (rects and not layout and getattr(self, "fast_ocr", None) is not None
                    and (len(rects) > 1 or rects[0][2]*rects[0][3] > 32000)):
                rects = None  # a fixed-shape pass is faster than multiple CPU regions
            if rects is not None:
                keep = [w.copy() for w in memo[1] if not any(w["x"] < r[0]+r[2] and w["x"]+w["w"] > r[0]
                                                            and w["y"] < r[1]+r[3] and w["y"]+w["h"] > r[1] for r in rects)]
                for r in rects:
                    keep += [w for w in self._ocr_raw(img, r, cpu=True)
                             if not any(ix <= w["x"] + w["w"] / 2 < ix + iw and iy <= w["y"] + w["h"] / 2 < iy + ih for ix, iy, iw, ih in ignore)]
                words = keep
                self.stats["ocr_partial"] += 1
        if words is None:
            if layout == "oper_select":      # cards + buttons, and only the header of the left detail panel
                words = self._ocr_raw(img, (385, 0, 895, 720)) + self._ocr_raw(img, (0, 80, 385, 125))
            else:
                words = self._ocr_raw(img, (0, 0, W, H))
        words = sorted(words, key=lambda d: (d["y"] + d["h"] // 2, d["x"]))
        self.fast_layout = layout
        # The controller may reuse a capture buffer and parsers may annotate
        # words. Keep an isolated snapshot for the next comparison.
        self._ocr_memo = (img.copy(), [w.copy() for w in words], layout)
        if img is self.frame:
            self.words = words
        self.stats["ocr_ms"] += (time.perf_counter() - t) * 1000
        return words

    def screen(self, fresh=False):
        """Current frame + full OCR; re-captures if an action happened since."""
        if fresh or self.dirty or self.frame is None:
            self.cap()
        if self.words is None:
            self.ocr(self.frame)
        return self.frame, self.words

    def match(self, img, files, thresholds, roi):
        import cv2
        import numpy as np
        x, y, w, h = [int(v) for v in roi]
        x, y = max(0, x), max(0, y)
        w, h = min(W - x, w), min(H - y, h)
        region = img[y:y + h, x:x + w]
        best = None
        for f, th in zip(files, thresholds):
            tpl = self.nodes.image(f)
            if tpl is None or tpl.shape[0] > region.shape[0] or tpl.shape[1] > region.shape[1]:
                continue
            res = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED)
            res[~np.isfinite(res)] = 0
            _, mx, _, loc = cv2.minMaxLoc(res)
            if mx >= th and (best is None or mx > best[0]):
                best = (float(mx), (x + loc[0], y + loc[1], tpl.shape[1], tpl.shape[0]), f)
        return best

    def node_hit(self, name, img):
        """Recognize one MAA task node. Returns (x, y, desc) click point or None."""
        name = ALIASES.get(name, name)
        n = self.nodes.get(name)
        if n is None:
            if name in WIDGETS:
                return self.widget(name, img)
            fname = name if name.lower().endswith(".png") else name + ".png"
            if fname.split("/")[-1] not in self.nodes.tpl:
                raise Fail(f"unknown MAA node or template @{name} (try: nodes <keyword>)")
            m = self.match(img, [fname], [0.8], (0, 0, W, H))
            return None if m is None else (m[1][0] + m[1][2] // 2, m[1][1] + m[1][3] // 2, f"@{name}")
        algo = n.get("algorithm", "MatchTemplate")
        roi = n.get("roi") or [0, 0, W, H]
        rect = None
        if algo == "JustReturn":
            rect = n.get("specificRect") or roi
        elif algo == "MatchTemplate":
            files = n["template"] if isinstance(n["template"], list) else [n["template"]]
            th = n.get("templThreshold", 0.8)
            th = th if isinstance(th, list) else [th] * len(files)
            th = (th + [th[-1]] * len(files))[:len(files)]
            m = self.match(img, files, th, roi)
            rect = m[1] if m else None
        elif algo == "OcrDetect":
            texts = [norm(str(t)) for t in n.get("text") or []]
            for wd in self.ocr(img, roi):
                t = wd["t"]
                for pat, rep in n.get("ocrReplace") or []:
                    try:
                        t = re.sub(pat, rep.replace("$", "\\"), t)
                    except re.error:
                        pass
                t = norm(t)
                if any((t == q) if n.get("fullMatch") else (q in t) for q in texts):
                    rect = (wd["x"], wd["y"], wd["w"], wd["h"])
                    break
        else:
            raise Fail(f"@{name}: algorithm {algo} is not supported by arkfast")
        if rect is None:
            return None
        if n.get("action") == "ClickRect" and n.get("specificRect"):
            rect = n["specificRect"]
        elif n.get("rectMove"):
            mv = n["rectMove"]
            rect = (rect[0] + mv[0], rect[1] + mv[1], mv[2], mv[3])
        return int(rect[0] + rect[2] / 2), int(rect[1] + rect[3] / 2), f"@{name}"

    def gray(self, img):
        import cv2
        if getattr(self, "_gray_of", None) is not img:
            self._gray_of, self._gray = img, cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        return self._gray

    def match_gray(self, img, files, th, roi, *, cache=None):
        """Like match() but on grayscale: used for the fixed icon widgets checked on every dump."""
        import cv2
        import numpy as np
        x, y, w, h = [int(v) for v in roi]
        pixels = img[y:y+h, x:x+w]
        # Layout and icon checks visit the same fixed rectangles on every UI.
        # Reuse a hit or miss only for an identical full-resolution colour crop.
        key = tuple(files), th, tuple(roi)
        if cache is None:
            if not hasattr(self, "_icon_cache"):
                self._icon_cache = {}
            cache = self._icon_cache
        previous = cache.get(key)
        if previous is not None and np.array_equal(pixels, previous[0]):
            return previous[1]
        region = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
        best = None
        for f in files:
            if f not in self._gray_tpl:
                t = self.nodes.image(f)
                self._gray_tpl[f] = None if t is None else cv2.cvtColor(t, cv2.COLOR_BGR2GRAY)
            tpl = self._gray_tpl[f]
            if tpl is None or tpl.shape[0] > region.shape[0] or tpl.shape[1] > region.shape[1]:
                continue
            res = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED)
            res[~np.isfinite(res)] = 0
            _, mx, _, loc = cv2.minMaxLoc(res)
            if mx >= th and (best is None or mx > best[0]):
                best = (float(mx), (x + loc[0], y + loc[1], tpl.shape[1], tpl.shape[0]), f)
        if len(cache) >= 16 and key not in cache:
            cache.clear()
        cache[key] = pixels.copy(), best
        return best

    def widget(self, name, img):
        files, roi, th = WIDGETS[name]
        m = self.match_gray(img, files, th, roi)
        return None if m is None else (m[1][0] + m[1][2] // 2, m[1][1] + m[1][3] // 2, name)

    def widgets(self, img):
        out = []
        for name in WIDGETS:
            hit = self.widget(name, img)
            if hit:
                out.append(f"{name}@{hit[0]},{hit[1]}")
        return out

    # ---- hands ------------------------------------------------------------
    def tap(self, x, y):
        x, y = max(0, min(W - 1, int(x))), max(0, min(H - 1, int(y)))
        self.pre_tap = self.frame.copy() if self.frame is not None else None
        if not self.dry:
            _mark_input()
            self.controller.post_click(x, y).wait()
        self.stats["tap"] += 1
        self.dirty = True

    def hold_tap(self, x, y, ms=110):
        """A tap that stays down ~0.1 s.  A plain post_click is down+up at once: menus take it, but a deployed unit
        on the battlefield is not selected by it (the fighter's live finding 11-11: 'MaaTouch taps never select a unit')."""
        x, y = max(0, min(W - 1, int(x))), max(0, min(H - 1, int(y)))
        self.pre_tap = self.frame.copy() if self.frame is not None else None
        if not self.dry:
            c = self.controller
            try:
                _mark_input()
                if not c.post_touch_down(x, y).wait().succeeded:
                    raise RuntimeError("touch_down failed")
                time.sleep(ms / 1000)
                c.post_touch_up().wait()
            except Exception as ex:
                log("hold_tap fell back to click:", ex)
                c.post_click(x, y).wait()
        self.stats["tap"] += 1
        self.dirty = True

    def adb_tap(self, x, y):
        """`adb shell input tap` in device pixels (the raw resolution, 1600x900 on MuMu = x1.25): the Android input
        path, which selected units live where the injected taps did not."""
        x, y = max(0, min(W - 1, int(x))), max(0, min(H - 1, int(y)))
        self.pre_tap = self.frame.copy() if self.frame is not None else None
        if not self.dry:
            try:
                rw, rh = self.controller.resolution
                sx, sy = (rw / W, rh / H) if rw and rh else (1.25, 1.25)
            except Exception:
                sx = sy = 1.25
            _mark_input()
            self.controller.post_shell(f"input tap {int(round(x * sx))} {int(round(y * sy))}").wait()
        self.stats["tap"] += 1
        self.dirty = True

    def swipe(self, x1, y1, x2, y2, ms=300):
        if not self.dry:
            _mark_input()
            self.controller.post_swipe(int(x1), int(y1), int(x2), int(y2), int(ms)).wait()
        self.dirty = True

    def drag(self, x1, y1, x2, y2, ms=260, hold=0.09):
        if self.dry:
            self.dirty = True
            return
        c = self.controller
        try:
            _mark_input()
            if not c.post_touch_down(int(x1), int(y1)).wait().succeeded:
                raise RuntimeError("touch_down failed")
            steps = 8
            for i in range(1, steps + 1):
                c.post_touch_move(int(x1 + (x2 - x1) * i / steps), int(y1 + (y2 - y1) * i / steps)).wait()
                time.sleep(ms / 1000 / steps)
            time.sleep(hold)
            c.post_touch_up().wait()
        except Exception as ex:
            log("drag fell back to swipe:", ex)
            try:
                c.post_touch_up().wait()
            except Exception:
                pass
            c.post_swipe(int(x1), int(y1), int(x2), int(y2), 450).wait()
        self.dirty = True

    def key(self, code):
        if not self.dry:
            _mark_input()
            self.controller.post_click_key(int(code)).wait()
        self.dirty = True

    def pan_map(self, dx, dy):
        """A completed pan may already be visible on the first post-drag
        capture. Still require the normal quiet period before reading it."""
        before = None
        if (not self.dry and self.frozen is None and not self.dirty and self.frame is not None
                and 0 <= time.time() - getattr(self, "frame_t", 0) <= .8):
            before = self.frame[::8, ::8, 1].astype("int16")
        self.drag(640, 380, 640 + dx, 380 + dy)
        self.settle(.8, min_quiet=.12, before=before)

    def settle(self, max_s=None, min_quiet=0.22, *, before=None):
        """Wait until the screen stops changing. Returns elapsed ms."""
        import numpy as np
        max_s = self.cfg["settle_max"] if max_s is None else max_s
        if self.frozen is not None:
            self.dirty = False
            return 0.0
        t0 = time.perf_counter()
        prev = self.cap()[::8, ::8, 1].astype(np.int16)
        last_start = t0
        changed = bool(before is not None and before.shape == prev.shape
                       and (np.abs(prev - before) > 14).mean() >= .07)
        quiet_since = None
        while True:
            # Keep the quiet-period test. A slow capture already accounts
            # for part or all of the sampling interval.
            time.sleep(max(.01, .045 - (time.perf_counter() - last_start)))
            last_start = time.perf_counter()
            cur = self.cap()[::8, ::8, 1].astype(np.int16)
            now = time.perf_counter()
            moving = (np.abs(cur - prev) > 14).mean() > 0.012
            prev = cur
            if moving:
                changed, quiet_since = True, None
            elif quiet_since is None:
                quiet_since = now
            if quiet_since is not None and now - quiet_since >= min_quiet and (changed or now - t0 >= 0.45):
                break
            if now - t0 >= max_s:
                break
        return (time.perf_counter() - t0) * 1000

    # ---- scene hint -------------------------------------------------------
    def _scene_template(self, img, rule):
        """Cache only exact BGR matches for the small fixed scene controls."""
        import numpy as np
        files = tuple(rule["tpl"])
        threshold = rule.get("th", .85)
        roi = tuple(rule.get("roi", (0, 0, W, H)))
        x, y, w, h = roi
        if w*h > 100000 or img is None:
            return self.match(img, files, [threshold]*len(files), roi)
        if not hasattr(self, "_scene_cache"):
            self._scene_cache = {}
        key = files, threshold, roi
        region = img[y:y+h, x:x+w]
        old = self._scene_cache.get(key)
        if old is not None and np.array_equal(region, old[0]):
            return old[1]
        result = self.match(img, files, [threshold]*len(files), roi)
        self._scene_cache[key] = region.copy(), result
        return result

    def _fixed_controls(self, img):
        icons = self.widgets(img)
        # The caller joins this worker before scene classification. Never
        # open files on the worker or prefetch user-defined large searches.
        loaded = getattr(getattr(self, "nodes", None), "_img", {})
        for rule in getattr(self, "scenes", ()):
            if (rule.get("name") in ("in_battle", "quick_menu", "loading") and rule.get("tpl")
                    and rule.get("roi") and rule["roi"][2]*rule["roi"][3] <= 100000
                    and all(f in loaded for f in rule["tpl"])):
                self._scene_template(img, rule)
        return icons

    def scene(self, img, words):
        blob = "\n".join(w["n"] for w in words)
        if "快捷编队" in blob and _team_transition(words):
            return "rogue_team_transition"
        for rule in self.scenes:
            try:
                if any(norm(t) not in blob for t in rule.get("all", [])):
                    continue
                if any(norm(t) in blob for t in rule.get("none", [])):
                    continue
                if rule.get("any"):
                    if sum(norm(t) in blob for t in rule["any"]) < rule.get("min", 1):
                        continue
                if rule.get("re"):
                    rx = re.compile(rule["re"])
                    hits = sum(1 for w in words if rx.search(w["t"].replace("—", "-").replace(" ", "")))
                    if hits < rule.get("re_min", 1):
                        continue
                if rule.get("tpl"):
                    if not self._scene_template(img, rule):
                        continue
                if rule["name"] in ("rogue_main", "rogue_difficulty", "rogue_squad_pick", "rogue_summary", "home"):
                    # a page that only shows between runs: what scout / mapscan looked at on a floor belongs to the
                    # run that is over (same floor + same layout + the same 作战 around the start would pass for it)
                    self.rogue_cover = None
                    self.rogue_cover_pending = None
                return rule["name"]
            except Exception:
                continue
        fallback = arknav.scene_from_icons(self, img, words)
        if fallback == "home":
            self.rogue_cover = self.rogue_cover_pending = None
        return fallback or "unknown"


# --------------------------------------------------------------------------
# Script runner
# --------------------------------------------------------------------------
ROOMS = ("贸易站", "制造站", "发电站", "宿舍", "加工站", "训练室", "会客室", "办公室", "控制中枢")


def base_ready(words):
    """Base overview with readable room labels (not mid-animation, not zoomed in)."""
    return sum(any(r in w["t"] for w in words) for r in ROOMS) >= 3


def split_script(text):
    cmds, cur, q = [], "", None
    for ch in text:
        if q:
            cur += ch
            if ch == q:
                q = None
        elif ch == '"':
            q = ch
            cur += ch
        elif ch in ";\n":
            cmds.append(cur)
            cur = ""
        else:
            cur += ch
    cmds.append(cur)
    return [c.strip() for c in cmds if c.strip() and not c.strip().startswith("#")]


def tokens(cmd):
    out, cur, q, had = [], "", False, False
    for ch in cmd:
        if ch == '"':
            q = not q
            had = True
        elif ch.isspace() and not q:
            if cur or had:
                out.append(cur)
            cur, had = "", False
        else:
            cur += ch
    if cur or had:
        out.append(cur)
    return out


def parse_roi(s):
    if s in REGIONS:
        return REGIONS[s]
    m = re.fullmatch(r"(\d+),(\d+),(\d+),(\d+)", s)
    if m:
        return tuple(int(v) for v in m.groups())
    return None


class Target:
    """x,y | text | text#2 | text@region | text+dx,dy | /regex/ | :point | @MaaNode | a|b"""

    def __init__(self, spec):
        self.spec = spec
        self.kind, self.roi, self.nth, self.off = "text", None, None, (0, 0)
        s = spec.strip()
        m = re.fullmatch(r"(\d+)\s*,\s*(\d+)", s)
        if m:
            self.kind, self.xy = "xy", (int(m[1]), int(m[2]))
            return
        m = re.fullmatch(r"(.*\S)\s*([+-]\d+),([+-]?\d+)", s)
        if m:
            s, self.off = m[1], (int(m[2]), int(m[3]))
        if s.startswith(":"):
            self.kind, self.name = "point", s[1:]
            return
        if s.startswith("@"):
            self.kind, self.name = "node", s[1:]
            return
        m = re.fullmatch(r"(.+)@(\d+,\d+,\d+,\d+|[a-z]+)", s)
        if m and parse_roi(m[2]):
            s, self.roi = m[1], parse_roi(m[2])
        m = re.fullmatch(r"(.+)#(\d+)", s)
        if m:
            s, self.nth = m[1], int(m[2])
        if len(s) > 2 and s.startswith("/") and s.endswith("/"):
            self.kind, self.regex = "regex", re.compile(s[1:-1])
        else:
            self.alts = [norm(a) for a in s.split("|") if a.strip()]

    def find_words(self, words):
        """All matching (word, cx, cy) in reading order, best match tier first."""
        if self.roi:
            x, y, w, h = self.roi
            words = [d for d in words if x <= d["x"] + d["w"] / 2 <= x + w and y <= d["y"] + d["h"] / 2 <= y + h]
        if self.kind == "regex":
            hits = []
            for d in words:
                m = self.regex.search(d["t"])
                if m:
                    frac = (m.start() + m.end()) / 2 / max(1, len(d["t"]))
                    hits.append((d, int(d["x"] + d["w"] * frac), d["y"] + d["h"] // 2))
            return hits
        for q in self.alts:
            exact = [(d, d["x"] + d["w"] // 2, d["y"] + d["h"] // 2) for d in words if d["n"] == q]
            if exact:
                return exact
            part = []
            for d in words:
                i = d["n"].find(q)
                if i >= 0:
                    frac = (i + len(q) / 2) / max(1, len(d["n"]))
                    part.append((i != 0, d, int(d["x"] + d["w"] * frac), d["y"] + d["h"] // 2))
            if part:
                part.sort(key=lambda p: p[0])
                best = part[0][0]
                return [(d, cx, cy) for flag, d, cx, cy in part if flag == best]
        return []


class Runner:
    def __init__(self, eng):
        self.e = eng
        self.out = []
        self.quiet = False
        self.dumped = False
        self.json = False
        self.last = None         # structured copy of the most recent screen dump
        self.failed = None
        self._single_wait = False
        self._fast_ready = False
        self._leave_prompt = False
        self._closing_move = False
        self._guard = None
        self._dialog_roi = None
        self._intro = False
        self._floor_wait = False
        self._rogue_terminal = False
        self._frame_link = None
        self._read_us = None
        self._frame_meter = False
        self._opening_destination = None
        self._map_destination = None
        self._box_return = None
        self._plain_see = False
        self._prior_info = None

    def say(self, s):
        self.out.append(s)

    def breathe(self, seconds):
        """Sleep with the engine lock released, so other sessions' requests run during long waits."""
        e = self.e
        dry, frozen = e.dry, e.frozen
        try:
            e.lock.release()
        except RuntimeError:
            time.sleep(seconds)
            return
        try:
            time.sleep(seconds)
        finally:
            e.lock.acquire()
            e.dry, e.frozen, e.dirty = dry, frozen, True     # another request may have changed these

    # ---- locating ---------------------------------------------------------
    def _transition_reference(self, previous, cmds):
        """A coordinate gesture needs a before-image, not a second locator.

        Only use the frame just dumped for this one gesture. A label, guard,
        widget, new observation or battle still takes its normal fresh read.
        """
        e = self.e
        if (previous is None or len(cmds) != 3 or cmds[0] != "quiet"
                or not re.fullmatch(r"(?:tap \d+,\d+|(?:drag|swipe) \d+,\d+ \d+,\d+(?: \d+)?)", cmds[1])
                or not re.fullmatch(r"ready [2-8]", cmds[2])
                or e.dry or e.frozen is not None or e.dirty or e.frame is None
                or getattr(e, "dp_clock", None) is not None
                or not 0 <= time.time() - getattr(e, "frame_t", 0) <= .32):
            return False
        import numpy as np
        return np.array_equal(previous[0], e.frame)

    @staticmethod
    def _bind_guard(snapshot, command, following):
        """Bind a visible label to its own tap, never to a duplicate elsewhere.
        Some guards deliberately describe another control (e.g. ticket title
        above the Use button); those keep the normal full-screen check.
        """
        if snapshot is None or not command.startswith(("expect ", "wait ")):
            return None
        xy = re.fullmatch(r"tap (\d+),(\d+)", following)
        if not xy:
            return None
        op, args = command.split(maxsplit=1)
        if op == "wait":
            args = re.sub(r"\s+\d+(?:\.\d+)?$", "", args)
        tg = Target(args)
        if tg.kind != "text" or tg.nth or tg.roi or tg.off != (0, 0) or len(tg.alts) != 1:
            return None
        image, words = snapshot
        tx, ty = int(xy[1]), int(xy[2])
        if args == "确定这么做":
            ty -= 51
        near = [(d, x, y) for d, x, y in tg.find_words(words)
                if abs(tx-x) <= 25 and abs(ty-y) <= 16 and d["s"] >= .8]
        if len(near) != 1:
            return None
        d, x, y = near[0]
        # Include the whole label and some context, and require all its
        # pixels to be unchanged on the *new* capture before bypassing OCR.
        box = (slice(max(0, d["y"]-24), d["y"]+d["h"]+24),
               slice(max(0, d["x"]-48), d["x"]+d["w"]+48))
        return args, x, y, d["t"], box, image[box]

    def probe(self, tg, fresh=True):
        """One attempt. Returns (x, y, desc, n_matches) or None."""
        e = self.e
        if tg.kind == "xy":
            return tg.xy[0], tg.xy[1], f"{tg.xy[0]},{tg.xy[1]}", 1
        if tg.kind == "point":
            if tg.name not in e.points:
                raise Fail(f"unknown point :{tg.name} (see: points)")
            x, y = e.points[tg.name]
            return x + tg.off[0], y + tg.off[1], f":{tg.name}", 1
        if fresh or e.dirty or e.frame is None:
            e.cap()
        if tg.kind == "node":
            hit = e.node_hit(tg.name, e.frame)
            return None if hit is None else (hit[0] + tg.off[0], hit[1] + tg.off[1], hit[2], 1)
        bound = self._guard if self._guard and self._guard[0] == tg.spec else None
        if bound is not None:
            import numpy as np
            _, x, y, label, box, pixels = bound
            if pixels.size and np.array_equal(pixels, e.frame[box]):
                e.stats["guard_reuse"] = e.stats.get("guard_reuse", 0) + 1
                return x, y, label, 1
        words = e.ocr(e.frame, tg.roi) if tg.roi else (e.words if e.words is not None else e.ocr(e.frame))
        hits = tg.find_words(words)
        if bound is not None:
            hits = [h for h in hits if abs(h[1]-bound[1]) <= 16 and abs(h[2]-bound[2]) <= 12]
            if len(hits) != 1:
                return None
        if not hits:
            return None
        idx = (tg.nth or 1) - 1
        if idx >= len(hits):
            return None
        d, cx, cy = hits[idx]
        return cx + tg.off[0], cy + tg.off[1], d["t"], len(hits)

    def is_loading(self):
        """True while the current frame is a loading screen (icon or 'Loading' text)."""
        e = self.e
        if e.frame is None or e.frozen is not None:
            return False
        if e.widget("loading", e.frame):
            return True
        return bool(e.words) and any("loading" in w["n"] or "正在提交反馈" in w["t"] for w in e.words)

    def do_battle(self, op, args):
        """Roguelike battle framework (arkbattle): the stage grid + tile coordinates and the hands to place
        operators / use skills.  What to do is the AI's call; nothing here decides a deployment."""
        import arkbattle
        e = self.e
        try:
            if op == "battlemap":
                if args:
                    name = " ".join(args)
                else:
                    cur = getattr(e, "last_stage" if e.frozen is None else "frozen_stage", None)
                    name = cur[0] if cur else None
                if not name:
                    raise arkbattle.BattleFail("不知道是哪一关: `battlemap 关卡名` 或先 `stage 关卡名`")
                for line in arkbattle.map_lines(name):
                    self.say("# " + line)
                self.dumped = True
                return None
            if op == "cards":
                try:
                    arkbattle._stage_map(e)                  # resets the name cache when the stage changed
                except arkbattle.BattleFail:
                    pass
                frame = e.cap()
                lines = arkbattle.battle_lines(e, frame, arkbattle._hud_number(e, (1199, 494, 80, 44), r"(\d+)"))
                for line in lines or ["部署栏: 没有卡片"]:
                    self.say("# " + line)
                self.dumped = True
                return None
            if op == "battlestate":   # read-only JSON snapshot for touchrec.py; `battlestate save=<file.jpg>` keeps the frame
                frame = e.cap()
                st = arkbattle.battle_state(e, frame, self, fast="fast" in args)   # `battlestate fast`: for tight polling
                save = next((a[5:] for a in args if a.startswith("save=")), None)
                if save:
                    import cv2
                    os.makedirs(os.path.dirname(os.path.abspath(save)), exist_ok=True)
                    cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tofile(save)
                    st["frame"] = save
                ck_ = st.get("clock") or {}
                st["gtimer"] = ck_.get("gtimer")          # the built-in game timer, also as a top-level field
                st["cost_locked"] = bool(ck_.get("locked"))
                self.say("# state " + json.dumps(st, ensure_ascii=False))
                self.dumped = True
                return None
            if op == "clock":   # read-only: battle time from the cost (现在费用 - 开局费用 + 已花费用); `clock reset`, `clock dp0=N`
                import arkclock
                if "reset" in args:
                    setattr(e, arkclock._attr(e), None)
                st = arkbattle.battle_state(e, e.cap(), self)
                ck = arkclock.clock_of(e)
                dp0 = next((a[4:] for a in args if a.startswith("dp0=")), None)
                if ck is not None and dp0 is not None and ck.d0 is not None:
                    ck.T += ck.d0 - float(dp0)           # the battle really started with this much cost
                    ck.d0, ck.late = float(dp0), False
                out = ck.summary(st.get("speed"), st.get("paused")) if ck is not None else None
                if "json" in args:
                    self.say("# clock " + json.dumps(out, ensure_ascii=False))
                elif not out or out.get("dp") is None:
                    self.say("# 费用计时: 没读到费用(不在战斗中?)")
                else:
                    self.say("# " + arkclock.line(out))
                    tml = arkclock.timer_line(out)
                    if tml:
                        self.say("# " + tml)
                    evs = arkclock.event_lines(out, 16)
                    if evs:
                        self.say("# 费用变动: " + " | ".join(evs))
                    tl = st.get("timeline") or []
                    if tl:
                        self.say("# 时间线(按先后; a~b = 发生在这两次读屏之间, 读得越勤区间越窄):")
                        for ln in arkclock.timeline_lines(tl, 60):
                            self.say("#   " + ln)
                self.dumped = True
                return None
            if op == "gtimer":   # read-only, no OCR: the built-in game timer (HUD buttons -> rate -> integration)
                import arkclock
                frame = e.cap()
                ck = arkclock.clock_of(e)
                tm = getattr(ck, "timer", None) if ck is not None else None
                if e.frozen is not None:
                    arkclock.tick(e, frame)               # (live frames are ticked when they are taken)
                ts = arkclock.time_state(frame, tm.paused if tm is not None else False,
                                         tm.recent(arkclock.now(e)) if tm is not None else False)
                out = tm.summary(ck.T) if tm is not None else None
                if "json" in args:
                    self.say("# gtimer " + json.dumps({"timer": out, "now": ts, "clock_t": round(ck.T, 2) if ck is not None else None},
                                                      ensure_ascii=False))
                else:
                    if out is None:
                        self.say("# 内置计时: 还没开始 (先用 battlestate / field / clock / see 读一次战斗画面, 它从费用计时的当前值起步)")
                    else:
                        self.say("# " + arkclock.timer_line({"gtimer": out}))
                    if ts is None:
                        self.say("# 现在的流速: 读不出 (右上角没有暂停 / 倍速按钮: 不在战斗里, 或被特效挡住)")
                    else:
                        self.say(f"# 现在的流速: {ts['state']} (每墙上秒走 {ts['rate']:g} 游戏秒"
                                 + ("" if ts["sure"] else "; 两个按钮都是灰的: 正在拖卡片 / 选朝向, 暂停与否沿用上一次看到的") + ")")
                self.dumped = True
                return None
            if op == "lifegame":   # read-only, no screen needed: the 生命游戏 tree from the game data
                import arkinfo
                for line in arkinfo.lifegame_lines(args):
                    self.say(line)
                self.dumped = True
                return None
            if op == "field":   # read-only: every operator / summon on the field with tile, facing, skill state
                try:
                    arkbattle._stage_map(e)
                except arkbattle.BattleFail:
                    pass
                for line in arkbattle.field_table(arkbattle.battle_state(e, e.cap(), self)):
                    self.say("# " + line)
                self.dumped = True
                return None
            fn = {"deploy": arkbattle.deploy, "pausedeploy": arkbattle.pausedeploy, "skill": arkbattle.skill,
                  "waitclock": arkbattle.waitclock, "pauseat": arkbattle.pauseat, "deployat": arkbattle.deployat,
                  "waitskill": arkbattle.waitskill, "skillat": arkbattle.skillat,
                  "retreat": arkbattle.retreat, "select": arkbattle.select}.get(op)
            if fn:
                return fn(self, args)
            return arkbattle.wait_number(self, args, "cost" if op == "waitcost" else "kill")
        except arkbattle.BattleFail as f:
            raise Fail(str(f))

    @staticmethod
    def _destination_check(words, cmds):
        """A hint for a terminal read, never a target for an input.

        Return the inert artwork rectangle and the OCR markers expected after
        a specific transition. The first marker must be NEW at this location.
        """
        if not cmds or cmds[0] != "quiet" or cmds[-1] not in ("ready 5", "ready 8"):
            return
        tap = re.fullmatch(r"tap (\d+),(\d+)", cmds[-2])
        if not tap:
            return
        tx, ty = map(int, tap.groups())
        points = [(w["t"], w["x"] + w["w"]//2, w["y"] + w["h"]//2)
                  for w in words if w.get("s", 0) >= .8]

        def near(label, x, y):
            return any(t == label and abs(cx-x) <= 10 and abs(cy-y) <= 8 for t,cx,cy in points)

        parts = ((740,647,68,31), "零件箱")
        if (len(cmds) == 4 and cmds[1] in ("expect 确认购买", "expect 确认出售")
                and abs(tx-985) < 10 and abs(ty-492) < 10 and near(cmds[1][7:], tx, ty)):
            # The shopkeeper animates independently of the two rows of goods.
            return (0, 100, 286, 402), (((1138,116,71,37), "购买"), ((992,115,74,38), "售卖"), parts)
        if len(cmds) == 3 and abs(ty-541) < 7 and near("收下", tx, ty):
            leaves = [x for t,x,y in points if t == "直接离开" and abs(y-413) <= 7]
            if len(leaves) != 1 or tx >= leaves[0]:
                return
            if any("招募券" in t and abs(x-tx) < 12 and abs(y-352) < 9 for t,x,y in points):
                return (0, 85, 300, 640), (((1113,655,134,43), "确认招募"), ((930,658,80,39), "放弃"))
            # Exactly one reward disappeared. All names, counts, buttons,
            # roster and HUD remain inside the compared region.
            if any(abs(leaves[0]-x) <= 6 for x in (704, 970, 1232)):
                return (0, 90, 1280, 308), (((leaves[0]-265-55,391,110,44), "直接离开"),
                                            ((113,520,86,43), "收下"), parts)
        story = cmds == ["quiet", "tap 640,600", "ready 8"]
        if (story and near("成功通过", 172, 550) and near("指挥等级", 389, 18)
                and not any(t in ("收下", "直接离开", "确定这么做？") for t,_,_ in points)):
            # Check arrival at the reward list only. No card is selected
            # here, and even the first button requires the normal next read.
            return (0, 90, 1280, 308), (((113,520,86,43), "收下"), ((350,5,81,29), "指挥等级"), parts)
        confirmed = (len(cmds) == 4 and cmds[1] == "wait 确定这么做 2" and 1180 <= tx <= 1206
                     and any(near(t, tx, ty-51) for t in ("确定这么做？", "确定这么做?")))
        if story or confirmed:
            # The encounter title shifts 169 px when the choices slide
            # into view, and back again when the result replaces them.
            names = [(t,x,y) for t,x,y in points if re.fullmatch(r"[\u4e00-\u9fff]{2,7}", t)
                     and 448 <= y <= 523 and abs(x - (311 if story else 142) - 14*len(t)) < 10]
            if len(names) == 1:
                title, x, y = names[0]
                x += -169 if story else 169
                w = 14 * len(title) + 9
                # Choices have a visible HUD. Result prose has no HUD.
                markers = (((x-w,y-21,2*w,43), title), ((170,4,91,28), "目标生命值" if story else ""))
                return (0, 88, 740, 423), markers + ((parts,) if story else ())

    @staticmethod
    def _destination_still(anchor, frame, artwork, *, parts=False):
        """Compare every pixel outside the illustration, including dim prices."""
        import cv2
        if anchor.shape != (720, 1280, 3) or frame.shape != anchor.shape:
            return False
        x1, y1, x2, y2 = artwork
        delta = cv2.absdiff(anchor, frame)
        delta[y1:y2, x1:x2] = 0
        if parts:
            # Only for the layout with a verified case title to its right.
            # Both the total estimate and the capacity remain in the check.
            delta[644:715, 605:742] = 0
        return cv2.minMaxLoc(delta.reshape(720, -1))[1] <= 5

    def _destination_visible(self, frame, markers):
        try:
            roi, title = markers[0]
            return (all(self._preview_line(frame, box, (label,)) == label for box, label in markers)
                    and (title != "收下" or any(
                        self._preview_line(frame, (x-55,391,110,44), ("直接离开",)) == "直接离开"
                        for x in (970,704,440,1232)))
                    and self.e.ocr_line(self.e.pre_tap, roi).strip() != title)
        except Exception:
            return False

    def _preview_line(self, frame, roi, expected):
        """For ending a wait only. A hint cannot satisfy a tap guard or skip the next observation."""
        e = self.e
        fast = getattr(e, "fast_ocr", None)
        if (fast is not None and all(expected) and getattr(e, "dp_clock", None) is None
                and not getattr(e, "_hints_disabled", False)):
            x, y, w, h = roi
            if 0 <= x < x+w <= W and 0 <= y < y+h <= H:
                try:
                    text = fast.label_hint(frame[y:y+h, x:x+w], expected)
                    if text in expected:
                        e.stats["label_hints"] = e.stats.get("label_hints", 0) + 1
                        return text
                except Exception:
                    e._hints_disabled = True
        return e.ocr_line(frame, roi).strip()

    @staticmethod
    def _scroll_target(words, cmds):
        """Only plain, terminal list drags. Keep named guards and confirmations separate."""
        if len(cmds) != 3 or cmds[0] != "quiet" or cmds[-1] != "ready 2":
            return None
        labels = {w["t"] for w in words if w.get("s", 0) >= .84}
        if (cmds[1] in ("swipe 1060,550 1060,300", "swipe 1060,300 1060,550")
                and {"选择移动方式", "直接耗尽", "指挥等级"} <= labels
                and not labels.intersection(("出发前往", "直接离开", "确定这么做？", "确认招募"))):
            return "movement"
        if cmds[1] in ("drag 1100,380 500,380", "drag 500,380 1100,380"):
            if {"确认招募", "放弃"} <= labels and not labels.intersection(("直接离开", "收下", "确定这么做？")):
                if "把券存下来" in labels and "选择助战" not in labels:
                    return "stored"
                if "选择助战" in labels and "把券存下来" not in labels:
                    return "operators"
        if (not {"目标生命值", "指挥等级", "零件箱"} <= labels
                or labels.intersection(("确认购买", "确认出售", "确定这么做？", "确定这么做?", "确认招募", "直接离开"))
                or not any(w["t"] == "零件箱" and w.get("s", 0) >= .84
                           and 742 <= w["x"] <= 752 and 648 <= w["y"] <= 658 for w in words)):
            return None
        if cmds[1] in ("swipe 800,520 800,300", "swipe 800,300 800,520") and {"购买", "售卖"} <= labels:
            return "goods"
        if cmds[1] in ("swipe 1040,500 1040,250", "swipe 1040,250 1040,500"):
            titles = [d for d in words if d["t"] in labels and 138 <= d["x"] <= 166
                      and 448 <= d["y"] + d["h"]//2 <= 523 and re.fullmatch(r"[\u4e00-\u9fff]{2,7}", d["t"])]
            if len(titles) == 1 and not labels.intersection(("选择移动方式", "购买", "行动力")):
                return "options"
        return None

    def _list_visible(self, frame, destination):
        # This is a terminal read hint. The next full observation supplies the
        # names, costs and actions. A bright but unrelated popup is not enough.
        checks = {
            "movement": (((891,36,194,44), "选择移动方式"), ((1145,116,105,43), "直接耗尽")),
            "operators": (((1070,9,88,42), "选择助战"),),
            "stored": (((1041,6,102,27), "把券存下来"), ((1113,655,134,43), "确认招募")),
            "tickets": (((584,10,126,45), "初始招募"),),
            "squads": (((600,9,146,46), "选择分队"),),
            "goods": (((1138,116,71,37), "购买"), ((992,115,74,38), "售卖"),
                      ((740,647,68,31), "零件箱")),
            "options": (((170,4,91,28), "目标生命值"), ((350,5,81,29), "指挥等级"),
                        ((740,647,68,31), "零件箱")),
        }
        if destination in ("goods", "options", "stored", "movement"):
            import cv2
            before = self.e.pre_tap
            if before is None or before.shape != frame.shape:
                return False
            x = {"goods": 405, "options": 824, "stored": 355, "movement": 877}[destination]
            delta = cv2.absdiff(before[85:625,x:], frame[85:625,x:])
            still = cv2.inRange(delta, (0,0,0), (14,14,14))
            if cv2.countNonZero(still) >= .97 * still.size:
                return False
        return all(self._preview_line(frame, box, (text,)) == text for box, text in checks[destination])

    @staticmethod
    def _map_target(previous, cmds):
        """Only terminal camera changes. Never shorten a travel or confirmation script."""
        if len(cmds) != 3 or cmds[0] != "quiet" or cmds[2] != "ready 3":
            return None
        tap = re.fullmatch(r"tap (\d+),(\d+)", cmds[1])
        if not tap:
            return None
        screen, words = previous[:2]
        labels = {w["t"] for w in words if w.get("s", 0) >= .84}
        if (not {"指挥等级", "零件箱"} <= labels
                or labels.intersection(("确定这么做？", "确认购买", "确认招募", "确认出售",
                                        "直接离开", "收下", "出发前往", "正在提交反馈"))):
            return None
        import arkinfo
        if cmds[1] == "tap 40,420":
            if "选择移动方式" in labels or (arkinfo.map_controls(screen) == "node"
                    and any(t.endswith("前往") for t in labels)):
                return "map"
        elif "行动力" in labels and arkinfo.map_controls(screen) == "map":
            x,y = map(int, tap.groups())
            if (x,y) == (55,573):
                return "map"
            if 90 <= x <= 1090 and 99 <= y <= 599:
                return "node"
        return None

    @staticmethod
    def _map_text_still(a, b, target):
        """Hold the top bar, prices, button strokes and box counters still."""
        import cv2
        for box in ((slice(4,60),slice(150,475)), (slice(21,50),slice(916,1256)),
                    (slice(646,715),slice(743,1256))):
            if cv2.minMaxLoc(cv2.absdiff(a[box], b[box]).reshape(-1))[1] > 5:
                return False
        if target == "node":
            old, new = a[534:576,1050:1264], b[534:576,1050:1264]
            # Only the bright cost and destination glyphs are stationary.
            ink = cv2.inRange(cv2.max(old, new), (180,)*3, (255,)*3)
            if cv2.minMaxLoc(cv2.cvtColor(cv2.absdiff(old,new),cv2.COLOR_BGR2GRAY), mask=ink)[1] > 5:
                return False
        return True

    def wait_ready(self, max_s=8.0, change_wait=3.0, stable=0.4):
        """After a tap that opens another page, wait until that page is really there — instead of a fixed `sleep`.
        1) the screen must differ from the frame before the tap by more than a button highlight (in the roguelike a
           tap is often answered only after a server round trip: 正在提交反馈至神经…); if nothing changes within
           `change_wait` s the tap opened nothing and we stop waiting;
        2) then it must stay still for `stable` s and not be a transition: a black frame, the loading icon, or the
           正在提交反馈 toast.  Returns (ms, reason)."""
        import numpy as np
        e = self.e
        if e.frozen is not None or e.dry:
            e.dirty = True
            return 0.0, "offline"
        small = lambda f: f[::8, ::8, 1].astype(np.int16)
        ref = getattr(e, "pre_tap", None)
        ref = small(ref) if ref is not None else None
        t0 = time.perf_counter()
        opening = e.cap()
        prev = small(opening)
        opening_seen = time.perf_counter()
        capture_seconds = opening_seen - t0
        changed, quiet, busy_since, why = ref is None, None, None, "timeout"
        still_frame, samples = None, 0
        inspect_ui = self._rogue_terminal and ref is not None and stable == .4
        plateau, plateau_time, plateau_samples = None, None, 0
        # A slow first capture can already show the destination. Count it
        # only as the first of three full checks, never as a ready signal.
        if (inspect_ui and capture_seconds >= .15 and prev.mean() >= 25 and prev.std() >= 24
                and (np.abs(prev - ref) > 14).mean() >= .07):
            plateau, plateau_time, plateau_samples = opening.copy(), opening_seen, 1
        del opening
        fast = self._fast_ready and ref is not None and stable == 0.4
        # The shop's confirmation replaces a small button in place. Even a
        # perfect match changes less than 3.5% of the screen. Require the new
        # MAA marker twice, at the same position, before counting it as change.
        probe_leave = self._leave_prompt and ref is not None
        if probe_leave:
            probe_leave = e.node_hit("肉鸽离开确认", e.pre_tap) is None
        last_leave = None
        intro = self._intro and ref is not None and not e.widget("skip", e.pre_tap)
        last_skip = None
        destination = self._opening_destination if inspect_ui and getattr(e, "dp_clock", None) is None else None
        check = getattr(self, "_destination", None) if inspect_ui and getattr(e, "dp_clock", None) is None else None
        has_parts = bool(check and ((740,647,68,31), "零件箱") in check[1])
        anchor, anchor_samples = None, 0
        list_anchor = None
        list_samples = 0
        camera = self._map_destination if inspect_ui and getattr(e, "dp_clock", None) is None else None
        # A small moving marker or a blanked AP number can still leave a
        # globally quiet image. Do not let the generic short wait bypass
        # the camera proof. A failed probe keeps the regular settling time.
        camera_wait = bool(camera)
        cam_key, cam_reads = None, 0
        while True:
            # Include capture time in the polling interval when the emulator
            # is busy. Still yield the controller between every two frames.
            delay = max(.015, min(.05, .065 - capture_seconds)) if inspect_ui else .05
            self.breathe(delay)
            capture_start = time.perf_counter()
            f = e.cap()
            cur, now = small(f), time.perf_counter()
            capture_seconds = now - capture_start
            if not changed and (np.abs(cur - ref) > 14).mean() > 0.035:
                changed = True
            # The recruitment cinematic moves continuously. Two independent
            # observations of its newly appeared control and OCR are enough
            # to end the wait. Only the next decision may press it.
            if intro and changed and now - t0 >= .24:
                skip = e.widget("skip", f)
                if (skip and last_skip and skip[:2] == last_skip[:2]
                        and 1190 <= skip[0] <= 1255 and 26 <= skip[1] <= 65
                        and not e.widget("loading", f)):
                    text = norm(e.ocr_line(f, (1175, 25, 101, 46)))
                    if (text == "skip" and not re.search("提交|反馈", e.ocr_line(f, (700, 646, 300, 34)))):
                        why = "ready"
                        break
                last_skip = skip
            if probe_leave and not changed and now - t0 >= .12:
                here = e.node_hit("肉鸽离开确认", f)
                if here and last_leave and here[:2] == last_leave[:2]:
                    changed, quiet = True, now
                last_leave = here
            moving = (np.abs(cur - prev) > 14).mean() > 0.012
            prev = cur
            quiet = None if moving else (quiet or now)
            busy_since = (busy_since or now) if (moving and changed) else None
            # Only a terminal refresh may take the shorter path. Compare all
            # channels to the start of the plateau so slow fades and small
            # changes in a price or a button cannot slip through.
            early = False
            if camera and changed and now-t0 >= .15:
                # Check actual camera position on each frame. The underlying
                # map is animated and cannot satisfy a whole-screen pixel test.
                try:
                    import arkinfo
                    if moving or cur.mean() < 25 or cur.std() < 24:
                        cam_key = None
                    else:
                        key = arkinfo.map_wait_key(e, f, camera, cam_key)
                        if key is None:
                            cam_key = None
                        elif cam_key is None or not self._map_text_still(cam_anchor, f, camera):
                            cam_key, cam_anchor, cam_since, cam_reads = key, f.copy(), now, 1
                        else:
                            cam_reads += 1
                            if cam_reads >= 3 and now-cam_since >= .14 and now-t0 >= .32:
                                early = (self._preview_line(f,(1122,77,64,31),("行动力",)) == "行动力"
                                         and (camera == "map" or self._preview_line(
                                             f,(1135,535,121,40),("步行前往","加工品前往","出发前往"))
                                             in ("步行前往","加工品前往","出发前往")))
                                camera = None
                except Exception:
                    camera = None
                if now-t0 > 1.25:
                    camera = None
            if destination and changed and now-t0 >= .14:
                # The recruiting background keeps shimmering. Compare all
                # card rows, prices and buttons against one anchor instead
                # of restarting the timer on every background movement.
                if list_anchor is None or not self._opening_still(list_anchor, f, destination):
                    list_anchor, list_time, list_samples = f.copy(), now, 1
                else:
                    list_samples += 1
                    if list_samples >= 3 and now-list_time >= .14 and now-t0 >= .32:
                        try:
                            early = self._list_visible(f, destination)
                        except Exception:
                            early = False
                        destination = None
                        if early:
                            quiet = now
            if fast and changed and not camera_wait:
                if moving:
                    still_frame, samples = None, 0
                elif still_frame is None:
                    still_frame, samples = f.copy(), 1
                else:
                    samples += 1
                    if (samples >= 3 and .18 <= now - quiet < stable and now - t0 >= .28
                            and cur.mean() >= 25 and cur.std() >= 24
                            and (np.abs(cur - ref) > 14).mean() >= .07):
                        import cv2
                        delta = cv2.absdiff(f, still_frame)
                        still = cv2.inRange(delta, (0, 0, 0), (5, 5, 5))
                        early = early or cv2.countNonZero(still) == still.size
            # A terminal read can start earlier on an animated background.
            # Verify the whole plateau, never just a pair of sampled frames.
            if inspect_ui and not camera_wait and not early and changed and now - t0 >= .15:
                if (moving or cur.mean() < 25 or cur.std() < 24 or (np.abs(cur-ref) > 14).mean() < .07):
                    plateau, plateau_samples = None, 0
                elif plateau is None or not self._stable_controls(plateau, f):
                    plateau, plateau_time, plateau_samples = f.copy(), now, 1
                else:
                    plateau_samples += 1
                    if plateau_samples >= 3 and now - plateau_time >= .16 and now - t0 >= .32:
                        early = True
            # On these known pages an animated illustration can continually
            # invalidate a whole-screen plateau. Keep the original timing
            # checks and require a new, matching destination control as well.
            if check and changed and not early and now-t0 >= .15:
                if cur.mean() < 25 or cur.std() < 24 or (np.abs(cur-ref) > 14).mean() < .07:
                    anchor, anchor_samples = None, 0
                elif anchor is None or not self._destination_still(anchor, f, check[0], parts=has_parts):
                    anchor, anchor_time, anchor_samples = f.copy(), now, 1
                else:
                    anchor_samples += 1
                    if anchor_samples >= 3 and now-anchor_time >= .16 and now-t0 >= .32:
                        if not e.widget("loading", f) and self._destination_visible(f, check[1]):
                            early, quiet = True, now
                        check = None
            if not changed and now - t0 >= change_wait:
                why = "no change"
                break
            if busy_since and now - busy_since >= 3.0 and cur.mean() >= 15 and not e.widget("loading", f):
                why = "animated"                         # a page that never stands still (battle, live background)
                break
            if changed and quiet is not None and (early or now - quiet >= stable):
                busy = cur.mean() < 15 or bool(e.widget("loading", f))
                if not busy and self._closing_move and now - t0 < min(1.85,max_s):
                    # The movement banner can hold still while masking AP.
                    # Poll just the glyph until it reappears, then perform
                    # the usual sync check. No AP is inferred or passed on.
                    import arkinfo
                    if not arkinfo.ap_read(f):
                        continue
                if not busy:
                    try:                                 # the server-sync toast sits at the bottom right
                        notice = e.ocr_line(f, (700, 646, 300, 34))
                        busy = "提交" in notice or "反馈" in notice
                    except Exception:
                        busy = early
                if not busy:
                    why = "ready"
                    break
                quiet = None
                inspect_ui = False
                camera = None
                destination = None
                check = None
                still_frame, samples, fast = None, 0, False
            if now - t0 >= max_s:
                break
        # Pass a settled terminal capture to one immediately following
        # read-only observation. Never feed an animation or a timeout to it.
        e.dirty = True
        if (self._frame_link and self._rogue_terminal and why == "ready" and not self._intro
                and getattr(e, "dp_clock", None) is None and e.frame is f
                and getattr(e, "frame_t", None) is not None):
            e._settled_ui = (self._frame_link, f, e.frame_t)
            e.dirty = False
        return (time.perf_counter() - t0) * 1000, why

    @staticmethod
    def _opening_still(before, after, destination):
        """Require unchanged text, highlights and card geometry at native scale."""
        import cv2
        if before.shape != (720,1280,3) or before.shape != after.shape:
            return False
        if destination == "movement":
            # Ignore the background map only. Check the whole drawer,
            # including AP, remaining uses, selected mode and partial rows.
            delta = cv2.absdiff(before[:,866:], after[:,866:])
            return cv2.minMaxLoc(delta.reshape(720, -1))[1] <= 5
        if destination in ("options", "goods"):
            # Compare all prices, stock, options, descriptions and HUD
            # numbers, excluding only the illustration and rotating case.
            delta = cv2.absdiff(before, after)
            if destination == "options":
                delta[88:423, :740] = 0
            else:
                delta[100:402, :272] = 0
            delta[644:715, 605:742] = 0
            return cv2.minMaxLoc(delta.reshape(720, -1))[1] <= 5
        if destination == "squads":
            # All four names, descriptions, and confirm area. Animated
            # emblems above this band can move long after scrolling stops.
            a, b = before[396:629], after[396:629]
        elif destination == "stored":
            # The in-run page shows an animated component case at the
            # bottom. Compare every row (including partial left cards),
            # the hope bar, saved ticket counter and both decision buttons.
            a, b = before[:,355:], after[:,355:]
            if cv2.minMaxLoc(cv2.absdiff(a[638:, 482:], b[638:, 482:]).reshape(82,-1))[1] > 5:
                return False
            a, b = a[:638], b[:638]
        else:
            x = 425 if destination == "operators" else 184
            a, b = before[:710,x:], after[:710,x:]
        # Include fading-out and fading-in strokes. A single price digit
        # changing is enough to restart the stability window.
        bright = cv2.inRange(cv2.max(a,b), (152,152,152), (255,255,255))
        if cv2.countNonZero(bright) < 1600:
            return False
        diff = cv2.absdiff(a,b)
        fixed = cv2.inRange(diff,(0,0,0),(7,7,7))
        if cv2.countNonZero(cv2.bitwise_and(cv2.dilate(bright,None), cv2.bitwise_not(fixed))):
            return False
        return cv2.countNonZero(cv2.inRange(diff,(0,0,0),(23,23,23))) >= .999 * fixed.size

    @staticmethod
    def _stable_controls(before, after):
        """Do not let a small moving number or button slip through a sampled-frame comparison."""
        import cv2
        if before.shape != (720, 1280, 3) or after.shape != before.shape:
            return False
        delta = cv2.absdiff(before, after)
        if cv2.minMaxLoc(delta.reshape(720, -1))[1] > 22:
            return False
        bright = cv2.inRange(after, (146, 146, 146), (255, 255, 255))
        if cv2.countNonZero(bright) < 1800:
            return False
        ink = cv2.dilate(bright, None)
        same = cv2.inRange(delta, (0, 0, 0), (5, 5, 5))
        return cv2.countNonZero(cv2.bitwise_and(ink, cv2.bitwise_not(same))) == 0

    def steady(self, tg, hit, max_s=1.6):
        """Require the named control on a second frame, even after a slow OCR."""
        import numpy as np
        e = self.e
        if e.frozen is not None or tg.kind in ("xy", "point"):
            return hit
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < max_s:
            # Offsets describe the tap, not the label whose motion we track.
            x, y = hit[0] - tg.off[0], hit[1] - tg.off[1]
            box = (slice(max(0, y - 14), y + 14), slice(max(0, x - 45), x + 45))
            before = e.frame[box].astype(np.int16)
            tick = getattr(e, "_capture_tick", None)
            age = (time.perf_counter() - tick[1] if tick and tick[0] == id(e.frame)
                   and not e.dirty and getattr(e, "dp_clock", None) is None else 0.)
            if age < .07:
                time.sleep(.07 - max(0., age))
            e.cap()
            delta = np.abs(before - e.frame[box].astype(np.int16))
            # A small disappearing glyph can leave the mean almost unchanged.
            if delta.size and delta.max() <= 22 and delta.mean() < 5:
                return hit
            moved = self.probe(tg, fresh=False)
            if moved is None:
                # Never use stale coordinates after a page transition.
                remaining = max_s - (time.perf_counter() - t0)
                if remaining <= 0:
                    return None
                moved = self.locate(tg, min(.9, remaining))
                if moved is None:
                    return None
            elif moved[:3] == hit[:3]:
                return moved  # re-read at the same spot on the latest frame
            hit = moved
        return None

    @staticmethod
    def _button_interval(start, now, deadline):
        """80 ms between probe starts, including the screenshot and recognition."""
        time.sleep(min(max(0., deadline - now), max(.012, .08 - (now - start))))

    def locate(self, tg, timeout=None):
        timeout = self.e.cfg["find_timeout"] if timeout is None else timeout
        t0 = time.perf_counter()
        deadline, hard = t0 + timeout, t0 + timeout + 25
        first = True
        while True:
            sample = time.perf_counter()
            hit = self.probe(tg, fresh=not first or self.e.dirty)
            first = False
            now = time.perf_counter()
            if hit:
                return hit
            if now >= deadline and not (timeout >= 1 and now < hard and self.is_loading()):
                return None
            self._button_interval(sample, now, hard if now >= deadline else deadline)

    # ---- output -----------------------------------------------------------
    def _read_dump_frame(self, tm):
        """Overlap OpenCV widget matching with full OCR on the very same frame.

        Capture, MAA and controller access stay on the caller. Never prefetch
        another frame. Join even on failure before the engine can be reused.
        """
        e = self.e
        start = time.perf_counter()
        img = e.frame
        pending = (isinstance(e, Engine) and (getattr(e, "fast_ocr", None) is not None
                                             or getattr(e, "tasker", None) is not None)
                   and not e.dirty and e.words is None and getattr(e, "dp_clock", None) is None
                   and all(f in e._gray_tpl for files, _, _ in WIDGETS.values() for f in files))
        icons = None
        if pending:
            from concurrent.futures import ThreadPoolExecutor
            try:
                if not hasattr(e, "_controls_pool"):
                    e._controls_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ui-icons")
                future = e._controls_pool.submit(e._fixed_controls, img)
            except RuntimeError:  # thread unavailable, keep the original serial read
                future = None
            try:
                frame, words = e.screen()
                ocr_done = time.perf_counter()
            finally:
                if future is not None:
                    try:
                        icons = future.result()
                    except Exception as exc:
                        log("concurrent icon read failed, reading on the caller:", exc)
            if frame is not img or e.frame is not img:
                icons = None
        else:
            _, words = e.screen()
            ocr_done = time.perf_counter()
        tm["ocr"] = ocr_done - start
        # Record only time over and above OCR, not both threads' CPU time.
        tm["widgets"] = time.perf_counter() - ocr_done
        return words, icons

    @staticmethod
    def _static_details(scene, lines):
        """Only self-contained menus. Exclude map, battle and learning pages."""
        if scene not in ("rogue_run","rogue_recruit") or not lines:
            return False
        if any(any(tag in s for tag in ("⚠","遮挡","正在提交","出错","没读出","没有读到",
                                        "希望=?","可招募: 直接离开","右上提示:",
                                        "地图网格:","失与得·交换页","info parser error","arkinfo unavailable"))
               for s in lines):
            return False
        return any(s.startswith(("商店=","购买确认弹窗:","出售确认弹窗:","不期而遇事件=",
                                 "卡片说明:","战利品:","2选1(","招募卡星级(")) for s in lines)

    def _menu_details(self, e, words, scene, widgets, parse):
        """Reuse one interpretation only after a new byte-identical read.

        Engine.ocr sets _exact_ocr only on full equality with its detached
        screenshot. Partial OCR and annotation changes do not qualify. Even
        a hit still runs normal page validation and input guards.
        """
        prior, self._prior_info = self._prior_info, None
        memo = getattr(e, "_ocr_memo", None)
        eligible = (self._plain_see and memo is not None and not e.dirty and e.words is words
                    and not e.dry and e.frozen is None and getattr(e, "dp_clock", None) is None
                    and scene in ("rogue_run","rogue_recruit")
                    and (not widgets or (len(widgets)==1 and widgets[0].startswith("back@")))
                    and words == memo[1])
        if (eligible and prior is not None and prior[0] is memo and prior[1] == scene
                and getattr(e, "_exact_ocr", None) is memo and tuple(widgets) == prior[3]):
            e.stats["menu_recheck"] = e.stats.get("menu_recheck",0) + 1
            return list(prior[2])
        result = parse(e, e.frame, words, scene)
        if (eligible and getattr(e, "_ocr_memo", None) is memo and words == memo[1]
                and self._static_details(scene, result)):
            e._menu_recheck = (memo, scene, tuple(result), tuple(widgets))
        return result

    def dump(self, roi=None):
        e = self.e
        capture = time.perf_counter()
        if e.dirty or e.frame is None:
            e.cap()
        tm = {"grab": time.perf_counter()-capture}
        if roi:
            words, head = e.ocr(e.frame, roi), f"# region {','.join(map(str, roi))}"
        else:
            e._prepared_map = None
            if isinstance(e, Engine) and getattr(e, "fast_ocr", None) is not None and e.words is None:
                try:
                    import arkinfo
                    e._prepared_map = arkinfo.prepare_map_pass(e, e.frame)
                except Exception:
                    pass  # This optional head start is never needed for correctness.
            words, wd = self._read_dump_frame(tm)
            t_ = time.perf_counter()
            sc = e.scene(e.frame, words)
            tm["scene"] = time.perf_counter() - t_
            t_ = time.perf_counter()
            head = f"# scene={sc}"
            if wd is None:
                wd = e.widgets(e.frame)
            if sc == "terminal":
                icons = {item.split("@", 1)[0]: True for item in wd}
                hit = arknav.tab_icon(e, e.frame, words, icons)
                if hit:
                    wd.append(f"explore_tab@{hit[0]},{hit[1]}")
            tm["widgets"] += time.perf_counter() - t_
            t_ = time.perf_counter()
            if wd:
                head += " widgets: " + " ".join(wd)
            try:
                import arkinfo
                e._ui_digits = isinstance(e, Engine) and e._allow_ui_digits(sc)
                try:
                    extra = self._menu_details(e, words, sc, wd, arkinfo.info)
                finally:
                    e._ui_digits = False
                    if e._prepared_map is not None:
                        e._prepared_map[3].cancel()
                        e._prepared_map = None
            except Exception as ex:
                extra = [f"(arkinfo unavailable: {ex})"]
            tm["info"] = time.perf_counter() - t_
            e.last_timing = tm
        rows, row, last = [], [], None
        for d in words[:260]:
            cy = d["y"] + d["h"] // 2
            if last is not None and cy - last > 13:
                rows.append(row)
                row = []
            if not row:
                last = cy
            row.append(d)
        if row:
            rows.append(row)
        self.say(f"{head} texts={len(words)}")
        self.last = {"scene": None if roi else sc, "widgets": [] if roi else wd, "info": [] if roi else extra,
                     "texts": [{"t": d["t"], "x": d["x"] + d["w"] // 2, "y": d["y"] + d["h"] // 2, "s": round(d["s"], 2)} for d in words]}
        if not roi:
            for line in extra:
                self.say("# info: " + line)
            self._atlas_scene = sc
            e._floor_splash = bool(sc == "unknown" and not wd and len(extra) == 1
                                   and extra[0].startswith("进入新层:") and "wait 行动力 15" in extra[0])
            e._recruit_splash = bool(sc == "unknown" and not wd and len(extra) == 1
                                     and extra[0].startswith(("干员登场动画:", "干员招募展示页(")))
            if sc in TIP_SCENES and sc not in e.tipped and e.frozen is None:
                e.tipped.add(sc)
                doc = "roguelike.md" if sc.startswith("rogue") else "operator-growth.md"
                self.say(f"# tip: 这类界面的别名与一次调用写法见 references/{doc}")
        for r in rows:
            r.sort(key=lambda d: d["x"])
            self.say("  ".join(f"{d['t']}{'?' if d['s'] < 0.8 else ''}@{d['x'] + d['w'] // 2},{d['y'] + d['h'] // 2}" for d in r))
        if not roi:
            t_ = time.perf_counter()
            self.atlas(self._atlas_scene, words, len(rows) + 3)
            e.last_timing["atlas"] = time.perf_counter() - t_
            if self._frame_meter:
                self._read_us = ",".join(str(round(tm[k]*1e6)) for k in
                                         ("grab","ocr","info","widgets","scene","atlas"))
            event_result = (self._atlas_scene == "unknown"
                            and any(line.startswith("事件引子/结果页:") for line in extra))
            if ((self._atlas_scene.startswith("rogue") or event_result) and not e.dry and e.frozen is None
                    and e.words is words and not e.dirty):
                e._previous_ui = (e.frame.copy(), [d.copy() for d in words])
        self.dumped = True

    def atlas(self, scene, words, nlines):
        """Keep one sample (jpg + text dump) per distinct live screen under ~/.arkfast/atlas."""
        e = self.e
        if e.frozen is not None or scene in ("in_battle", "battle_paused", "battle_menu", "loading", "stage_loading"):
            return
        try:
            import hashlib
            keys = sorted({k for k in (re.sub(r"[^\u4e00-\u9fff]+", "", w["t"]) for w in words if w["s"] >= 0.9) if len(k) >= 2})[:40]
            if len(keys) < 3:
                return
            sig = hashlib.md5((scene + "|" + "|".join(keys)).encode("utf-8")).hexdigest()[:10]
            d = HOME / "atlas"
            # The image archive is for diagnostics only. A descriptor hit never
            # substitutes for OCR or a capture in the live decision pipeline.
            writer = getattr(e, "_atlas_writer", None)
            if writer is not None:
                # Only the engine thread publishes completed indices. Keep a slow
                # drive from blocking input or retaining an unbounded frame queue.
                pending = vars(e).setdefault("_atlas_pending", {})
                while pending:
                    key, job = next(iter(pending.items()))
                    if not job.done():
                        break
                    del pending[key]
                    result = job.result()
                    if result is not None:
                        e._atlas_files = result
                if (d, sig) in pending or len(pending) >= 3:
                    return
            known = getattr(e, "_atlas_files", {})
            existing = known.get(sig)
            if existing is not None and existing.parent == d and existing.is_file():
                return
            stem = d / f"{time.strftime('%m%d_%H%M%S')}_{scene}_{sig}"
            lines = "\n".join(self.out[-nlines:])
            if writer is not None:
                # Controller buffers and the command output may be reused immediately.
                pending[d, sig] = writer.submit(self._save_sample, stem, sig, e.frame.copy(), lines)
            elif (result := self._save_sample(stem, sig, e.frame, lines)) is not None:
                e._atlas_files = result
        except Exception as ex:
            log("atlas error", ex)

    @staticmethod
    def _save_sample(stem, sig, frame, lines):
        try:
            import cv2
            d = stem.parent
            d.mkdir(parents=True, exist_ok=True)
            # One enumeration, even when adding a new screen after a transition.
            with os.scandir(d) as entries:
                names = [p.name for p in entries if p.name.lower().endswith(".jpg") and p.is_file()]
            known = {name[-14:-4]: d / name for name in names if name[-15:-14] == "_"}
            if sig in known:
                return known
            ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
            if not ok:
                return None
            for name in sorted(names)[:-500]:
                old = d / name
                old.unlink(missing_ok=True)
                old.with_suffix(".txt").unlink(missing_ok=True)
                known.pop(name[-14:-4], None)
            stem.with_suffix(".jpg").write_bytes(buf.tobytes())
            stem.with_suffix(".txt").write_text(lines, encoding="utf-8")
            known[sig] = stem.with_suffix(".jpg")
            return known
        except Exception as ex:
            log("atlas error", ex)

    def shot(self, roi=None):
        import cv2
        e = self.e
        if e.dirty or e.frame is None:
            e.cap()
        img = e.frame
        if roi:
            x, y, w, h = roi
            img = img[y:y + h, x:x + w]
        d = HOME / "shots"
        d.mkdir(parents=True, exist_ok=True)
        old = sorted(d.glob("*.jpg"), key=lambda p: p.stat().st_mtime)   # by age: name order kept map_* forever
        for p in old[:-40]:
            p.unlink(missing_ok=True)
        path = d / f"{time.strftime('%H%M%S')}_{int(time.time() * 1000) % 1000:03d}.jpg"
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 82])
        path.write_bytes(buf.tobytes())
        off = f" (crop origin {roi[0]},{roi[1]}: add it to image coords)" if roi else " (1280x720, image coords = tap coords)"
        self.say(f"shot {path.as_posix()}{off}")

    # ---- commands ---------------------------------------------------------
    def do_tap(self, args, optional=False):
        times, wait = 1, True
        rest = []
        for a in args:
            if re.fullmatch(r"\*\d+", a):
                times = int(a[1:])
            elif a == "nowait":
                wait = False
            else:
                rest.append(a)
        if not rest:
            raise Fail("tap needs a target")
        tg = Target(" ".join(rest))
        hit = self.locate(tg, 0.5 if optional else None)
        sought = ""
        if hit is None and not optional and tg.kind in ("text", "regex") and self.e.frozen is None:
            frame, words = self.e.screen()
            dirs = LIST_SCENES.get(self.e.scene(frame, words))
            if dirs:                           # list screens: the target may simply be off-page
                hit, swipes = self._seek(tg, dirs, 8)
                sought = f" (auto-seek: {swipes} swipes)"
                if hit is None:
                    raise Fail(f"target not found: {tg.spec} (also scrolled the list {swipes} swipes {'/'.join(dirs)}; check class filter / spelling)")
        if hit is None:
            if optional:
                return f"skip (no {tg.spec})"
            raise Fail(f"target not found: {tg.spec}")
        hit = self.steady(tg, hit)
        if hit is None:
            if optional:
                return f"skip (unstable {tg.spec})"
            raise Fail(f"target moved or disappeared: {tg.spec}")
        x, y, desc, n = hit
        for i in range(times):
            self.e.tap(x, y)
            if i < times - 1:
                time.sleep(0.12)
        ms = self.e.settle() if wait else 0
        extra = f" ({n} matches, used #{tg.nth or 1})" if n > 1 else ""
        return f"{desc}@{x},{y}{' x' + str(times) if times > 1 else ''}{extra}{sought} settle={ms:.0f}ms"

    @staticmethod
    def split_timeout(args, default):
        if len(args) > 1 and re.fullmatch(r"\d+(\.\d+)?", args[-1]):
            return args[:-1], float(args[-1])
        return args, default

    @staticmethod
    def _terminal_dialog(cmds):
        """Recognize only the last wait after a guarded preview, never a tap guard."""
        if len(cmds) != 4 or cmds[0] != "quiet" or not cmds[1].startswith("expect "):
            return None
        tap = re.fullmatch(r"tap (\d+),(\d+)", cmds[2])
        if not tap:
            return None
        x, y = map(int, tap.groups())
        if cmds[3] == "wait 确定这么做 3" and 780 <= x <= 1100 and 80 <= y <= 600:
            return (1128, y + 10, 135, 32)
        if cmds[3] in ("wait 确认购买 3", "wait 确认出售 3"):
            return (926, 475, 116, 35)
        return None

    def do_wait(self, args, gone=False):
        args, timeout = self.split_timeout(args, 10.0)
        tg = Target(" ".join(args))
        if tg.kind in ("xy", "point"):
            raise Fail("wait needs a text or @node target")
        t0 = time.perf_counter()
        # This hint can only finish the preview script. The pilot still
        # takes a fresh full observation before it can approve a trade.
        roi = self._dialog_roi
        if roi and not gone and not self.e.dry and self.e.frozen is None:
            expected = ("确定这么做？", "确定这么做?") if tg.spec == "确定这么做" else (tg.spec,)
            for attempt in range(4):
                sample = time.perf_counter()
                frame = self.e.cap()
                try:
                    line = self._preview_line(frame, roi, expected)
                except Exception:
                    break
                if line in expected:
                    return f"{line} after {(time.perf_counter()-t0)*1000:.0f}ms"
                if attempt == 3 or time.perf_counter() - t0 >= .22:
                    break
                self.breathe(max(.01, .04 - (time.perf_counter() - sample)))
        # Only the stand-alone floor title wait can poll fixed regions.
        # During the transition still run a full probe every fourth frame,
        # and rely on a new full observation for the actual AP and options.
        floor = (self._floor_wait and not gone and tg.spec == "行动力"
                 and not self.e.dry and self.e.frozen is None and getattr(self.e, "dp_clock", None) is None)
        probes = 0
        while True:
            sample = time.perf_counter()
            if floor and probes % 4 < 3 and sample - t0 < timeout - .1:
                frame = self.e.cap()
                try:
                    import arkinfo
                    ap = arkinfo.ap_read(frame)
                    if (ap and ap[1] and self._preview_line(frame, (1122,77,64,31), ("行动力",)) == "行动力"
                            and self._preview_line(frame, (350,5,81,29), ("指挥等级",)) == "指挥等级"
                            and not self.e.widget("loading", frame)
                            and not re.search("提交|反馈", self.e.ocr_line(frame, (700,646,300,34)))):
                        return f"行动力 after {(time.perf_counter()-t0)*1000:.0f}ms"
                    probes += 1
                    self.breathe(max(.014, .074 - (time.perf_counter() - sample)))
                    continue
                except Exception:
                    floor = False
            probes += 1
            hit = self.probe(tg, fresh=not roi)
            roi = None
            if bool(hit) != gone:
                dt = (time.perf_counter() - t0) * 1000
                return f"{'gone' if gone else hit[2]} after {dt:.0f}ms"
            if time.perf_counter() - t0 >= timeout:
                raise Fail(f"timeout {timeout:g}s waiting for {tg.spec}{' to disappear' if gone else ''}")
            # poll fast at first, then back off; the lock is released while sleeping
            now = time.perf_counter()
            period = .1 if now - t0 < 8 else .5
            self.breathe(min(max(0., t0 + timeout - now), max(.012, period - (now - sample))))

    def do_loop(self, args, until):
        # until <A> tap <B> [max=N] [every=S]   /   while <A> tap <B> ...
        opts = {"max": 10, "every": 0.0, "gap": 1.0}
        rest = []
        for a in args:
            m = re.fullmatch(r"(max|every|gap)=([\d.]+)", a)
            if m:
                opts[m[1]] = float(m[2])
            else:
                rest.append(a)
        if "tap" not in rest:
            raise Fail("usage: until|while <target> tap <target> [max=N] [every=sec]")
        i = rest.index("tap")
        cond, act = Target(" ".join(rest[:i])), Target(" ".join(rest[i + 1:]))
        n = 0
        load_deadline = time.perf_counter() + 45
        while True:
            present = self.probe(cond, fresh=True) is not None
            if present == until:
                return f"{n} taps"
            if self.is_loading() and time.perf_counter() < load_deadline:
                time.sleep(0.25)      # do not tap into a loading screen
                continue
            if n >= int(opts["max"]):
                raise Fail(f"gave up after {n} taps: {cond.spec} {'never appeared' if until else 'still present'}")
            hit = self.probe(act, fresh=False)
            if hit is None:
                hit = self.locate(act, 1.5)
            if hit is None:
                raise Fail(f"target not found: {act.spec}")
            self.e.tap(hit[0], hit[1])
            n += 1
            self.e.settle()
            if opts["every"]:
                time.sleep(opts["every"])
            # give the tap time to take effect before deciding to tap again
            t_end = time.perf_counter() + opts["gap"]
            while time.perf_counter() < t_end and self.e.frozen is None:
                if (self.probe(cond, fresh=True) is not None) == until:
                    return f"{n} taps"
                time.sleep(0.1)

    def do_swipe(self, args):
        dirs = {"up": (640, 500, 640, 200), "down": (640, 220, 640, 520),
                "left": (900, 360, 380, 360), "right": (380, 360, 900, 360)}
        if args and args[0] in dirs:
            x1, y1, x2, y2 = dirs[args[0]]
            n = int(args[1]) if len(args) > 1 and args[1].isdigit() else 1
            for _ in range(n):
                self.e.swipe(x1, y1, x2, y2, 350)
                self.e.settle()
            return f"{args[0]} x{n}"
        if len(args) < 2:
            raise Fail("usage: swipe x1,y1 x2,y2 [ms] | swipe up|down|left|right [n]")
        a, b = Target(args[0]), Target(args[1])
        if a.kind != "xy" or b.kind != "xy":
            raise Fail("swipe endpoints must be x,y")
        ms = int(args[2]) if len(args) > 2 else 350
        self.e.swipe(*a.xy, *b.xy, ms)
        ms = 0 if self._single_wait else self.e.settle()
        return f"{a.spec}->{b.spec} settle={ms:.0f}ms"

    def _seek(self, tg, directions, maxn):
        """Swipe through a list until tg is visible. Returns (hit, swipes) or (None, swipes)."""
        e = self.e
        moves = {"up": (640, 500, 640, 220), "down": (640, 220, 640, 500),
                 "left": (900, 360, 420, 360), "right": (420, 360, 900, 360)}
        total = 0
        for direction in directions:
            prev = None
            for i in range(maxn + 1):
                hit = self.probe(tg, fresh=True)
                if hit:
                    return hit, total
                _, words = e.screen()
                cur = {w["n"] for w in words}
                if prev is not None and len(cur & prev) >= 0.9 * max(1, len(cur | prev)):
                    break                      # the list stopped scrolling in this direction
                prev = cur
                if i < maxn:
                    e.swipe(*moves[direction], 450)
                    e.settle(1.3, min_quiet=0.15)
                    total += 1
        return None, total

    def do_seek(self, args):
        """seek <target> [left|right|up|down] [max=N]: swipe a list until the target is on screen."""
        directions, maxn, rest = None, 8, []
        for a in args:
            m = re.fullmatch(r"max=(\d+)", a)
            if a in ("left", "right", "up", "down"):
                directions = (a,)
            elif m:
                maxn = int(m[1])
            else:
                rest.append(a)
        if not rest:
            raise Fail("usage: seek <target> [left|right|up|down] [max=N]")
        tg = Target(" ".join(rest))
        if tg.kind in ("xy", "point"):
            raise Fail("seek needs a text or @node target")
        if directions is None:                 # no direction given: forward, then back the other way
            frame, words = self.e.screen(fresh=True)
            directions = LIST_SCENES.get(self.e.scene(frame, words), ("left", "right"))
        hit, n = self._seek(tg, directions, maxn)
        if hit is None:
            raise Fail(f"{tg.spec} not found after {n} swipes ({'/'.join(directions)}): not in this list (check filters / spelling)")
        return f"{hit[2]}@{hit[0]},{hit[1]} after {n} swipes"

    def do_widget(self, name, args):
        e = self.e
        times = int(args[0][1:]) if args and re.fullmatch(r"\*\d+", args[0]) else 1
        hit, ms = None, 0
        for i in range(times):
            deadline = time.perf_counter() + (1.5 if i == 0 else 2.5)
            while True:
                sample = time.perf_counter()
                e.cap()
                hit = e.widget(name, e.frame)
                if hit is None and name == "skip":      # many skip buttons are just the text SKIP in the top-right corner
                    w = next((d for d in e.ocr(e.frame, (1120, 15, 160, 70)) if "skip" in d["n"]), None)
                    hit = w and (w["x"] + w["w"] // 2, w["y"] + w["h"] // 2, "SKIP")
                now = time.perf_counter()
                if hit or now >= deadline:
                    break
                self._button_interval(sample, now, deadline)
            if hit is None:
                if i:
                    return f"{name} x{i} (no more {name} button)"
                raise Fail(f"no {name} button on this screen")
            e.tap(hit[0], hit[1])
            ms = 0 if self._single_wait and times == 1 else e.settle()
        return f"{name}@{hit[0]},{hit[1]}{' x' + str(times) if times > 1 else ''} settle={ms:.0f}ms"

    def nav_look(self):
        """One look for arknav.plan: scene, words, info lines and the icon widgets of the current frame."""
        import arkinfo
        e = self.e
        frame, words = e.screen(fresh=True)
        sc = e.scene(frame, words)
        try:
            info = arkinfo.info(e, frame, words, sc)
        except Exception:
            info = []
        wd = {}
        for name in ("back", "menu", "close", "confirm", "cancel", "loading"):
            try:
                hit = e.widget(name, frame)
            except Exception:
                hit = None
            if hit:
                wd[name] = (hit[0], hit[1])
        if sc == "terminal":
            hit = arknav.tab_icon(e, frame, words, wd)
            if hit:
                wd["explore_tab"] = hit
        return sc, words, info, wd

    def do_goto_rogue(self, args):
        """goto rogue [plan]: from the login screen / home / anywhere outside a run to the 黑流树海 main page.
        `plan` only says what the next step would be (read-only)."""
        e = self.e
        if args and args[0] == "plan":
            sc, words, info, wd = self.nav_look()
            act, arg, why = arknav.plan(sc, words, info, wd)
            return f"goto rogue plan: scene={sc} → {act}{' ' + str(arg) if arg is not None else ''} | {why}"
        budget = {"tap": 14, "wait": 40, "goto": 3, "back": 3, "drag": 9}
        trail, waited = [], 0.0
        last_tap = None
        settling = None
        last_drag = None
        reverse = False
        for step in range(60):
            sc, words, info, wd = self.nav_look()
            act, arg, why = arknav.plan(sc, words, info, wd)
            if act == "done":
                for ln in info[:3]:
                    self.say("# info: " + ln)
                return f"goto rogue: {why}" + (f" | 走过: {' → '.join(trail)}" if trail else " (本来就在)")
            if act == "fail":
                raise Fail(f"goto rogue: {why}" + (f" | 走过: {' → '.join(trail)}" if trail else ""))
            if act == "drag":
                signature = [(d["t"], d["x"]//12) for d in words if d["y"] >= 435]
                if signature == last_drag:
                    if reverse:
                        raise Fail("主题列表两端都未找到黑流树海")
                    reverse = True
                if reverse:
                    arg, why = "200,500 1200,500", "从列表另一端查找黑流树海"
                last_drag = signature
            if act == "tap" and "主题列表" in why:
                stable = settling and all(abs(x-y) <= 12 for x, y in zip(arg, settling))
                settling = arg
                if not stable:
                    act, arg, why = "wait", .35, "等主题列表停稳"
            else:
                settling = None
            if act in {"back", "tap"}:
                stamp = (sc, arg, tuple(w["t"] for w in words[:12]))
                if last_tap == stamp:
                    raise Fail(f"goto rogue: 点击后页面未变化，未重复点击 ({sc})")
                last_tap = stamp
            elif act not in {"wait"}:
                last_tap = None
            budget[act] -= 1
            if budget[act] < 0:
                raise Fail(f"goto rogue: “{act}”做了太多次还没到(现在 scene={sc}: {why}) | 走过: {' → '.join(trail[-12:])}")
            if e.dry:
                return f"goto rogue (离线不执行): scene={sc} → {act}{' ' + str(arg) if arg is not None else ''} | {why}"
            if act == "wait":
                waited += arg
                time.sleep(arg)
                e.dirty = True
                if not trail or not trail[-1].startswith("等"):
                    trail.append(f"等({why[:14]})")
                continue
            trail.append(why[:22])
            if act == "tap":
                e.tap(arg[0], arg[1])
                e.settle(2.5)
            elif act == "back":
                e.tap(arg[0], arg[1])
                e.settle(2.5)
            elif act == "drag":
                a, b = arg.split()
                e.drag(*[int(v) for v in a.split(",")], *[int(v) for v in b.split(",")])
                e.settle(1.5)
            elif act == "goto":
                try:
                    self.do_goto([arg])
                except Fail as f:
                    trail.append(f"goto {arg} 失败: {str(f)[:40]}")
                    time.sleep(1.5)
                    e.dirty = True
        raise Fail(f"goto rogue: 60 步还没到 | 走过: {' → '.join(trail[-12:])}")

    def do_goto(self, args):
        if not args:
            raise Fail("usage: goto " + "|".join(GOTO) + "|rogue")
        if args[0] in ("rogue", "blackflow", "黑流树海", "肉鸽"):
            return self.do_goto_rogue(args[1:])
        label = GOTO.get(args[0], args[0])
        want = DEST_SCENE.get(label)
        e = self.e

        def leave_popup(frame, words):
            conf = e.widget("confirm", frame)
            labels = [w["t"] for w in words]
            if conf and arknav.base_exit(labels) and not arknav.guard("", labels):
                e.tap(conf[0], conf[1])
                e.settle(2.5)
                return True
            return False

        def arrive(how):
            """After tapping the destination: wait for it, backing out of base sub-pages if needed."""
            if not want:
                e.settle(2.5)
                return f"{label} {how}"
            deadline, sc2 = time.perf_counter() + 9, "?"
            while time.perf_counter() < deadline:
                e.settle(1.2)
                frame, words = e.screen(fresh=True)
                sc2 = e.scene(frame, words)
                if sc2 == want and label == "基建" and not base_ready(words):
                    continue                   # entry animation, or the camera is zoomed in (no room labels)
                if sc2 == want:
                    return f"{label} {how}, scene={want}"
                if leave_popup(frame, words):
                    continue
                if label == "基建" and sc2 in BASE_SUB:
                    back = e.widget("back", frame)
                    if back:
                        e.tap(back[0], back[1])
                        continue
            if label == "基建" and sc2 == want and not getattr(self, "_base_reset", False):
                # zoomed-in base view: leaving the base and re-entering restores the default camera
                self._base_reset = True
                back = e.widget("back", e.frame)
                if back:
                    e.tap(back[0], back[1])
                    e.settle(2.5)
                    return self.do_goto(args) + " (base camera was zoomed in; re-entered to reset)"
            return f"{label} {how}, but arrival not verified (scene={sc2})"

        step = -1
        while step < 15 + getattr(self, "_goto_boot", 0):
            step += 1
            frame, words = e.screen(fresh=True)
            sc = e.scene(frame, words)
            protection = arknav.guard(sc, [w["t"] for w in words])
            if protection:
                raise Fail(f"goto {args[0]}: 请玩家处理当前页面 ({protection})")
            if label == "终端":
                if sc.startswith("rogue") or sc == "formation" or arknav.IN_RUN_WORDS.search(" ".join(w["t"] for w in words)):
                    raise Fail("前台已切换到探索或编队，未执行终端导航")
                if leave_popup(frame, words):
                    continue
                if any(e.widget(name, frame) for name in ("close", "cancel", "confirm")):
                    raise Fail("当前页面有弹窗，重新识别后再决定")
            if want and sc == want and (label != "基建" or base_ready(words)):
                return f"{label} ({'already there' if step == 0 else str(step) + ' steps'})"
            if want and sc == want and label == "基建":
                # at the base but zoomed in / labels hidden: leave and come back to reset the camera
                if getattr(self, "_base_reset", False):
                    return f"{label} reached, but room labels are not visible (camera zoomed in?)"
                self._base_reset = True
                back = e.widget("back", frame)
                if back:
                    e.tap(back[0], back[1])
                    e.settle(2.5)
                    continue
            if label == "基建" and sc in BASE_SUB:      # already inside the base: just back out to the overview
                back = e.widget("back", frame)
                if back:
                    e.tap(back[0], back[1])
                    e.settle(2.0)
                    continue
            if sc == "home":
                hit = arknav.home_terminal(e, frame, words) if label == "终端" else self.probe(Target(label), fresh=False)
                if hit is None:
                    raise Fail(f"home screen has no entry '{label}'")
                e.tap(hit[0], hit[1])
                return arrive("via home")
            if sc == "quick_menu":
                if label == "终端":
                    targets = [(x, y) for t, x, y, ok in arknav.anchors(words)
                               if ok and t == label and 60 <= y < 300]
                    hit = targets[0] if len(targets) == 1 else None
                else:
                    hit = self.probe(Target(label + "@0,60,1280,240"), fresh=False)
                if hit is None and label in QUICK_TPL:
                    m = e.match(frame, [QUICK_TPL[label]], [0.8], (0, 60, W, 260))
                    hit = m and (m[1][0] + m[1][2] // 2, m[1][1] + m[1][3] // 2, label, 1)
                direct = hit is not None
                hit = hit or self.probe(Target("首页@0,60,1280,240"), fresh=False)
                if hit is None:
                    raise Fail("quick menu is open but its entries were not recognized")
                if label == "终端" and arknav._near_deny(words, *hit[:2]):
                    raise Fail("终端入口与其他操作重叠，未点击")
                e.tap(hit[0], hit[1])
                if direct:
                    return arrive("via quick menu")
                e.settle(2.5)
                continue
            if leave_popup(frame, words):
                continue
            menu = e.widget("menu", frame)
            if menu:
                e.tap(menu[0], menu[1])
                e.settle(1.2)
                continue
            back = e.widget("back", frame)
            if back:
                e.tap(back[0], back[1])
                e.settle(2.0)
                continue
            if sc in ("settlement", "got_items", "battle_report", "battle_failed"):
                e.tap(640, 150)          # result / reward screens: tap blank space to continue
                e.settle(2.0)
                continue
            if sc in ("loading", "stage_loading") or self.is_loading():
                time.sleep(0.8)
                e.dirty = True
                continue
            # the login screen, the "神经连接" loading page, an announcement / sign-in popup: the start-up steps of
            # `goto rogue` (START → 开始唤醒 → wait → close popups), then try again
            wd = {n: (h[0], h[1]) for n in ("close", "confirm") for h in [e.widget(n, frame)] if h}
            act, arg, why = arknav.plan(sc, words, [], wd)
            boots = getattr(self, "_goto_boot", 0)
            if act in ("tap", "wait") and sc not in ("terminal", "home") and boots < 45 and not e.dry:
                self._goto_boot = boots + 1
                if act == "tap":
                    e.tap(arg[0], arg[1])
                    e.settle(2.5)
                else:
                    time.sleep(arg)
                    e.dirty = True
                continue
            raise Fail(f"goto {args[0]}: no home menu or return button here (scene={sc}; {why}); close the popup first")
        raise Fail(f"goto {args[0]}: not reached after {16 + getattr(self, '_goto_boot', 0)} steps")

    def step(self, cmd):
        tk = tokens(cmd)
        op, args = tk[0].lower(), tk[1:]
        e = self.e
        if op == "tap":
            return self.do_tap(args)
        if op == "tap?":
            return self.do_tap(args, optional=True)
        if op == "wait":
            return self.do_wait(args)
        if op == "gone":
            return self.do_wait(args, gone=True)
        if op == "expect":
            tg = Target(" ".join(args))
            hit = self.locate(tg, 1.5)
            if hit is None:
                raise Fail(f"expected {tg.spec} but it is not on screen")
            return f"{hit[2]}@{hit[0]},{hit[1]}"
        if op in ("if", "ifnot"):
            if "then" not in args:
                raise Fail("usage: if <target> then <command>")
            i = args.index("then")
            present = self.probe(Target(" ".join(args[:i])), fresh=e.dirty) is not None
            if present == (op == "if"):
                return "yes -> " + str(self.step(" ".join(f'"{a}"' if " " in a else a for a in args[i + 1:])))
            return "no, skipped"
        if op == "until":
            return self.do_loop(args, True)
        if op == "while":
            return self.do_loop(args, False)
        if op == "swipe":
            return self.do_swipe(args)
        if op == "seek":
            return self.do_seek(args)
        if op == "drag":
            a, b = (Target(args[0]), Target(args[1])) if len(args) >= 2 else (None, None)
            if a is None or a.kind != "xy" or b.kind != "xy":
                raise Fail("usage: drag x1,y1 x2,y2   (slow drag without fling)")
            e.drag(*a.xy, *b.xy)
            ms = 0 if self._single_wait else e.settle(0.8, min_quiet=0.12)
            return f"{args[0]}->{args[1]} settle={ms:.0f}ms"
        if op in ("open", "module", "craft", "survey", "move", "scout", "mapscan", "choose", "rogue", "forwardscan", "relics", "parts", "utopia"):
            import arkflow
            try:
                if op == "open":
                    if not args:
                        raise Fail("usage: open <干员名>")
                    return arkflow.open_oper(self, " ".join(args))
                if op == "rogue":
                    import arkrogue
                    return arkrogue.rogue_flow(self, args)
                {"module": arkflow.module_flow, "craft": arkflow.craft_flow, "survey": arkflow.survey_flow,
                 "move": arkflow.rogue_move, "scout": arkflow.rogue_scout, "mapscan": arkflow.rogue_mapscan,
                 "choose": arkflow.rogue_choose, "forwardscan": arkflow.rogue_forwardscan, "relics": arkflow.rogue_relics,
                 "parts": arkflow.rogue_parts, "utopia": arkflow.rogue_utopia}[op](self, args)
            except arkflow.FlowFail as f:
                raise Fail(str(f))
            if op in ("move", "choose"):  # show where we ended up
                self.dump()
            self.dumped = True
            return None
        if op == "lifegame":   # read-only, no screen needed: the 生命游戏 tree from the game data
            import arkinfo
            for line in arkinfo.lifegame_lines(args):
                self.say(line)
            self.dumped = True
            return None
        if op in ("battlemap", "cards", "battlestate", "field", "clock", "gtimer", "deploy", "pausedeploy", "skill", "select", "retreat", "waitcost", "waitkill",
                  "waitclock", "pauseat", "deployat", "waitskill", "skillat"):
            return self.do_battle(op, args)
        if op in WIDGETS and op != "loading":
            return self.do_widget(op, args)
        if op == "key":
            code = KEYS.get(args[0].lower(), args[0]) if args else None
            if code is None or not str(code).isdigit():
                raise Fail("usage: key back|home|esc|enter|<android keycode>")
            e.key(code)
            return f"key {code} settle={e.settle():.0f}ms"
        if op == "sleep":
            self.breathe(float(args[0]) if args else 1.0)
            e.dirty = True
            return ""
        if op == "settle":
            return f"{e.settle(float(args[0]) if args else None):.0f}ms"
        if op == "ready":                                # wait for the page a tap opened (replaces `sleep N`)
            ms, why = self.wait_ready(float(args[0]) if args else 8.0)
            return f"{why} {ms:.0f}ms"
        if op == "next":                                 # next <target>: tap it, then wait until the new page is there
            if not args:
                raise Fail("usage: next <target>   (= tap <target>; ready)")
            res = self.do_tap(args + ["nowait"])
            ms, why = self.wait_ready()
            return f"{res} -> {why} {ms:.0f}ms"
        if op == "see":
            roi = parse_roi(args[0]) if args else None
            if args and roi is None:
                raise Fail("usage: see [x,y,w,h | " + "|".join(REGIONS) + "]")
            self.dump(roi)
            return None
        if op == "shot":
            roi = parse_roi(args[0]) if args else None
            self.shot(roi)
            return None
        if op == "scene":
            frame, words = e.screen()
            self.say("scene=" + e.scene(frame, words))
            self.dumped = True
            return None
        if op == "find":
            tg = Target(" ".join(args))
            if tg.kind in ("xy", "point"):
                raise Fail("find needs a text or @node target")
            if tg.kind == "node":
                e.cap()
                hit = e.node_hit(tg.name, e.frame)
                self.say(f"@{tg.name}: " + (f"{hit[0]},{hit[1]}" if hit else "not found"))
            else:
                e.cap()
                hits = tg.find_words(e.ocr(e.frame, tg.roi))
                self.say(f"{tg.spec}: " + ("  ".join(f"{d['t']}@{cx},{cy}" for d, cx, cy in hits) or "not found"))
            self.dumped = True
            return None
        if op == "floormatch":  # debugging: score the seen map against MAA's floor templates (both row directions)
            import arkinfo
            frame, words = e.screen()
            go = any("前往" in d["t"] and d["x"] > 1000 for d in words) or any("敌方情报" in d["t"] for d in words)
            model = arkinfo.rogue_map(e, frame, words, 820 if go else arkinfo.MAP_RIGHT)
            title = " ".join(d["t"] for d in arkinfo.words_in(words, (500, 5, 340, 40)))
            fl = next((k for n, k in arkinfo.ROGUE_FLOOR_NO.items() if n in title), None)
            if model is None or fl is None:
                self.say(f"floormatch: no model/floor (floor={fl})")
                self.dumped = True
                return None
            nodes = {n["ij"]: n["label"] for n in model["nodes"]}
            for flip in (False, True):
                sc = arkinfo.floor_match(e, nodes, model["edges"], fl, flip=flip)
                self.say(f"floormatch floor={fl} flip={flip} nodes={len(nodes)} edges={len(model['edges'])}: "
                         + " | ".join(f"{s['tpl']['id']}@{s['origin']} s={s['score']} ok={s['ok']} bad={s['bad']} miss={s['missed']}" for s in sc[:3]))
            self.dumped = True
            return None
        if op == "utopiadebug":  # debugging: fit of the 实托邦 area on the map; `utopiadebug <out.jpg>` saves a picture
            import cv2
            import arkinfo
            frame, words = e.screen()
            model = arkinfo.rogue_map(e, frame, words, arkinfo.MAP_RIGHT)
            if model is None:
                self.say("utopiadebug: no map model")
                self.dumped = True
                return None
            lab = {n["ij"]: n["label"] for n in model["nodes"]}
            r = arkinfo.utopia_cover(frame, model, detail=True)
            if r is None:
                self.say("utopiadebug: nothing to fit")
            else:
                self.say("# zoom %.2f nodes %d | ring share per node: %s" % (model["zoom"], len(lab), " ".join(
                    f"{ij[0]},{ij[1]}:{'-' if v is None else int(v * 100)}" for ij, v in sorted(r["ring"].items()))))
                for sc, n, c, reach, eh, nh in r["cands"]:
                    self.say(f"# cand {lab[c]}@{c} reach{reach}: {sc:.2f} (outline seen {eh:.2f} over {n}, noise {nh:.2f})")
                if args:
                    img = frame.copy()
                    pos = {n["ij"]: (n["x"], n["y"]) for n in model["nodes"]}
                    for hx, hy, kind, hit in r["cls"]:   # outline expected: green seen / red missing; none expected: yellow seen
                        col = {("E", True): (0, 255, 0), ("E", False): (0, 0, 255), ("N", True): (0, 255, 255)}.get((kind, bool(hit)))
                        if col:
                            cv2.circle(img, (int(hx), int(hy)), 2, col, -1)
                    for ij in r["nodes"]:
                        cv2.circle(img, pos[ij], 20, (0, 255, 255), 2)
                    cv2.circle(img, pos[r["src"]], 28, (255, 0, 255), 3)
                    cv2.imencode(".jpg", img)[1].tofile(" ".join(args))
            self.dumped = True
            return None
        if op == "mapdebug":  # debugging: draw the recognised roguelike map (nodes, edges, player) on the frame
            import cv2
            import arkinfo
            frame, words = e.screen()
            go = any("前往" in d["t"] and d["x"] > 1000 for d in words) or any("敌方情报" in d["t"] for d in words)
            model = arkinfo.rogue_map(e, frame, words, 820 if go else arkinfo.MAP_RIGHT)
            if model is None:
                self.say("mapdebug: no map model (player marker not found)")
                self.dumped = True
                return None
            img = frame.copy()
            pos = {n["ij"]: (n["x"], n["y"]) for n in model["nodes"]}
            for a_, b_ in model["edges"]:
                cv2.line(img, pos[a_], pos[b_], (0, 140, 255) if (a_, b_) in model.get("weak", ()) else (0, 255, 0), 2)
            for n in model["nodes"]:
                colour = (0, 0, 255) if n["label"].startswith("当前位置") else ((255, 200, 0) if n["label"] == "空节点" else
                                                                             ((255, 0, 255) if n["label"] == "未知节点" else (0, 220, 255)))
                cv2.circle(img, (n["x"], n["y"]), 16, colour, 2)
                cv2.putText(img, str(n["steps"]) if n["steps"] is not None else "x", (n["x"] + 14, n["y"] - 14),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, colour, 2)
            d = HOME / "shots"
            d.mkdir(parents=True, exist_ok=True)
            for p in sorted(d.glob("map_*.jpg"), key=lambda p: p.stat().st_mtime)[:-10]:
                p.unlink(missing_ok=True)                     # keep only the last 10 debug overlays
            path = d / f"map_{time.strftime('%H%M%S')}_{int(time.time() * 1000) % 1000:03d}.jpg"
            ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
            path.write_bytes(buf.tobytes())
            iso = [n["label"] for n in model["nodes"] if n["steps"] is None and n["label"] != "空节点"]
            if "scores" in args:
                for (a_, b_), sc in sorted(model["scores"].items(), key=lambda kv: kv[1]):
                    if a_ in pos and b_ in pos:
                        self.say(f"  {pos[a_]}-{pos[b_]} bright={sc[0]:.1f} run={sc[1]}{' EDGE' if (a_, b_) in model['edges'] else ''}")
            if "text" in args:
                for line_ in arkinfo.rogue_map_lines(model):
                    self.say(line_)
            lo = min((sc for k_, sc in model["scores"].items() if k_ in model["edges"] and k_ not in model["weak"]), default=(0, 0))
            hi = max((sc for k_, sc in model["scores"].items() if k_ not in model["edges"] and k_[0] in pos and k_[1] in pos), default=(0, 0))
            unk = sum(1 for n in model["nodes"] if n["label"] == "未知节点")
            for k_ in model["weak"]:
                self.say(f"  forced {pos[k_[0]]}-{pos[k_[1]]} bright={model['scores'][k_][0]:.1f} run={model['scores'][k_][1]}")
            for n in model["nodes"]:
                if n["label"] == "未知节点":
                    self.say(f"  unknown node at {n['x']},{n['y']}")
            self.say(f"mapdebug zoom={model.get('zoom')} nodes={len(model['nodes'])} edges={len(model['edges'])} weak={len(model['weak'])} unknown={unk} "
                     f"minEdge={lo[0]:.1f}/{lo[1]} maxNon={hi[0]:.1f}/{hi[1]} unreachable={iso} -> {path.as_posix()}")
            self.dumped = True
            return None
        if op == "line":    # debugging: recognition-only OCR of one tight box
            roi = parse_roi(args[0]) if args else None
            if roi is None:
                raise Fail("usage: line x,y,w,h")
            if e.dirty or e.frame is None:
                e.cap()
            self.say(f"line {args[0]}: {e.ocr_line(e.frame, roi)!r}")
            self.dumped = True
            return None
        if op == "score":   # debugging: raw template scores, no threshold
            import cv2
            import numpy as np
            roi = parse_roi(args[-1]) if args and parse_roi(args[-1]) else None
            names = args[:-1] if roi else args
            if e.dirty or e.frame is None:
                e.cap()
            x, y, w, h = roi or (0, 0, W, H)
            region = e.frame[y:y + h, x:x + w]
            for nme in names:
                tpl = e.nodes.image(nme if nme.lower().endswith(".png") else nme + ".png")
                if tpl is None:
                    self.say(f"{nme}: no such template")
                    continue
                if tpl.shape[0] > region.shape[0] or tpl.shape[1] > region.shape[1]:
                    self.say(f"{nme}: template {tpl.shape[1]}x{tpl.shape[0]} larger than region")
                    continue
                res = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED)
                res[~np.isfinite(res)] = 0
                _, mx, _, loc = cv2.minMaxLoc(res)
                self.say(f"{nme}: {mx:.3f} @{x + loc[0] + tpl.shape[1] // 2},{y + loc[1] + tpl.shape[0] // 2} ({tpl.shape[1]}x{tpl.shape[0]})")
            self.dumped = True
            return None
        if op == "item":    # name the item icon(s) at the given centre points
            import arkinfo
            if e.dirty or e.frame is None:
                e.cap()
            pts = [Target(a) for a in args if re.fullmatch(r"\d+,\d+", a)]
            scales = tuple(float(a) for a in args if re.fullmatch(r"[01]\.\d+", a)) or (1.0,)
            if not pts:
                raise Fail("usage: item x,y [x,y ...] [scale]  (centre of each icon; default scale 1.0)")
            for t in pts:
                name, sc = arkinfo.item_at(e, e.frame, t.xy[0], t.xy[1], scales=scales, reach=40)
                self.say(f"item@{t.xy[0]},{t.xy[1]}: {name or '未识别'} ({sc:.2f})")
            self.dumped = True
            return None
        if op == "mark":
            m = re.fullmatch(r"(\d+),(\d+)", args[1]) if len(args) == 2 else None
            if not m:
                raise Fail("usage: mark <name> x,y")
            e.points[args[0]] = [int(m[1]), int(m[2])]
            e.points_path.write_text(json.dumps(e.points, ensure_ascii=False, indent=1), encoding="utf-8")
            return f":{args[0]} saved"
        if op == "points":
            self.say("  ".join(f":{k}@{v[0]},{v[1]}" for k, v in e.points.items()) or "(no saved points)")
            self.dumped = True
            return None
        if op == "nodes":
            kw = args[0] if args else ""
            al = [f"@{k}  alias -> @{v}" for k, v in ALIASES.items() if kw.lower() in k.lower() or kw.lower() in v.lower()]
            self.say("\n".join(al + e.nodes.search(kw)) or "no matching MAA nodes")
            self.dumped = True
            return None
        if op == "goto":
            return self.do_goto(args)
        if op == "text":
            if not e.dry:
                e.controller.post_input_text(" ".join(args)).wait()
            e.dirty = True
            return "typed"
        if op == "quiet":
            self.quiet = True
            return None
        if op == "json":
            self.json = True
            return None
        if op == "dry":
            e.dry = True
            self.say("# DRY RUN: targets are resolved, no input is sent")
            return None
        if op == "stage":  # tell the battle info which stage this is (normally learned from the loading card / node panel)
            import arkinfo
            name = " ".join(a for a in args if a not in ("作战", "紧急作战"))
            kind = next((a for a in args if a in ("作战", "紧急作战")), "")
            if name and name not in arkinfo._battle_data()["stages"]:
                raise Fail(f"unknown stage {name!r} (黑流树海 stages only)")
            if name:
                arkinfo.remember_stage(e, name, kind)
            cur = getattr(e, "last_stage" if e.frozen is None else "frozen_stage", None)
            self.say(f"# stage = {cur[0] + ('(' + cur[1] + ')' if cur[1] else '') if cur else 'unknown'}")
            return None
        if op == "touchlog":   # offline tests: a saved `getevent -lt` log as the user's touches for the loaded frames
            import arktouch
            if not args or args[0] == "off":
                e.touch_log = None
                self.say("# touchlog off")
                return None
            off = float(args[1]) if len(args) > 1 else 0.0
            e.touch_log = arktouch.parse_jsonl(args[0]) if args[0].lower().endswith(".jsonl") else arktouch.parse_log(args[0], off)
            self.say(f"# touchlog: {len(e.touch_log)} gestures"
                     + (f", {e.touch_log[0]['t0']:.1f} .. {e.touch_log[-1]['t1']:.1f}" if e.touch_log else ""))
            return None
        if op == "touch":   # read-only: the user's own touches (adb getevent) and what they were taken for
            import arktouch
            import arkbattle
            if e.frozen is None:
                arktouch.ensure(e)
            stt = arktouch.status(e)
            tr = arkbattle.touch_flush(e) or {}           # also takes in what was touched after the last battle read
            gs = arktouch.gestures(e)[-(600 if "all" in args else 12):]
            if "json" in args:
                self.say("# touch " + json.dumps({"status": stt, "gestures": gs, "presses": [
                    {k: v for k, v in p.items() if k != "xy"} | {"tile": list(p["tile"]) if p["tile"] else None}
                    for p in (tr.get("press") or [])[-12:]], "selected": ((tr.get("touch") or {}).get("sel") or {}).get("tile"),
                    "log": (tr.get("touch") or {}).get("log"),
                    "skill_events": arkbattle.skill_event_rows(tr) if tr else [],
                    "retreat_events": arkbattle.retreat_rows(tr) if tr else []}, ensure_ascii=False))
                return None
            self.say("# 触摸监听(只读, adb getevent; 只看得到用户自己的手 / 鼠标, 脚本注入的点击看不到): "
                     + ("开着" if stt.get("on") else f"没开 ({stt.get('src') or '还没有战斗读数'})")
                     + (f" | 设备 {stt['dev']}" if stt.get("dev") else "") + f" | 共 {stt.get('n', 0)} 次手势")
            lg = (tr.get("touch") or {}).get("log") or []

            def clk(t):                                   # live: epoch seconds; an offline log: seconds of the day
                return time.strftime("%H:%M:%S", time.localtime(t)) if t > 1e6 else f"{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{t % 60:04.1f}"

            for g in lg[-8:]:
                self.say(f"#   {clk(g['t'])} {g['x']},{g['y']} {g['what']}")
            if not lg:
                for g in gs[-6:]:
                    kind = "点" if arktouch.kind_of(g) == "tap" else "拖"
                    self.say(f"#   {clk(g['t0'])} {kind} "
                             f"{g['x0']},{g['y0']}" + (f" → {g['x1']},{g['y1']}" if kind == "拖" else "") + " (还没解读: 等下一次战斗读数)")
            for v in [v for v in (arkbattle.skill_event_rows(tr) if tr else []) if v.get("touch_t")][-6:]:
                self.say(f"#   开技能({v['conf']}): {v.get('name') or '?'} {v['r']},{v['c']}"
                         + (f" 费用钟 {v['gt_touch']}" if v.get("gt_touch") is not None else ""))
            for rp in (arkbattle.retreat_rows(tr) if tr else [])[-4:]:
                self.say(f"#   点撤退键: {rp.get('name') or '?'} {rp['r']},{rp['c']} → {rp['result']}"
                         + (f" 费用钟 {rp['gt_touch']}" if rp.get("gt_touch") is not None else ""))
            for p in (tr.get("press") or [])[-6:]:
                self.say(f"#   点技能键: {p.get('name') or '?'} {p['tile'][0]},{p['tile'][1]}" if p["tile"] else "#   点技能键: (不知道是哪个干员)")
                self.out[-1] += f" → {p['used'] or '待定(等技力条)'}"
            return None
        if op == "load":   # debugging: analyse an image file instead of the live screen
            import cv2
            import numpy as np
            # load <file> [crop=x,y,w,h]: the game is only that rectangle of the picture (a video frame of a windowed
            # PC client, a stream layout): it is cut out and scaled to the 1280x720 everything here expects
            crop = None
            if args and re.fullmatch(r"crop=\d+,\d+,\d+,\d+", args[-1]):
                crop = [int(v) for v in args[-1][5:].split(",")]
                args = args[:-1]
            path = os.path.expanduser(" ".join(args))
            m = re.match(r"^/([a-zA-Z])/(.*)$", path)      # Git Bash drive syntax
            if m:
                path = f"{m.group(1).upper()}:/{m.group(2)}"
            if not os.path.isfile(path):
                raise Fail(f"no such image file: {path}")
            img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                raise Fail("cannot read image")
            if crop:
                cx, cy, cw, ch = crop
                if cw < 100 or ch < 60 or cx + cw > img.shape[1] or cy + ch > img.shape[0]:
                    raise Fail(f"crop={cx},{cy},{cw},{ch} 不在这张 {img.shape[1]}x{img.shape[0]} 的图里")
                img = img[cy:cy + ch, cx:cx + cw]
            if img.shape[:2] != (H, W):
                img = cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA)
            e.frozen, e.dry = img, True
            e.frozen_dir = os.path.dirname(os.path.abspath(path))
            e.frame, e.words, e.dirty = img, None, False
            import arkclock
            ft = arkclock.frame_time(path)                # recordings carry their time in the file name
            e.frozen_t = ft if ft is not None else getattr(e, "frozen_t", 0.0) + 1.0
            self.say("# OFFLINE image (dry run)")
            return None
        if op == "reconnect":
            e.connect()
            return "reconnected"
        if op == "stats":
            s = e.stats
            self.say(f"ocr_device={e.ocr_device} caps={s['cap']} avg_cap={s['cap_ms'] / max(1, s['cap']):.0f}ms "
                     f"ocr_calls={s['ocr']} fast={s.get('ocr_fast', 0)} guard_reuse={s.get('guard_reuse', 0)} ocr_total={s['ocr_ms'] / 1000:.1f}s reused={s['ocr_reuse']} partial={s['ocr_partial']} taps={s['tap']} "
                     f"nodes={len(e.nodes.tasks)} templates={len(e.nodes.tpl)} address={e.cfg['address']}")
            if getattr(e, "last_timing", None):
                self.say("last dump ms: " + " ".join(f"{k}={v * 1000:.0f}" for k, v in e.last_timing.items()))
            self.dumped = True
            return None
        raise Fail(f"unknown command: {op}")

    def run(self, text):
        cmds = split_script(text) or ["see"]
        e = self.e
        self._plain_see = cmds == ["see"] and isinstance(e, Engine)
        self._prior_info = getattr(e, "_menu_recheck", None) if self._plain_see else None
        e._menu_recheck = e._exact_ocr = None
        settled = getattr(e, "_settled_ui", None)
        e._settled_ui = None
        use_settled = (settled is not None and cmds == ["see"] and self._frame_link == settled[0]
                       and not e.dirty and e.frozen is None and not e.dry and e.frame is settled[1]
                       and getattr(e, "dp_clock", None) is None and e.frame_t == settled[2]
                       and 0 <= time.time() - e.frame_t <= .10)
        if use_settled:
            e.stats["ready_frame"] = e.stats.get("ready_frame", 0) + 1
        # One handoff only. A new observation, another user action or any
        # intervening script invalidates the reference.
        previous = getattr(self.e, "_previous_ui", None)
        self.e._previous_ui = None
        reference = self._transition_reference(previous, cmds)
        splash = getattr(self.e, "_recruit_splash", False)
        self.e._recruit_splash = False
        self._floor_wait = bool(getattr(e, "_floor_splash", False) and cmds == ["quiet", "wait 行动力 15"])
        e._floor_splash = False
        t_all = time.perf_counter()
        self.e.dirty = not use_settled
        self.e.dry = False
        self.e.frozen = None
        acted = False
        for i, cmd in enumerate(cmds, 1):
            t0 = time.perf_counter()
            op = cmd.split()[0].lower()
            try:
                self._guard = (self._bind_guard(previous, cmd, cmds[i])
                               if i < len(cmds) and (i == 1 or (i == 2 and cmds[0] == "quiet")) else None)
                self._dialog_roi = (self._terminal_dialog(cmds) if op == "wait" and i == len(cmds)
                                    and previous is not None and not getattr(self.e, "dp_clock", None) else None)
                # The terminal tap + ready pair has the same contract as
                # "next": ready checks the transition, quiet period, loading
                # widget and server acknowledgement. Don't wait twice.
                shop_chain = (i > 1 and i == len(cmds)-3 and op == "tap" and cmds[i] == "ready 3"
                              and (cmds[i-2], cmds[i+1], cmds[i+2]) in (
                                  ("expect 离开", "tap? @肉鸽离开确认", "ready 8"),
                                  ("expect 刷新", "tap? 确定@800,430,440,110", "ready 5")))
                # Optional follow-up taps still locate and check the control
                # again on a fresh screen, independently of the wait above.
                optional = (op == "tap?" and cmd in ("tap? @肉鸽离开确认", "tap? 确定@800,430,440,110"))
                fused = ((op == "tap" or optional) and (i == len(cmds)-1 or shop_chain)
                         and getattr(self.e, "frame", None) is not None
                         and not self.e.dry and self.e.frozen is None
                         and (re.fullmatch(r"ready(?:\s+(?:[3-9]|[1-9]\d+))?", cmds[i], re.I)
                              or (cmds[i] == "ready 2" and i > 1
                                  and cmds[i-2] in ("expect 确认招募", "expect 招募并增益", "expect 雇佣", "expect 收藏品")))
                         and not any(a == "nowait" or re.fullmatch(r"\*\d+", a) for a in tokens(cmd)))
                if op != "ready":
                    self._intro = bool(i > 1 and i == len(cmds)-1 and op == "tap"
                                       and cmds[i-2] in ("expect 确认招募", "expect 招募并增益", "expect 雇佣")
                                       and cmds[i] in ("ready 1", "ready 2") and not self.e.dry
                                       and self.e.frozen is None and re.fullmatch(r"tap \d+,\d+", cmd))
                    if self._intro or (splash and cmds == ["quiet", cmd, "ready 1"] and i == 2
                                        and cmd in ("tap 640,600", "tap 640,650")
                                        and self.e.frozen is None and not self.e.dry):
                        fused = True
                    self._leave_prompt = bool(shop_chain and fused and cmds[i-2] == "expect 离开")
                    self._closing_move = False
                    if (fused and previous is not None and cmd == "tap 40,420" and cmds[i] == "ready 3"
                            and (i == 1 or (i == 2 and cmds[0] == "quiet"))):
                        import arkinfo
                        self._closing_move = bool(arkinfo.rogue_move_panel_open(previous[1]))
                # The final wait reads the named dialog itself. No need to
                # settle first, and no purchase is confirmed by this script.
                if (op == "tap" and i == len(cmds)-1 and i > 1 and not self.e.dry
                        and self.e.frozen is None and cmds[i-2].startswith("expect ")
                        and re.fullmatch(r"tap \d+,\d+", cmd)
                        and cmds[i] in ("wait 确认购买 3", "wait 确认出售 3", "wait 确定这么做 3")):
                    fused = True
                # A single scroll or SKIP followed by terminal ready already has
                # a transition check. Swipe and drag need a fresh reference.
                self._single_wait = (i == len(cmds)-1 and not self.e.dry and self.e.frozen is None
                    and (bool(re.fullmatch(r"ready(?:\s+(?:[2-9]|[1-9]\d+))?", cmds[i], re.I))
                         or (cmds[i] == "ready 1" and cmd in ("skip", "drag 1000,467 300,467",
                              "drag 300,467 1000,467", "drag 900,467 200,467", "drag 400,467 1100,467")))
                    and bool(re.fullmatch(r"(?:(?:drag|swipe) \d+,\d+ \d+,\d+(?: \d+)?|skip)", cmd)))
                if (fused or self._single_wait) and self.e.dirty and op != "skip":
                    # SKIP always captures in do_widget, including its fallback
                    # OCR. Never use the previous dump to locate that button.
                    if reference and i == 2:
                        self.e.stats["transition_reference"] = self.e.stats.get("transition_reference", 0) + 1
                    else:
                        self.e.cap()
                if self._single_wait and op in ("swipe", "drag"):
                    self.e.pre_tap = self.e.frame.copy() if self.e.frame is not None else None
                if op != "ready":
                    self._fast_ready = bool(fused or self._single_wait)
                    self._rogue_terminal = bool(self._fast_ready and previous is not None
                                                and i == len(cmds) - 1 and cmds[0] == "quiet"
                                                and cmds[i].startswith("ready ") and not optional)
                    self._opening_destination = None
                    self._map_destination = None
                    self._destination = None
                    if self._rogue_terminal:
                        self._destination = self._destination_check(previous[1], cmds)
                        if getattr(self.e, "dp_clock", None) is None:
                            self._map_destination = self._map_target(previous, cmds)
                        labels = {w.get("t") for w in previous[1]}
                        if (cmds == ["quiet", "tap 1235,162", "ready 3"]
                                and {"行动力", "指挥等级", "零件箱"} <= labels
                                and not labels.intersection(("选择移动方式", "直接耗尽", "出发前往"))):
                            self._opening_destination = "movement"
                        elif (cmd in ("drag 1000,467 300,467", "drag 300,467 1000,467",
                                    "drag 900,467 200,467", "drag 400,467 1100,467") and "选择分队" in labels
                                and "确定要这么做" not in labels):
                            self._opening_destination = "squads"
                        elif (scroll := self._scroll_target(previous[1], cmds)):
                            self._opening_destination = scroll
                        elif ("初始招募" in labels and i == 3 and cmds[1] in
                              ("expect 重装招募券", "expect 术师招募券", "expect 医疗招募券")):
                            self._opening_destination = "operators"
                        elif ("选择招募组合" in labels and i == 3 and cmds[1] == "expect 确定要这么做"):
                            self._opening_destination = "tickets"
                msg = self.step(cmd + " nowait" if fused else cmd)
            except Fail as f:
                self.failed = f"{i}/{len(cmds)} `{cmd}`: {f}"
                self.say(f"FAIL {i}/{len(cmds)} `{cmd}`: {f}")
                if i < len(cmds):
                    self.say(f"(skipped {len(cmds) - i} remaining steps)")
                self.dumped = False
                acted = True
                break
            if msg is not None:
                acted = True
                self.dumped = False
                if op not in ("sleep",):
                    self.say(f"ok {cmd.split()[0]} {msg} [{(time.perf_counter() - t0) * 1000:.0f}ms]")
        if acted and not self.dumped and not self.quiet:
            self.dump()
        if (cmds == ["quiet","parts"] and self._frame_link and self.failed is None
                and self._box_return is not None and self._box_return is e.frame and not e.dirty
                and not e.dry and e.frozen is None and getattr(e, "dp_clock", None) is None
                and not e.widget("loading", e.frame)):
            e._settled_ui = (self._frame_link, e.frame, e.frame_t)
        if len(cmds) > 1:
            self.say(f"# total {(time.perf_counter() - t_all) * 1000:.0f}ms")
        if self.json:
            return json.dumps({"ok": self.failed is None, "fail": self.failed,
                               "log": [l for l in self.out if l.startswith(("ok ", "FAIL", "shot ", "item@", "module ", "craft ", "survey ", "move ", "scout ", "mapscan ", "choose ", "  "))],
                               "ms": round((time.perf_counter() - t_all) * 1000), **(self.last or {})}, ensure_ascii=False)
        return "\n".join(self.out)


# --------------------------------------------------------------------------
# HTTP server
# --------------------------------------------------------------------------
STATE = {"engine": None, "status": "starting", "last": time.time()}


def boot():
    try:
        STATE["engine"] = Engine(load_config())
        STATE["status"] = "ready"
        log("ready")
    except Exception as e:
        STATE["status"] = f"error: {e}"
        log("boot failed", traceback.format_exc())


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, text, code=200, *, first_input=None, read_us=None):
        data = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if first_input:
            self.send_header("X-Rhodes-Input-Ns", str(first_input))
        if read_us:
            self.send_header("X-Rhodes-Read-Us", read_us)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/identity":
            eng = STATE["engine"]
            self.reply(json.dumps({"address": eng.cfg.get("address") if eng else None,
                                   "offline": bool(os.environ.get("ARKFAST_OFFLINE")),
                                   "root": str(SKILL.parent)}))
            return
        self.reply(STATE["status"])

    def do_POST(self):
        if self.headers.get("Origin") or self.path != "/run":
            self.reply("local commands only", 403)
            return
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8", "replace").strip()
        STATE["last"] = time.time()
        if body == "stop":
            if STATE["engine"] is not None:
                with STATE["engine"].lock:
                    pass
            self.reply("arkd stopped\n")
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        eng = STATE["engine"]
        if eng is None:
            if STATE["status"].startswith("error") and body == "retry":
                STATE["status"] = "starting"
                threading.Thread(target=boot, daemon=True).start()
            self.reply(f"arkd not ready: {STATE['status']}", 503)
            return
        meter = self.headers.get("X-Rhodes-Measure") == "1" and not os.environ.get("ARKFAST_OFFLINE")
        _input_meter.first = None if meter else 0
        try:
            with eng.lock:
                runner = Runner(eng)
                runner._frame_meter = bool(meter and body == "see")
                link = self.headers.get("X-Rhodes-Frame", "")
                if meter and re.fullmatch(r"[0-9]{1,20}", link):
                    runner._frame_link = link
                try:
                    out = runner.run(body)
                except Exception as e:
                    eng._settled_ui = None
                    log("run error", traceback.format_exc())
                    out = "\n".join(runner.out + [f"ERROR {type(e).__name__}: {e}"])
            first = _input_meter.first
        finally:
            _input_meter.first = 0
        self.reply(out + "\n", first_input=first, read_us=getattr(runner, "_read_us", None))


def gtimer_sampler():
    """Keeps the built-in game timer fed between commands: while a battle is being read (a battle command in the
    last 20 s, or the battle HUD seen in the last 20 s) it takes a screenshot about 6 times a second and reads the
    pause / speed buttons from it (no OCR, no input, e.frame untouched).  Commands always go first: it only works
    when the engine lock is free."""
    import arkclock
    warned = False
    touch_off = os.environ.get("ARKFAST_TOUCH", "1") == "0"
    while True:
        time.sleep(0.15)
        try:
            e = STATE["engine"]
            if e is None or e.frozen is not None:
                time.sleep(0.5)
                continue
            now = time.time()
            cmd = getattr(e, "gt_until", 0.0)             # 20 s after the last battle command
            if now > cmd and (now > getattr(e, "gt_seen", 0.0) + 20.0 or now > cmd + 600.0):
                rd = getattr(e, "touch_reader", None)
                if rd is not None and rd.is_alive() and now > cmd + 180.0 and now > getattr(e, "gt_seen", 0.0) + 180.0:
                    rd.stop()                             # three minutes without a battle: stop listening to touches
                time.sleep(0.35)                          # no battle around (or nobody has asked about it for 10 min)
                continue
            if not touch_off:
                try:
                    import arktouch
                    arktouch.ensure(e)                    # the user's own touches, while a battle is being read
                except Exception:
                    pass
            ck = getattr(e, "dp_clock", None)
            tm = getattr(ck, "timer", None) if ck is not None else None
            if tm is None or (tm.t is not None and now - tm.t < 0.12):
                continue
            if tm.state == "暂停" and now - tm.t < 0.5:
                continue                                  # paused: twice a second is plenty
            if not e.lock.acquire(timeout=0.02):
                continue
            try:
                if e.frozen is not None:
                    continue
                job = e.controller.post_screencap()
                job.wait()
                img = job.get()
                if img is not None and img.shape[0] == H and img.shape[1] == W:
                    arkclock.tick(e, img, time.time())
            finally:
                e.lock.release()
        except Exception as ex:
            if not warned:
                warned = True
                log("gtimer sampler:", ex)
            time.sleep(1.0)


def serve():
    HOME.mkdir(parents=True, exist_ok=True)
    class OneServer(ThreadingHTTPServer):
        allow_reuse_address = False      # on Windows, address reuse would let two daemons share the port
        daemon_threads = True

    try:
        server = OneServer(("127.0.0.1", PORT), Handler)
    except OSError as ex:
        log("another arkd already owns the port; exiting", ex)
        return
    threading.Thread(target=boot, daemon=True).start()
    try:
        idle = float(os.environ.get("ARKFAST_IDLE_HOURS") or 8) * 3600   # no /run request for this long: exit
    except ValueError:
        idle = 8 * 3600

    def reaper():
        gone = 0
        while True:
            time.sleep(60)
            e = STATE["engine"]
            if e is not None and getattr(e, "maa_log", False):
                prune_maa_logs(e.maa_log_dir, e.maa_log_keep)
            gone = 0 if HOME.is_dir() else gone + 1
            if gone >= 2:          # the home was deleted (e.g. a session's scratch folder was cleaned up)
                why = f"home {HOME} is gone"
            elif time.time() - STATE["last"] > idle:
                why = f"idle {idle / 3600:g} h"
            else:
                continue
            log("exiting:", why)
            STATE["exit"] = why
            server.shutdown()
            return
    threading.Thread(target=reaper, daemon=True).start()
    if not os.environ.get("ARKFAST_OFFLINE") and os.environ.get("ARKFAST_GTIMER", "1") != "0":
        threading.Thread(target=gtimer_sampler, daemon=True).start()
    log("serving on", PORT)
    server.serve_forever()
    if STATE.get("exit"):
        # an idle / orphaned daemon must really go away, even if a native MaaFW thread would block interpreter exit
        server.server_close()
        os._exit(0)


def spawn():
    HOME.mkdir(parents=True, exist_ok=True)
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    cmd = [str(pyw if pyw.exists() else exe), str(Path(__file__).resolve()), "serve"]
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    try:
        subprocess.Popen(cmd, creationflags=flags | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0), **kw)
    except OSError:
        subprocess.Popen(cmd, creationflags=flags, **kw)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if mode == "spawn":
        spawn()
    elif mode == "serve":
        serve()
    else:
        print("arkd.py [serve|spawn]")
