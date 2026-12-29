"""黑流助手 · desktop front end (tkinter/ttk, no extra dependencies).

    python app.py              open the app
    python app.py --selftest   offline UI self-test (window withdrawn, dialogs suppressed): a mock worker
                               stands in for session.py; no emulator, no arkd, no game input

The app never talks to the emulator itself.  Every game action goes through

    python -u -B -X utf8 desktop_app/session.py start|restart|check|navigate <absolute session folder>

with the settings in <folder>/request.json.  Stopping = touching <folder>/stop (session.py checks it before every
observation / input).  Output is read on a worker thread and delivered to Tk through a queue, so the UI never blocks.
"""
from __future__ import annotations

import json
import os
import queue
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SESSION_PY = HERE / "session.py"
DB_PATH = ROOT / "blackflow.db"
LIVE_STATE = ROOT / "pilot_live" / "state" / "run_state.json"
PILOT_CONFIG = ROOT / "pilot_live" / "config.json"
DATA = HERE / "userdata"
ARKFAST = Path.home() / ".arkfast"
LIVE_PORT = 17317
APP_NAME = "黑流助手"

# Only used when session.py cannot be imported (the UI still opens, but every action is blocked).
FALLBACK_DEFAULTS = dict(squad="多边贸易分队", difficulty="auto", ending="I", runs=1, bank_mode="guide",
                         bank_cash_target=15, bank_keep_balance=30, record=False, lifegame=False, rewards=True,
                         recruit_system="auto", angelina_f1_auto=True, civ_combo_supplies=False,
                         llm_mode="rules", llm_model="", llm_port=11434)
LLM_MODES = {
    "rules": ("内置规则", "按分队和目标结局做决定，新局不调用模型。"),
    "agent": ("宿主 Agent", "让当前对话里的 Agent 读地图和攻略。请在客户端选模型，整局留在同一条对话里。"),
    "local": ("本地模型", "用本机模型做决定。服务需支持 127.0.0.1 上的 /v1/chat/completions。"),
    "responses": ("连续会话 API", "用同一段对话接着做决定。本机服务需支持 127.0.0.1 上的 /v1/responses。"),
}
LOCAL_MODES = ("local", "responses")
COMBO_SQUAD = "文明开化分队"       # 「为蓝图Ⅱ＋Ⅳ连打备货」 only means something for this squad and target II / IV
COMBO_ENDINGS = ("II", "IV")
# 作战体系 (key, label, description); session.RECRUIT_SYSTEMS replaces this when the backend loads.
_MIDGAME_NOTE = "三层起优先补齐塔露拉、冻河和诺威尔。"
FALLBACK_SYSTEMS = [("auto", "通用", "按分队策略开局。" + _MIDGAME_NOTE),
                    ("talulah", "塔露拉火雨", "塔露拉开局，医者典训优先给诺威尔。" + _MIDGAME_NOTE),
                    ("angelina", "予愿安洁莉娜", "优先招募和进阶予愿安洁莉娜。" + _MIDGAME_NOTE),
                    ("wang", "望", "优先招募和进阶望。" + _MIDGAME_NOTE),
                    ("mechanic", "机械师", "优先招募和进阶机械师。" + _MIDGAME_NOTE)]
SYSTEM_HINT = "作战体系和分队可以分开选。这里只调整开局和招募，不改游戏内设置。"
PINNED_SQUADS = ["多边贸易分队", "文明开化分队"]
ENDINGS = ["auto", "I", "II", "III", "IV"]
BANK_MODES = [("guide", "按攻略", "不取钱。只有到第 6 层、满足金乌攻略的条件时才存 30 锭。"),
              ("reserve", "按目标存取", "购物后，随身多出的锭存进银行，不足时尽量补齐。取钱后仍会留足银行保留额。"),
              ("off", "不使用", "本次探索不存钱，也不取钱。")]
ACTION_NAMES = {"start": "开始 / 继续", "restart": "放弃并重开", "check": "只读检测", "navigate": "前往肉鸽主页"}
DEFAULT_REQUEST_ACTIONS = ("navigate", "check")     # these never need valid exploration settings
EXIT_TEXT = {0: ("done", "已完成", "会话正常结束。"),
             20: ("stopped", "已停止", "要接着玩这局，点「开始 / 继续」。"),
             4: ("attention", "需要处理", "助手已停下。请到运行日志里查看「需要处理」一行。"),
             10: ("attention", "交给你操作", "请在模拟器里完成这一步，然后点「开始 / 继续」。"),
             2: ("attention", "已暂停", "已满足停止条件，或已达到本次的步数上限。"),
             3: ("attention", "被拦截", "这一步没通过安全检查。运行日志里有具体原因。"),
             5: ("attention", "核验失败", "操作后的画面和预期不符。请先核对模拟器画面和运行日志。"),
             64: ("attention", "参数错误", "助手没有接受这组设置。请检查选项和运行日志。")}

# ---------------------------------------------------------------------------------------------- palette
C = dict(side="#17332c", side_hi="#21453b", side_sel="#2b5a4c", side_fg="#e6efe9", side_mute="#8fb0a3",
         bg="#f3f5f2", card="#ffffff", line="#dfe5e0", fg="#1c2a25", mute="#68766f", accent="#2e7d5b",
         accent_hi="#256a4c", accent_soft="#e3f1e9", danger="#b0413e", danger_soft="#f8e5e4", warn="#b7791f",
         warn_soft="#fbf0dc", info="#2f6690", info_soft="#e2edf6", log_bg="#fbfcfa")
STATUS_STYLE = {  # key -> (pill bg, pill fg)
    "idle": ("#e8ece9", C["mute"]), "busy": (C["info_soft"], C["info"]), "running": (C["accent_soft"], C["accent"]),
    "manual": (C["warn_soft"], C["warn"]), "stopping": (C["warn_soft"], C["warn"]),
    "decision": (C["info_soft"], C["info"]),
    "done": (C["accent_soft"], C["accent"]), "stopped": ("#e8ece9", C["fg"]),
    "attention": (C["danger_soft"], C["danger"])}


# ---------------------------------------------------------------------------------------------- interface helpers
class Backend:
    """The worker's real settings interface (session.py): DEFAULTS, squads(), difficulty_levels(), settings().

    Importing session.py only imports the pilot package; it does not connect to anything.  If the import fails
    the UI still opens with fallback values, but `error` is set and every action is refused."""

    def __init__(self, module=None, error: str = ""):
        self.module = module
        self.error = error
        try:
            self.defaults = dict(module.DEFAULTS) if module else dict(FALLBACK_DEFAULTS)
            self.squads = list(module.squads()) if module else load_squads()[0]
            self.levels = [str(x) for x in module.difficulty_levels()] if module else []
            self.systems = [tuple(x) for x in getattr(module, "RECRUIT_SYSTEMS", FALLBACK_SYSTEMS)] if module \
                else list(FALLBACK_SYSTEMS)
        except Exception as exc:  # noqa: BLE001 - a broken backend must not stop the window from opening
            self.module, self.error = None, f"{type(exc).__name__}: {exc}"
            self.defaults, self.squads, self.levels = dict(FALLBACK_DEFAULTS), load_squads()[0], []
            self.systems = list(FALLBACK_SYSTEMS)

    @classmethod
    def load(cls) -> "Backend":
        try:
            if str(HERE) not in sys.path:
                sys.path.insert(0, str(HERE))
            import session  # noqa: PLC0415
            return cls(session)
        except Exception as exc:  # noqa: BLE001
            return cls(None, f"{type(exc).__name__}: {exc}")

    @property
    def ok(self) -> bool:
        return self.module is not None and not self.error

    def settings(self, values: dict) -> dict:
        if not self.ok:
            raise ValueError(f"无法加载会话程序（session.py）：{self.error}")
        try:
            return self.module.settings(dict(values))
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 - e.g. the database is locked / missing
            raise ValueError(f"无法核对设置：{type(exc).__name__}: {exc}") from exc

    def default_request(self) -> dict:
        return self.settings(dict(self.defaults))


def load_squads(db: Path = DB_PATH) -> tuple[list[str], dict[str, str], str]:
    """(names in session.squads() order, name -> description, warning).  Read-only SQLite; descriptions only."""
    try:
        con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
        try:
            rows = con.execute("SELECT name, usage_plain, unlock_cond_desc, band_level FROM rc_squads "
                               "WHERE name IS NOT NULL ORDER BY name, band_level").fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return list(PINNED_SQUADS), {}, f"无法读取分队数据库：{exc}"
    names = sorted({r[0] for r in rows})
    desc: dict[str, str] = {}
    for name, usage, unlock, _lvl in rows:
        if name not in desc:
            text = (usage or "").strip()
            if unlock:
                text += f"\n解锁：{unlock.strip()}"
            desc[name] = text
    return list(dict.fromkeys([*PINNED_SQUADS, *names])), desc, ""


def console_python() -> str:
    """The interpreter for session.py: python.exe next to pythonw.exe so stdout is a real pipe."""
    bundled = ROOT.parent / "runtime" / "python.exe"
    if bundled.is_file():
        return str(bundled)
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        cand = exe.with_name("python.exe")
        if cand.is_file():
            return str(cand)
    return str(exe)


def session_command(action: str, folder: Path) -> list[str]:
    return [console_python(), "-u", "-B", "-X", "utf8", str(SESSION_PY), action, str(folder)]


def write_json(path: Path, d: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def open_path(path: Path) -> bool:
    try:
        os.startfile(str(path))  # type: ignore[attr-defined]
        return True
    except (OSError, AttributeError):
        return False


# ---------------------------------------------------------------------------------------------- session runner
class SessionRunner:
    """One child session.py at a time; output lines and the exit code go to `events` (worker thread)."""

    def __init__(self, events: "queue.Queue", command_factory=session_command):
        self.events = events
        self.command_factory = command_factory
        self.proc: subprocess.Popen | None = None
        self.folder: Path | None = None
        self.action = ""
        self.log_path: Path | None = None
        self._log = None
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, action: str, folder: Path, request: dict) -> None:
        if self.running:
            raise RuntimeError("已有会话在运行")
        folder = folder.resolve()
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / "request.json", request)
        self.folder, self.action = folder, action
        self.log_path = folder / "session.log"
        self._log = self.log_path.open("a", encoding="utf-8")
        self._write_log(f"== {APP_NAME} · {action} · {folder}")
        self._write_log("== request " + json.dumps(request, ensure_ascii=False))
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONUNBUFFERED="1")
        kw = {}
        if os.name == "nt":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0  # SW_HIDE
            kw = dict(creationflags=subprocess.CREATE_NO_WINDOW, startupinfo=si)
        cmd = self.command_factory(action, folder)
        self._write_log("== cmd " + " ".join(cmd))
        self.proc = subprocess.Popen(cmd, cwd=str(HERE), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", env=env, **kw)
        threading.Thread(target=self._pump, args=(self.proc,), daemon=True).start()

    def _write_log(self, text: str) -> None:
        with self._lock:
            if self._log:
                self._log.write(f"{datetime.now():%H:%M:%S} {text}\n")
                self._log.flush()

    def _pump(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            self._write_log(line)
            self.events.put(("line", line))
        proc.stdout.close()
        rc = proc.wait()
        self._write_log(f"== exit {rc}")
        with self._lock:
            if self._log:
                self._log.close()
                self._log = None
        self.events.put(("exit", rc))

    def request_stop(self) -> bool:
        if self.folder is None or not self.running:
            return False
        (self.folder / "stop").touch()
        self._write_log("== stop requested by user")
        return True



# ---------------------------------------------------------------------------------------------- live state
def read_live_state(path: Path) -> dict | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    keep = ("run_id", "updated_at", "ended", "target_ending", "difficulty", "squad_name", "floor", "floor_name",
            "life", "life_max", "shield", "hope", "hope_max", "ingots", "ap", "paused_reason", "last_page_kind", "step")
    return {k: d.get(k) for k in keep}


# ---------------------------------------------------------------------------------------------- the app
class App:
    POLL_MS = 80
    STATE_MS = 2000
    STOP_NOTICE_S = 25        # after this, say the worker may still be saving a recording (never killed)

    def __init__(self, root: tk.Tk, *, data_dir: Path = DATA, command_factory=session_command,
                 live_state: Path = LIVE_STATE, db: Path = DB_PATH, session_py: Path = SESSION_PY,
                 backend: "Backend | None" = None):
        self.root = root
        self.data_dir = Path(data_dir)
        self.live_state_path = Path(live_state)
        self.session_py = Path(session_py)
        self.events: queue.Queue = queue.Queue()
        self.runner = SessionRunner(self.events, command_factory)
        self.backend = backend or Backend.load()
        self.defaults = self.backend.defaults
        self.squads = self.backend.squads
        self.levels = self.backend.levels
        self.systems = self.backend.systems
        _names, self.squad_desc, self.squad_warn = load_squads(Path(db))
        self.last_reason = ""          # most specific failure reason seen in this session's output
        self.nav_step = ""             # latest [入口导航] line
        self.wait_since: float | None = None
        self.prefs_path = self.data_dir / "app_settings.json"
        self.status_key = "idle"
        self.started_at: float | None = None
        self.stop_requested_at: float | None = None
        self.closing = False
        self.runs_done = 0
        self.last_result: dict = {}
        self._state_mtime = None
        self._state_busy = False
        self._models_busy = False
        self._models_revision = 0
        self._bound_mode = None
        self._save_job = None
        self.max_log_lines = 4000

        self._setup_fonts()
        self._setup_style()
        self._build()
        self._load_prefs()
        self.set_status("idle", "空闲")
        self._refresh_buttons()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(self.POLL_MS, self._drain)
        self.root.after(300, self._poll_live_state)
        self.root.after(1000, self._tick)
        if self.squad_warn:
            self.log_line("提示 · " + self.squad_warn, "warn")
        if not self.backend.ok:
            self.log_line("需要处理 · 无法加载 session.py，已暂停游戏操作：" + self.backend.error, "error")
            self.set_status("attention", "无法操作游戏", "session.py 无法加载：" + self.backend.error)

    # ---------------------------------------------------------------- look
    def px(self, n: float) -> int:
        return int(round(n * self.scale))

    def _setup_fonts(self):
        fams = set(tkfont.families(self.root))
        ui = next((f for f in ("Microsoft YaHei UI", "微软雅黑", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC",
                               "Segoe UI") if f in fams), "TkDefaultFont")
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self.f = {
            "base": tkfont.Font(self.root, family=ui, size=10),
            "small": tkfont.Font(self.root, family=ui, size=9),
            "bold": tkfont.Font(self.root, family=ui, size=10, weight="bold"),
            "h1": tkfont.Font(self.root, family=ui, size=17, weight="bold"),
            "h2": tkfont.Font(self.root, family=ui, size=12, weight="bold"),
            "status": tkfont.Font(self.root, family=ui, size=15, weight="bold"),
            "brand": tkfont.Font(self.root, family=ui, size=15, weight="bold"),
            "nav": tkfont.Font(self.root, family=ui, size=11),
            "log": tkfont.Font(self.root, family=ui, size=9),
            "num": tkfont.Font(self.root, family=ui, size=13, weight="bold"),
        }
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(name, self.root).configure(family=ui, size=10)
            except tk.TclError:
                pass
        self.root.option_add("*TCombobox*Listbox.font", self.f["base"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", C["accent"])

    def _setup_style(self):
        st = self.style = ttk.Style(self.root)
        st.theme_use("clam")
        p = self.px
        st.configure(".", background=C["bg"], foreground=C["fg"], font=self.f["base"], bordercolor=C["line"],
                     focuscolor=C["accent"], lightcolor=C["card"], darkcolor=C["line"])
        st.configure("TFrame", background=C["bg"])
        st.configure("Card.TFrame", background=C["card"], relief="solid", borderwidth=1)
        st.configure("Inner.TFrame", background=C["card"])
        for name, bg in (("TLabel", C["bg"]), ("Card.TLabel", C["card"])):
            st.configure(name, background=bg, foreground=C["fg"], font=self.f["base"])
        st.configure("Mute.TLabel", background=C["card"], foreground=C["mute"], font=self.f["small"])
        st.configure("PageMute.TLabel", background=C["bg"], foreground=C["mute"], font=self.f["small"])
        st.configure("H1.TLabel", background=C["bg"], foreground=C["fg"], font=self.f["h1"])
        st.configure("H2.TLabel", background=C["card"], foreground=C["fg"], font=self.f["h2"])
        st.configure("Key.TLabel", background=C["card"], foreground=C["mute"], font=self.f["small"])
        st.configure("Val.TLabel", background=C["card"], foreground=C["fg"], font=self.f["num"])
        for w in ("TCheckbutton", "TRadiobutton"):
            st.configure(w, background=C["card"], foreground=C["fg"], font=self.f["base"], indicatorsize=p(13),
                         indicatormargin=(0, 0, p(8), 0), indicatorbackground=C["card"],
                         indicatorforeground="#ffffff", upperbordercolor="#9fb0a8", lowerbordercolor="#9fb0a8",
                         padding=(0, p(2)))
            st.map(w, indicatorbackground=[("disabled", C["bg"]), ("selected", C["accent"]), ("pressed", C["line"])],
                   upperbordercolor=[("selected", C["accent"])], lowerbordercolor=[("selected", C["accent"])],
                   background=[("active", C["card"])], foreground=[("disabled", C["mute"])])
        for w in ("TCombobox", "TSpinbox", "TEntry"):
            st.configure(w, fieldbackground=C["card"], background=C["card"], foreground=C["fg"],
                         arrowcolor=C["mute"], padding=(p(6), p(4)), bordercolor=C["line"])
            st.map(w, fieldbackground=[("readonly", C["card"]), ("disabled", C["bg"])],
                   foreground=[("disabled", C["mute"])], bordercolor=[("focus", C["accent"])],
                   selectbackground=[("readonly", C["card"])], selectforeground=[("readonly", C["fg"])])
        st.configure("TButton", font=self.f["base"], padding=(p(14), p(7)), background=C["card"], foreground=C["fg"],
                     bordercolor=C["line"], relief="flat")
        st.map("TButton", background=[("disabled", C["bg"]), ("pressed", C["line"]), ("active", "#eef2ef")],
               foreground=[("disabled", "#a7b2ad")])
        st.configure("Primary.TButton", font=self.f["bold"], background=C["accent"], foreground="#ffffff",
                     bordercolor=C["accent"], padding=(p(18), p(9)))
        st.map("Primary.TButton", background=[("disabled", "#a9c8b9"), ("pressed", C["accent_hi"]),
                                              ("active", C["accent_hi"])], foreground=[("disabled", "#f2f7f4")])
        st.configure("Nav.TButton", font=self.f["h2"], background=C["side"], foreground="#ffffff",
                     bordercolor=C["side"], padding=(p(18), p(11)))
        st.map("Nav.TButton", background=[("disabled", "#9db3aa"), ("pressed", C["side_sel"]),
                                          ("active", C["side_hi"])], foreground=[("disabled", "#eef3f0")])
        st.configure("Danger.TButton", foreground=C["danger"], bordercolor="#e6c3c1")
        st.map("Danger.TButton", background=[("disabled", C["bg"]), ("pressed", "#f1d4d2"),
                                             ("active", C["danger_soft"])], foreground=[("disabled", "#cfa9a7")])
        st.configure("Small.TButton", font=self.f["small"], padding=(p(10), p(5)))
        st.configure("Vertical.TScrollbar", background=C["bg"], troughcolor=C["log_bg"], bordercolor=C["log_bg"],
                     arrowcolor=C["mute"], lightcolor=C["bg"], darkcolor=C["bg"])
        st.configure("TSeparator", background=C["line"])

    # ---------------------------------------------------------------- layout
    def _build(self):
        r, p = self.root, self.px
        r.title(f"{APP_NAME} · 沉沦者的黑流树海")
        r.configure(background=C["bg"])
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        self.min_w, self.min_h = min(p(1040), sw - p(40)), min(p(680), sh - p(80))
        r.minsize(self.min_w, self.min_h)
        r.geometry(f"{min(p(1200), sw - p(40))}x{min(p(880), sh - p(90))}+{max(0, (sw - p(1200)) // 2)}+{p(20)}")
        self._icon = self._make_icon()
        try:
            r.iconphoto(True, self._icon)
        except tk.TclError:
            pass
        r.columnconfigure(1, weight=1)
        r.rowconfigure(0, weight=1)

        # sidebar
        side = tk.Frame(r, background=C["side"], width=p(216))
        side.grid(row=0, column=0, sticky="ns")
        side.grid_propagate(False)
        side.columnconfigure(0, weight=1)
        side.rowconfigure(5, weight=1)
        brand = tk.Frame(side, background=C["side"])
        brand.grid(row=0, column=0, sticky="ew", padx=p(20), pady=(p(24), p(4)))
        tk.Label(brand, image=self._icon, background=C["side"]).pack(side="left", padx=(0, p(10)))
        txt = tk.Frame(brand, background=C["side"])
        txt.pack(side="left")
        tk.Label(txt, text=APP_NAME, font=self.f["brand"], fg=C["side_fg"], bg=C["side"]).pack(anchor="w")
        tk.Label(txt, text="沉沦者的黑流树海", font=self.f["small"], fg=C["side_mute"], bg=C["side"]).pack(anchor="w")

        self.pill = tk.Label(side, text="空闲", font=self.f["bold"], padx=p(12), pady=p(5), anchor="w")
        self.pill.grid(row=1, column=0, sticky="ew", padx=p(18), pady=(p(18), p(10)))

        nav = tk.Frame(side, background=C["side"])
        nav.grid(row=2, column=0, sticky="ew", pady=(p(6), 0))
        self.nav_items: dict[str, tk.Label] = {}
        for key, label in (("session", "会话控制"), ("log", "运行日志"), ("diag", "连接诊断")):
            item = tk.Label(nav, text="   " + label, font=self.f["nav"], anchor="w", fg=C["side_fg"], bg=C["side"],
                            padx=p(14), pady=p(10), cursor="hand2")
            item.pack(fill="x")
            item.bind("<Button-1>", lambda _e, k=key: self.show_page(k))
            item.bind("<Enter>", lambda _e, w=item, k=key: w.configure(bg=C["side_sel"] if self.page == k else C["side_hi"]))
            item.bind("<Leave>", lambda _e, w=item, k=key: w.configure(bg=C["side_sel"] if self.page == k else C["side"]))
            self.nav_items[key] = item

        self.btn_guide = ttk.Button(side, text="查攻略", command=self.open_guide)
        self.btn_guide.grid(row=3, column=0, sticky="ew", padx=p(18), pady=(p(16), 0))

        foot = tk.Frame(side, background=C["side"])
        foot.grid(row=6, column=0, sticky="sew", padx=p(20), pady=p(18))
        self.side_session = tk.Label(foot, text="尚未开始会话", font=self.f["small"], fg=C["side_mute"],
                                     bg=C["side"], justify="left", anchor="w", wraplength=p(176))
        self.side_session.pack(anchor="w", fill="x")
        tk.Label(foot, text="黑流树海 · 探索助手", font=self.f["small"], fg=C["side_mute"], bg=C["side"],
                 anchor="w").pack(anchor="w", pady=(p(8), 0))

        # pages
        self.body = ttk.Frame(r)
        self.body.grid(row=0, column=1, sticky="nsew")
        self.body.columnconfigure(0, weight=1)
        self.body.rowconfigure(0, weight=1)
        self.pages = {"session": self._build_session_page(), "log": self._build_log_page(),
                      "diag": self._build_diag_page()}
        self.page = ""
        self.show_page("session")

    def _make_icon(self) -> tk.PhotoImage:
        """A 32 px leaf-in-a-drop mark drawn in code (no asset files)."""
        n = self.px(32)
        img = tk.PhotoImage(master=self.root, width=n, height=n)
        cx, cy, rr = n / 2, n / 2, n / 2 - 0.5
        rows = []
        for y in range(n):
            row = []
            for x in range(n):
                dx, dy = x + 0.5 - cx, y + 0.5 - cy
                inside = dx * dx + dy * dy <= rr * rr
                if not inside:
                    row.append("#17332c")
                    continue
                # a diagonal leaf: two arcs
                u, v = (dx + dy) / n, (dy - dx) / n
                leaf = abs(v) < 0.26 * (1 - (2 * u) ** 2) and abs(u) < 0.42
                vein = abs(v) < 0.018 and abs(u) < 0.36
                row.append("#17332c" if vein else ("#7fd1a6" if leaf else "#2e7d5b"))
            rows.append("{" + " ".join(row) + "}")
        img.put(" ".join(rows))
        return img

    def _card(self, parent, title: str, sub: str = "") -> ttk.Frame:
        p = self.px
        outer = ttk.Frame(parent, style="Card.TFrame", padding=(p(18), p(12)))
        head = ttk.Frame(outer, style="Inner.TFrame")
        head.pack(fill="x", pady=(0, p(8)))
        ttk.Label(head, text=title, style="H2.TLabel").pack(side="left")
        if sub:
            ttk.Label(head, text=sub, style="Mute.TLabel").pack(side="left", padx=(p(10), 0), pady=(p(3), 0))
        inner = ttk.Frame(outer, style="Inner.TFrame")
        inner.pack(fill="both", expand=True)
        outer.inner = inner  # type: ignore[attr-defined]
        return outer

    def _page_head(self, parent, title: str, sub: str):
        p = self.px
        head = ttk.Frame(parent)
        head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, p(14)))
        ttk.Label(head, text=title, style="H1.TLabel").pack(side="left")
        ttk.Label(head, text=sub, style="PageMute.TLabel").pack(side="left", padx=(p(14), 0), pady=(p(8), 0))
        return head

    def _build_session_page(self) -> ttk.Frame:
        p = self.px
        outer = ttk.Frame(self.body, padding=(p(26), p(20), p(10), p(14)))
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)
        head = self._page_head(outer, "会话控制", "设置本次探索的队伍、结局与战斗方式")
        head.grid_configure(padx=(0, p(16)), pady=(0, p(10)))
        sf = self.session_scroll = ScrollFrame(outer, C["bg"])
        sf.grid(row=1, column=0, sticky="nsew")
        page = sf.inner
        page.configure(padding=(0, 0, p(16), 0))
        page.columnconfigure(0, weight=5, uniform="col")
        page.columnconfigure(1, weight=4, uniform="col")

        left = ttk.Frame(page)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, p(14)))
        left.columnconfigure(0, weight=1)
        right = ttk.Frame(page)
        right.grid(row=1, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(2, weight=1)

        # -- squad & goal
        card = self._card(left, "分队、作战体系与目标")
        card.grid(row=0, column=0, sticky="ew")
        g = card.inner
        g.columnconfigure(1, weight=1)
        g.columnconfigure(3, weight=1)
        self.v_squad = tk.StringVar()
        self.v_diff = tk.StringVar()
        self.v_end = tk.StringVar()
        self.v_runs = tk.StringVar()
        self.squad_labels = ["自动选分队", *self.squads]
        ttk.Label(g, text="分队", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=p(4))
        self.cb_squad = ttk.Combobox(g, textvariable=self.v_squad, values=self.squad_labels, state="readonly",
                                     height=20, font=self.f["base"])
        self.cb_squad.grid(row=0, column=1, columnspan=3, sticky="ew", padx=(p(12), 0), pady=p(4))
        self.lbl_squad_desc = ttk.Label(g, text="", style="Mute.TLabel", justify="left", wraplength=p(440))
        self.lbl_squad_desc.grid(row=1, column=1, columnspan=3, sticky="ew", padx=(p(12), 0), pady=(0, p(8)))
        self.v_system = tk.StringVar()
        self.system_labels = [label + ("（默认）" if key == "auto" else "") for key, label, _d in self.systems]
        ttk.Label(g, text="作战体系", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=p(4))
        self.cb_system = ttk.Combobox(g, textvariable=self.v_system, values=self.system_labels, state="readonly",
                                      height=len(self.system_labels), font=self.f["base"])
        self.cb_system.grid(row=2, column=1, columnspan=3, sticky="ew", padx=(p(12), 0), pady=p(4))
        self.lbl_system_desc = ttk.Label(g, text="", style="Mute.TLabel", justify="left", wraplength=p(440))
        self.lbl_system_desc.grid(row=3, column=1, columnspan=3, sticky="ew", padx=(p(12), 0), pady=(0, p(8)))

        def wrap(e):
            for w in (self.lbl_squad_desc, self.lbl_system_desc):
                w.configure(wraplength=max(p(200), e.width - p(80)))
        g.bind("<Configure>", wrap)
        ttk.Label(g, text="难度", style="Card.TLabel").grid(row=4, column=0, sticky="w", pady=p(4))
        self.cb_diff = ttk.Combobox(g, textvariable=self.v_diff, state="readonly", width=10, font=self.f["base"],
                                    values=["自动", *[f"{i} 级" for i in self.levels]])
        self.cb_diff.grid(row=4, column=1, sticky="ew", padx=(p(12), p(18)), pady=p(4))
        ttk.Label(g, text="目标结局", style="Card.TLabel").grid(row=4, column=2, sticky="w", pady=p(4))
        self.cb_end = ttk.Combobox(g, textvariable=self.v_end, state="readonly", width=10, font=self.f["base"],
                                   values=["结局 I", "结局 II", "结局 III", "结局 IV", "自动"])
        self.cb_end.grid(row=4, column=3, sticky="ew", padx=(p(12), 0), pady=p(4))
        ttk.Label(g, text="探索局数", style="Card.TLabel").grid(row=5, column=0, sticky="w", pady=p(4))
        self.sp_runs = ttk.Spinbox(g, from_=1, to=99, textvariable=self.v_runs, width=8, font=self.f["base"])
        self.sp_runs.grid(row=5, column=1, sticky="w", padx=(p(12), 0), pady=p(4))
        ttk.Label(g, text="接着打的这局也算第 1 局", style="Mute.TLabel").grid(
            row=5, column=2, columnspan=2, sticky="w", pady=p(4))

        # -- decisions throughout one exploration
        card = self._card(left, "模型决策")
        card.grid(row=1, column=0, sticky="ew", pady=(p(12), 0))
        g = card.inner
        g.columnconfigure(0, weight=1)
        self.v_llm_mode = tk.StringVar(value="rules")
        self.v_llm_model = tk.StringVar()
        self.v_llm_port = tk.StringVar()
        modes = ttk.Frame(g, style="Inner.TFrame")
        modes.grid(row=0, column=0, sticky="ew")
        modes.columnconfigure(0, weight=1)
        modes.columnconfigure(1, weight=1)
        self.llm_buttons = {}
        for i, (key, (label, _)) in enumerate(LLM_MODES.items()):
            button = ttk.Radiobutton(modes, text=label, value=key, variable=self.v_llm_mode)
            button.grid(row=i // 2, column=i % 2, sticky="w", padx=(0, p(10)), pady=p(2))
            self.llm_buttons[key] = button
        self.lbl_llm_hint = ttk.Label(g, style="Mute.TLabel", justify="left", wraplength=p(410))
        self.lbl_llm_hint.grid(row=1, column=0, sticky="ew", pady=(p(3), 0))
        self.lbl_llm_scope = ttk.Label(g, style="Card.TLabel", justify="left", wraplength=p(410),
                                       text="一局用一个会话。继续旧局会恢复原设置，这里的改动从下一局生效。")
        self.lbl_llm_scope.grid(row=3, column=0, sticky="ew", pady=(p(6), 0))
        def wrap_decisions(event):
            for label in (self.lbl_llm_hint, self.lbl_llm_scope):
                label.configure(wraplength=max(p(200), event.width - p(8)))
        g.bind("<Configure>", wrap_decisions)
        local = self.llm_local = ttk.Frame(g, style="Inner.TFrame")
        local.grid(row=2, column=0, sticky="ew", pady=(p(8), 0))
        local.columnconfigure(1, weight=1)
        ttk.Label(local, text="模型名", style="Card.TLabel").grid(row=0, column=0, sticky="w")
        self.ent_llm_model = ttk.Combobox(local, textvariable=self.v_llm_model, width=14,
                                          font=self.f["base"], state="normal", height=9)
        self.ent_llm_model.grid(row=0, column=1, sticky="ew", padx=(p(10), p(16)))
        ttk.Label(local, text="端口", style="Card.TLabel").grid(row=0, column=2, sticky="w")
        self.ent_llm_port = ttk.Entry(local, textvariable=self.v_llm_port, width=6, font=self.f["base"])
        self.ent_llm_port.grid(row=0, column=3, sticky="ew", padx=(p(10), 0))
        refresh = ttk.Frame(local, style="Inner.TFrame")
        refresh.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(p(6), 0))
        refresh.columnconfigure(1, weight=1)
        self.btn_models = ttk.Button(refresh, text="刷新列表", command=self.refresh_models)
        self.btn_models.grid(row=0, column=0, sticky="w")
        self.lbl_models = ttk.Label(refresh, style="Mute.TLabel", justify="left", wraplength=p(240))
        self.lbl_models.grid(row=0, column=1, sticky="ew", padx=(p(10), 0))
        self.lbl_models.bind("<Configure>", lambda e: self.lbl_models.configure(wraplength=max(p(90), e.width)))

        # -- bank
        card = self._card(left, "银行策略")
        card.grid(row=2, column=0, sticky="ew", pady=(p(12), 0))
        g = card.inner
        g.columnconfigure(1, weight=1)
        g.columnconfigure(3, weight=1)
        self.v_bank = tk.StringVar()
        self.v_cash = tk.StringVar()
        self.v_keep = tk.StringVar()
        rb = ttk.Frame(g, style="Inner.TFrame")
        rb.grid(row=0, column=0, columnspan=4, sticky="w")
        for i, (key, label, _d) in enumerate(BANK_MODES):
            ttk.Radiobutton(rb, text=label, value=key, variable=self.v_bank, command=self._on_bank).grid(
                row=0, column=i, padx=(0, p(22)), pady=p(2))
        self.lbl_bank = ttk.Label(g, text="", style="Mute.TLabel", justify="left", wraplength=p(440))
        self.lbl_bank.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(p(2), p(8)))
        g.bind("<Configure>", lambda e: self.lbl_bank.configure(wraplength=max(p(200), e.width - p(8))), add="+")
        ttk.Label(g, text="随身目标", style="Card.TLabel").grid(row=2, column=0, sticky="w")
        self.sp_cash = ttk.Spinbox(g, from_=0, to=999, textvariable=self.v_cash, width=8, font=self.f["base"])
        self.sp_cash.grid(row=2, column=1, sticky="w", padx=(p(12), p(18)))
        ttk.Label(g, text="银行保留", style="Card.TLabel").grid(row=2, column=2, sticky="w")
        self.sp_keep = ttk.Spinbox(g, from_=0, to=999, textvariable=self.v_keep, width=8, font=self.f["base"])
        self.sp_keep.grid(row=2, column=3, sticky="w", padx=(p(12), 0))
        ttk.Label(g, text="这两个数值以源石锭计，只在「按目标存取」时生效。", style="Mute.TLabel").grid(row=3, column=0, columnspan=4, sticky="w",
                                                                pady=(p(6), 0))

        # -- options
        card = self._card(left, "战斗与局后设置")
        card.grid(row=3, column=0, sticky="ew", pady=(p(12), 0))
        g = card.inner
        self.v_record = tk.BooleanVar()
        self.v_f1_auto = tk.BooleanVar()
        self.v_life = tk.BooleanVar()
        self.v_rewards = tk.BooleanVar()
        self.v_combo = tk.BooleanVar()
        for i, (var, text, hint) in enumerate((
                (self.v_f1_auto, "一层自动战斗", "所有开局都匹配已确认的打法，条件不符就交给你"),
                (self.v_combo, "文明开化 · 为蓝图Ⅱ＋Ⅳ连打备货", "目标 II / IV 时多备沙盘和大飞，不保证连打"),
                (self.v_record, "记录手动战斗", "只录 MuMu 战斗画面，识别核验后删除临时录像"),
                (self.v_rewards, "领取主题奖励", "探索结束后在源流堆栈一键领取"),
                (self.v_life, "局后使用演化算子", "不勾选就保留演化算子"))):
            checkbox = ttk.Checkbutton(g, text=text, variable=var, command=self._schedule_save)
            checkbox.grid(row=i, column=0, sticky="w", pady=p(3))
            if var is self.v_f1_auto:
                self.cb_f1_auto = checkbox
            if var is self.v_combo:
                self.cb_combo = checkbox
            ttk.Label(g, text=hint, style="Mute.TLabel").grid(row=i, column=1, sticky="w", padx=(p(14), 0))

        # -- status (right)
        card = self._card(right, "当前状态")
        card.grid(row=0, column=0, sticky="ew")
        g = card.inner
        g.columnconfigure(0, weight=1)
        self.lbl_status = tk.Label(g, text="空闲", font=self.f["status"], bg=C["card"], fg=C["fg"], anchor="w")
        self.lbl_status.grid(row=0, column=0, sticky="w")
        self.lbl_elapsed = ttk.Label(g, text="", style="Mute.TLabel")
        self.lbl_elapsed.grid(row=0, column=1, sticky="e")
        self.lbl_detail = ttk.Label(g, text="点「开始 / 继续」后，助手会先看当前画面。已有探索时会接着打。",
                                    style="Card.TLabel", justify="left", wraplength=p(360))
        self.lbl_detail.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(p(6), 0))
        g.bind("<Configure>", lambda e: self.lbl_detail.configure(wraplength=max(p(200), e.width - p(8))))
        self.manual_bar = tk.Frame(g, bg=C["warn_soft"], highlightthickness=0)
        self.manual_text = tk.Label(self.manual_bar, text="", bg=C["warn_soft"], fg=C["warn"], font=self.f["bold"],
                                    justify="left", anchor="w", padx=p(12), pady=p(8))
        self.manual_text.pack(fill="x")
        self.lbl_llm_status = ttk.Label(g, style="Mute.TLabel", wraplength=p(320), justify="left")
        self.lbl_llm_status.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(p(8), 0))
        g.bind("<Configure>", lambda e: self.lbl_llm_status.configure(wraplength=max(p(180), e.width - p(8))),
               add="+")

        # -- actions
        card = self._card(right, "操作")
        card.grid(row=1, column=0, sticky="ew", pady=(p(12), 0))
        g = card.inner
        g.columnconfigure(0, weight=1)
        g.columnconfigure(1, weight=1)
        self.btn_nav = ttk.Button(g, text="⌂  前往肉鸽主页", style="Nav.TButton", command=self.on_navigate)
        self.btn_nav.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(g, text="到了黑流树海主页就停，途中可以取消。",
                  style="Mute.TLabel").grid(row=1, column=0, columnspan=2, sticky="w", pady=(p(4), p(10)))
        self.btn_start = ttk.Button(g, text="开始 / 继续", style="Primary.TButton", command=self.on_start)
        self.btn_start.grid(row=2, column=0, columnspan=2, sticky="ew")
        self.btn_restart = ttk.Button(g, text="放弃并重开…", style="Danger.TButton", command=self.on_restart)
        self.btn_restart.grid(row=3, column=0, sticky="ew", pady=(p(10), 0), padx=(0, p(5)))
        self.btn_stop = ttk.Button(g, text="停止 / 取消", command=self.on_stop)
        self.btn_stop.grid(row=3, column=1, sticky="ew", pady=(p(10), 0), padx=(p(5), 0))
        self.btn_check = ttk.Button(g, text="只读检测画面", command=self.on_check)
        self.btn_check.grid(row=4, column=0, sticky="ew", pady=(p(10), 0), padx=(0, p(5)))
        ttk.Button(g, text="打开会话日志", command=self.open_log).grid(row=4, column=1, sticky="ew",
                                                                 pady=(p(10), 0), padx=(p(5), 0))

        # -- run info (live_state)
        card = self._card(right, "本局信息", "上次保存的数据，可能有延迟")
        card.grid(row=2, column=0, sticky="nsew", pady=(p(12), 0))
        g = card.inner
        for c in range(2):
            g.columnconfigure(c, weight=1, uniform="hud")
        self.hud: dict[str, ttk.Label] = {}
        cells = (("floor", "层数"), ("squad", "分队"), ("life", "目标生命"), ("hope", "希望"),
                 ("ingots", "源石锭"), ("diff", "难度 / 结局"))
        for i, (key, label) in enumerate(cells):
            cell = ttk.Frame(g, style="Inner.TFrame")
            cell.grid(row=i // 2, column=i % 2, sticky="nw", pady=(0, p(8)))
            ttk.Label(cell, text=label, style="Key.TLabel").pack(anchor="w")
            v = ttk.Label(cell, text="—", style="Val.TLabel")
            v.pack(anchor="w")
            self.hud[key] = v
        self.lbl_state_meta = ttk.Label(g, text="暂无状态记录", style="Mute.TLabel", justify="left",
                                        wraplength=p(360))
        self.lbl_state_meta.grid(row=3, column=0, columnspan=2, sticky="ew")
        g.bind("<Configure>", lambda e: self.lbl_state_meta.configure(wraplength=max(p(200), e.width - p(8))))

        # -- recent log (bottom, full width)
        card = self._card(page, "最近几条日志")
        card.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(p(12), 0))
        self.recent = tk.Text(card.inner, height=3, font=self.f["log"], bg=C["log_bg"], fg=C["fg"], relief="flat",
                              wrap="none", state="disabled", highlightthickness=0, padx=p(8), pady=p(6),
                              cursor="arrow")
        self.recent.pack(fill="x")
        self._tag_text(self.recent)

        for var in (self.v_squad, self.v_system, self.v_diff, self.v_end, self.v_runs, self.v_cash, self.v_keep,
                    self.v_llm_mode, self.v_llm_model, self.v_llm_port):
            var.trace_add("write", lambda *_: self._schedule_save())
        self.v_llm_mode.trace_add("write", lambda *_: self._on_llm())
        self.v_llm_port.trace_add("write", lambda *_: self._reset_models())
        self.v_squad.trace_add("write", lambda *_: self._on_squad())
        self.v_system.trace_add("write", lambda *_: self._on_system())
        self.v_squad.trace_add("write", lambda *_: self._sync_combo())
        self.v_end.trace_add("write", lambda *_: self._sync_combo())
        return outer

    def _build_log_page(self) -> ttk.Frame:
        p = self.px
        page = ttk.Frame(self.body, padding=(p(26), p(22), p(26), p(20)))
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        head = self._page_head(page, "运行日志", "完整日志保存在会话目录的 session.log")
        bar = ttk.Frame(head)
        bar.pack(side="right")
        self.v_follow = tk.BooleanVar(value=True)
        ttk.Button(bar, text="打开日志文件", style="Small.TButton", command=self.open_log).pack(side="left")
        ttk.Button(bar, text="打开会话目录", style="Small.TButton", command=self.open_session_dir).pack(
            side="left", padx=(p(8), 0))
        ttk.Button(bar, text="复制全部", style="Small.TButton", command=self.copy_log).pack(side="left", padx=(p(8), 0))
        ttk.Button(bar, text="清空显示", style="Small.TButton", command=self.clear_log).pack(side="left", padx=(p(8), 0))
        card = ttk.Frame(page, style="Card.TFrame", padding=1)
        card.grid(row=1, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        self.log = tk.Text(card, font=self.f["log"], bg=C["log_bg"], fg=C["fg"], relief="flat", wrap="word",
                           state="disabled", highlightthickness=0, padx=p(12), pady=p(10), spacing1=p(1),
                           spacing3=p(2), insertbackground=C["fg"])
        self.log.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(card, orient="vertical", command=self.log.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=sb.set)
        self._tag_text(self.log)
        foot = ttk.Frame(page)
        foot.grid(row=2, column=0, sticky="ew", pady=(p(10), 0))
        ttk.Checkbutton(foot, text="自动滚动到最新", variable=self.v_follow, style="Page.TCheckbutton").pack(side="left")
        self.style.configure("Page.TCheckbutton", background=C["bg"])
        self.style.map("Page.TCheckbutton", background=[("active", C["bg"])])
        self.lbl_logpath = ttk.Label(foot, text="", style="PageMute.TLabel")
        self.lbl_logpath.pack(side="right")
        return page

    def _build_diag_page(self) -> ttk.Frame:
        p = self.px
        page = ttk.Frame(self.body, padding=(p(26), p(22), p(26), p(20)))
        page.columnconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)
        self._page_head(page, "连接诊断", "先点「环境自检」，再点「只读检测画面」。")
        card = self._card(page, "本机环境", "只检查文件和本机端口，不会操作游戏。")
        card.grid(row=1, column=0, sticky="ew")
        g = card.inner
        g.columnconfigure(1, weight=1)
        self.diag_rows: dict[str, tuple[tk.Label, ttk.Label]] = {}
        items = (("python", "Python 环境"), ("session", "会话程序"), ("db", "分队数据库"),
                 ("config", "探索配置"), ("arkfast", "识别服务环境"), ("arkd", "识别服务脚本"),
                 ("port", f"识别服务端口 {LIVE_PORT}"), ("state", "探索记录"))
        for i, (key, label) in enumerate(items):
            dot = tk.Label(g, text="●", font=self.f["base"], bg=C["card"], fg=C["line"])
            dot.grid(row=i, column=0, sticky="w", pady=p(3))
            ttk.Label(g, text=label, style="Card.TLabel").grid(row=i, column=0, sticky="w", padx=(p(22), 0))
            val = ttk.Label(g, text="未检查", style="Mute.TLabel")
            val.grid(row=i, column=1, sticky="w", padx=(p(24), 0))
            self.diag_rows[key] = (dot, val)
        bar = ttk.Frame(g, style="Inner.TFrame")
        bar.grid(row=len(items), column=0, columnspan=2, sticky="w", pady=(p(12), 0))
        self.btn_diag = ttk.Button(bar, text="环境自检", style="Primary.TButton", command=self.run_diagnostics)
        self.btn_diag.pack(side="left")
        self.btn_check2 = ttk.Button(bar, text="只读检测画面", command=self.on_check)
        self.btn_check2.pack(side="left", padx=(p(10), 0))
        ttk.Button(bar, text="打开识别服务日志", command=lambda: self._open_or_warn(ARKFAST / "arkd.log")).pack(
            side="left", padx=(p(10), 0))
        ttk.Button(bar, text="打开数据目录", command=lambda: self._open_or_warn(self.data_dir)).pack(
            side="left", padx=(p(10), 0))

        card = self._card(page, "只读检测结果", "只读取 MuMu 画面，不会点击或滑动。")
        card.grid(row=2, column=0, sticky="nsew", pady=(p(12), 0))
        self.lbl_check = ttk.Label(card.inner, text="尚未检测。", style="Card.TLabel", justify="left",
                                   wraplength=p(700))
        self.lbl_check.pack(anchor="w", fill="x")
        card.inner.bind("<Configure>", lambda e: self.lbl_check.configure(wraplength=max(p(300), e.width - p(8))))
        tips = ("连不上时，先检查 MuMu 和明日方舟是否已启动，有没有其他助手在操作模拟器。"
                "首次使用请先运行 1-setup.cmd。仍有问题时，查看 ~/.arkfast/arkd.log。")
        ttk.Label(card.inner, text=tips, style="Mute.TLabel", justify="left", wraplength=p(700)).pack(
            anchor="w", fill="x", pady=(p(12), 0))
        return page

    def _tag_text(self, w: tk.Text):
        w.tag_configure("time", foreground="#9aa7a1")
        w.tag_configure("warn", foreground=C["warn"])
        w.tag_configure("error", foreground=C["danger"], font=self.f["bold"])
        w.tag_configure("manual", foreground=C["warn"], font=self.f["bold"])
        w.tag_configure("ok", foreground=C["accent"])
        w.tag_configure("app", foreground=C["info"])
        w.tag_configure("dim", foreground=C["mute"])

    def show_page(self, key: str):
        if key == self.page:
            return
        for k, frame in self.pages.items():
            if k == key:
                frame.grid(row=0, column=0, sticky="nsew")
            else:
                frame.grid_remove()
        self.page = key
        for k, item in self.nav_items.items():
            sel = k == key
            item.configure(bg=C["side_sel"] if sel else C["side"], fg="#ffffff" if sel else C["side_fg"],
                           text=("▍ " if sel else "   ") + item.cget("text").lstrip("▍ ").strip())

    # ---------------------------------------------------------------- settings <-> widgets
    def _set_widgets(self, s: dict):
        self.v_squad.set(self.squad_labels[0] if s["squad"] == "auto" else s["squad"])
        self.v_diff.set("自动" if s["difficulty"] == "auto" else f"{s['difficulty']} 级")
        self.v_end.set("自动" if s["ending"] == "auto" else f"结局 {s['ending']}")
        self.v_runs.set(str(s["runs"]))
        self.v_bank.set(s["bank_mode"])
        self.v_cash.set(str(s["bank_cash_target"]))
        self.v_keep.set(str(s["bank_keep_balance"]))
        self.v_record.set(bool(s["record"]))
        self.v_f1_auto.set(s.get("angelina_f1_auto") is True)
        self.v_combo.set(s.get("civ_combo_supplies") is True)
        self.v_life.set(bool(s["lifegame"]))
        self.v_rewards.set(bool(s["rewards"]))
        self.v_system.set(self.system_label(s.get("recruit_system", "auto")))
        self.v_llm_model.set(s.get("llm_model", ""))
        self.v_llm_port.set(str(s.get("llm_port", 11434)))
        self.v_llm_mode.set(s.get("llm_mode", "rules"))
        self._on_bank(save=False)
        self._on_squad()
        self._on_system()

    def collect(self) -> dict:
        """The form as session.settings() sees it (the backend's own validation; ValueError on bad input)."""
        squad = self.v_squad.get()
        diff = self.v_diff.get().replace("级", "").strip()
        end = self.v_end.get().replace("结局", "").strip()
        raw = dict(squad="auto" if squad == self.squad_labels[0] else squad,
                   difficulty="auto" if diff == "自动" else diff,
                   ending="auto" if end == "自动" else end,
                   runs=self.v_runs.get().strip(), bank_mode=self.v_bank.get(),
                   bank_cash_target=self.v_cash.get().strip(), bank_keep_balance=self.v_keep.get().strip(),
                   record=bool(self.v_record.get()), angelina_f1_auto=self.v_f1_auto.get(), lifegame=bool(self.v_life.get()),
                   rewards=bool(self.v_rewards.get()), recruit_system=self.system_key(),
                   civ_combo_supplies=bool(self.v_combo.get()),
                   llm_mode=self.v_llm_mode.get(), llm_model=self.v_llm_model.get().strip(),
                   llm_port=self.v_llm_port.get().strip())
        return self.backend.settings({k: v for k, v in raw.items() if k in self.defaults})

    def system_label(self, key: str) -> str:
        keys = [k for k, _l, _d in self.systems]
        return self.system_labels[keys.index(key)] if key in keys else self.system_labels[0]

    def system_key(self) -> str:
        """The selected 作战体系 key; a value that is not in the list is passed on so the backend rejects it."""
        label = self.v_system.get()
        if label in self.system_labels:
            return self.systems[self.system_labels.index(label)][0]
        return label.strip()

    def request_for(self, action: str) -> dict:
        """navigate / check run with the backend defaults: they need no valid exploration settings.
        check still carries the selected 作战体系 (when valid) so the session shows the effective setting."""
        if action in DEFAULT_REQUEST_ACTIONS:
            s = self.backend.default_request()
            if action == "check" and "recruit_system" in s:
                try:
                    s = self.backend.settings(dict(s, recruit_system=self.system_key()))
                except ValueError:
                    pass
            return s
        return self.collect()

    def combo_applies(self) -> bool:
        """The 连打备货 option is usable: squad 文明开化分队 and target ending II / IV (the value itself is kept)."""
        end = self.v_end.get().replace("结局", "").strip()
        return self.v_squad.get() == COMBO_SQUAD and end in COMBO_ENDINGS

    def _sync_combo(self):
        cb = getattr(self, "cb_combo", None)
        if cb is None:
            return
        on = self.combo_applies() and not getattr(self, "_ui_busy", False)
        cb.state(["!disabled"] if on else ["disabled"])

    def _on_squad(self):
        name = self.v_squad.get()
        if name == self.squad_labels[0]:
            text = "开局时，助手会按当前策略选分队。"
        else:
            text = self.squad_desc.get(name) or "暂无这个分队的说明。"
        self.lbl_squad_desc.configure(text=text)

    def _on_system(self):
        key = self.system_key()
        note = next((d for k, _l, d in self.systems if k == key), "")
        self.lbl_system_desc.configure(text=(note + "\n" if note else "") + SYSTEM_HINT)

    def _on_bank(self, save=True):
        mode = self.v_bank.get()
        self.lbl_bank.configure(text=next((d for k, _l, d in BANK_MODES if k == mode), ""))
        editable = mode == "reserve" and not (self.runner.running or self.closing)
        self.sp_cash.configure(state="normal" if editable else "disabled")
        self.sp_keep.configure(state="normal" if editable else "disabled")
        if save:
            self._schedule_save()

    def _on_llm(self):
        mode = self.v_llm_mode.get()
        label, hint = LLM_MODES.get(mode, ("未知", "请选择决策方式。"))
        self.lbl_llm_hint.configure(text=hint)
        self.lbl_llm_status.configure(text=f"新局设置 · {label}")
        self._reset_models()
        if mode in LOCAL_MODES:
            self.llm_local.grid()
        else:
            # An unfinished edit to a hidden field must not block rules or Agent mode.
            port = self.v_llm_port.get().strip()
            if not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535:
                self.v_llm_port.set(str(self.defaults.get("llm_port", 11434)))
            model = self.v_llm_model.get()
            if model and self.backend.ok:
                try:
                    self.backend.module.check_model(model)
                except ValueError:
                    self.v_llm_model.set("")
            self.llm_local.grid_remove()

    def _reset_models(self):
        # Do not query a port until the user clicks Refresh. A delayed reply
        # for the previous port cannot replace the list for the new one.
        self._models_revision += 1
        self.ent_llm_model.configure(values=())
        self.lbl_models.configure(text="手填模型名，或刷新后从列表里选。")

    @staticmethod
    def _list_models(port):
        from guide.model import list_models
        return list_models(port)

    def refresh_models(self):
        if (self._models_busy or self.runner.running or self.closing
                or self.v_llm_mode.get() not in LOCAL_MODES):
            return
        raw = self.v_llm_port.get().strip()
        if not raw.isdecimal() or len(raw) > 5 or not 1 <= int(raw) <= 65535:
            self.lbl_models.configure(text="请输入 1 到 65535 之间的端口号。")
            return
        port, revision = int(raw), self._models_revision
        self._models_busy = True
        self.btn_models.state(["disabled"])
        self.lbl_models.configure(text=f"正在读取 127.0.0.1:{port} 的模型列表…")

        def read():
            try:
                names = self._list_models(port)
                reason = ""
            except (ImportError, ValueError, OSError) as exc:
                names = []
                reason = str(exc)[:100] if isinstance(exc, ValueError) else "无法读取模型列表，请检查本机服务和端口。"
            except Exception:
                names, reason = [], "模型列表格式有误。可以手填模型名。"
            self.events.put(("models", (revision, names, reason)))
        threading.Thread(target=read, daemon=True, name="local-model-list").start()

    def _apply_models(self, revision, names, reason):
        self._models_busy = False
        if not self.runner.running and not self.closing:
            self.btn_models.state(["!disabled"])
        if revision != self._models_revision:
            return
        self.ent_llm_model.configure(values=names)
        self.lbl_models.configure(text=reason or (f"读到 {len(names)} 个模型。请从下拉框选择。" if names
                                                  else "列表为空，也可以手填模型名。"))

    def _load_prefs(self):
        saved = {}
        try:
            saved = json.loads(self.prefs_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        try:
            s = self.backend.default_request()
        except ValueError:
            s = dict(self.defaults)
        prefs = saved.get("settings") or {}
        # Restore the model name before validating a saved local mode, regardless of JSON key order.
        for k in sorted(prefs, key=lambda name: name == "llm_mode"):
            v = prefs[k]
            if k == "ending" and v == "auto" and saved.get("ending_preference_version") != 1:
                continue  # The previous default was auto. Explicit I–IV choices survive migration.
            if k in s:
                try:
                    s = self.backend.settings(dict(s, **{k: v}))
                except ValueError:
                    pass
        if s.get("squad") not in ["auto", *self.squads]:
            s["squad"] = "auto"
        self._set_widgets({**FALLBACK_DEFAULTS, **s})
        geo = saved.get("geometry")
        if isinstance(geo, str) and re.fullmatch(r"\d+x\d+[+-]-?\d+[+-]-?\d+", geo):
            w, h = map(int, re.match(r"(\d+)x(\d+)", geo).groups())
            if w >= self.min_w and h >= self.min_h and w <= self.root.winfo_screenwidth() + 8 \
                    and h <= self.root.winfo_screenheight() + 8:
                self.root.geometry(geo)
                self._geometry = geo
        if saved.get("last_session"):
            self.side_session.configure(text="上次会话\n" + Path(saved["last_session"]).name)
            self.last_session = Path(saved["last_session"])
        else:
            self.last_session = None

    def _schedule_save(self):
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(600, self.save_prefs)

    def save_prefs(self) -> bool:
        self._save_job = None
        try:
            s = self.collect()
        except ValueError:
            return False  # keep the last good file while the user is typing
        if self.root.winfo_ismapped() and self.root.winfo_width() >= self.px(600):
            self._geometry = self.root.winfo_geometry()
        d = {"settings": s, "ending_preference_version": 1, "geometry": getattr(self, "_geometry", None),
             "last_session": str(self.runner.folder or self.last_session or "") or None}
        try:
            write_json(self.prefs_path, d)
        except OSError:
            return False
        return True

    # ---------------------------------------------------------------- actions
    def _new_folder(self, action: str) -> Path:
        """Atomically create a unique session folder (several app windows may start in the same second)."""
        base = self.data_dir / "sessions"
        base.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        while True:
            folder = base / f"{stamp}-{action}-{uuid.uuid4().hex[:8]}"
            try:
                folder.mkdir()
            except FileExistsError:
                continue
            return folder.resolve()

    def launch(self, action: str) -> bool:
        if self.runner.running:
            messagebox.showinfo(APP_NAME, "助手还在运行。请先停止当前会话。", parent=self.root)
            return False
        try:
            s = self.request_for(action)
        except ValueError as exc:
            messagebox.showwarning(APP_NAME, str(exc), parent=self.root)
            return False
        try:
            folder = self._new_folder(action)
            self.runner.start(action, folder, s)
        except (OSError, RuntimeError) as exc:
            self.log_line(f"无法启动会话：{exc}", "error")
            self.set_status("attention", "无法启动", str(exc))
            return False
        self.last_session = folder
        self._bound_mode = None
        if action not in DEFAULT_REQUEST_ACTIONS:
            self.lbl_llm_status.configure(text="正在核对本局的模型设置…")
        self.started_at = time.time()
        self.stop_requested_at = None
        self.runs_done = 0
        self.last_result = {}
        self.last_reason = ""
        self.nav_step = ""
        self.wait_since = None
        self.manual_since = None
        self._reason_prio = 0
        self.log_line(f"—— {ACTION_NAMES.get(action, action)} · 会话目录 {folder}", "app")
        self.side_session.configure(text=f"当前会话\n{folder.name}")
        self.lbl_logpath.configure(text=str(self.runner.log_path))
        title, detail = {"check": ("只读检测中", "正在读取模拟器画面…"),
                         "navigate": ("前往肉鸽主页", "正在连接模拟器。到达黑流树海主页后会自动停下。"),
                         "restart": ("准备中", "正在核对画面。到达黑流树海主页后，将放弃本局并重开。"),
                         "start": ("准备中", "正在连接模拟器，并前往沉沦者的黑流树海…")}.get(
            action, ("准备中", "正在启动…"))
        self.set_status("busy", title, detail)
        if action == "check":
            self.lbl_check.configure(text="检测中…")
        if action not in DEFAULT_REQUEST_ACTIONS:
            self.save_prefs()
        self._refresh_buttons()
        return True

    def on_start(self):
        self.launch("start")

    def on_check(self):
        self.launch("check")

    def on_navigate(self):
        self.launch("navigate")

    def open_guide(self):
        """The CLI reopens the existing local guide server on later clicks."""
        if self.closing or self.btn_guide.instate(["disabled"]):
            return
        self.btn_guide.state(["disabled"])
        self.root.after(1800, lambda: self.btn_guide.state(["!disabled"]))
        self.log_line("正在浏览器里打开本地攻略…", "app")

        def run():
            try:
                command = [console_python(), "-B", "-X", "utf8", str(ROOT.parent / "rhodes.py"), "library"]
                with subprocess.Popen(command, cwd=ROOT.parent, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, encoding="utf-8",
                                      errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
                    _, errors = proc.communicate()
                    if not proc.returncode:
                        return
                    reason = errors.strip().splitlines()[-1] if errors.strip() else f"退出码 {proc.returncode}"
            except OSError as exc:
                reason = str(exc)
            self.events.put(("guide_error", reason))

        threading.Thread(target=run, daemon=True).start()

    def on_restart(self):
        if self.runner.running:
            return
        try:
            s = self.collect()
        except ValueError as exc:
            messagebox.showwarning(APP_NAME, str(exc), parent=self.root)
            return
        if RestartDialog(self, s).result:
            self.launch("restart")

    def on_stop(self):
        if self.runner.request_stop():
            self.stop_requested_at = time.time()
            what = "取消导航" if self.runner.action == "navigate" else "停止"
            self.log_line(f"已请求{what}。助手会在下一步前停下，不会替你退出战斗。", "app")
            detail = ("正在取消本次路线决策，助手会停在当前画面。" if self.status_key == "decision" else
                      "等这一步完成后，助手就会停下。正在进行的战斗会继续。")
            self.set_status("stopping", "正在" + what, detail)
            self._refresh_buttons()

    def _refresh_buttons(self):
        busy = self.runner.running or self.closing
        blocked = busy or not self.backend.ok
        for b in (self.btn_nav, self.btn_start, self.btn_restart, self.btn_check, self.btn_check2):
            b.state(["disabled"] if blocked else ["!disabled"])
        self.btn_stop.state(["!disabled"] if self.runner.running and not self.stop_requested_at
                            and not self.closing else ["disabled"])
        for w in (self.cb_squad, self.cb_system, self.cb_diff, self.cb_end):
            w.configure(state="disabled" if busy else "readonly")
        self.sp_runs.configure(state="disabled" if busy else "normal")
        for w in (*self.llm_buttons.values(), self.ent_llm_model, self.ent_llm_port):
            w.state(["disabled"] if busy else ["!disabled"])
        self.btn_models.state(["disabled"] if busy or self._models_busy else ["!disabled"])
        self.cb_f1_auto.state(["disabled"] if busy else ["!disabled"])
        self._ui_busy = bool(busy)
        self._sync_combo()
        self._on_bank(save=False)

    # ---------------------------------------------------------------- status
    def set_status(self, key: str, title: str, detail: str | None = None):
        self.status_key = key
        bg, fg = STATUS_STYLE.get(key, STATUS_STYLE["idle"])
        self.pill.configure(text="● " + title, bg=bg, fg=fg)
        self.lbl_status.configure(text=title, fg=fg if key not in ("idle", "stopped") else C["fg"])
        if detail is not None:
            self.lbl_detail.configure(text=detail)
        if key == "manual":
            self.manual_bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(self.px(10), 0))
            self._update_manual()
        else:
            self.manual_bar.grid_remove()

    def _tick(self):
        if self.started_at and (self.runner.running or self.status_key in ("busy", "running", "manual", "stopping")):
            sec = int(time.time() - self.started_at)
            self.lbl_elapsed.configure(text=f"已运行 {sec // 3600:d}:{sec // 60 % 60:02d}:{sec % 60:02d}")
            self._update_manual()
        self._ticks = getattr(self, "_ticks", 0) + 1
        if self._ticks % 15 == 0 and getattr(self, "_last_state", None):
            self._apply_state((self._last_state, getattr(self, "_state_file_mtime", None)))
        if self.stop_requested_at and self.runner.running:
            waited = time.time() - self.stop_requested_at
            if waited >= self.STOP_NOTICE_S:
                # never killed: the worker may be stopping the battle recorder / saving its files
                self.lbl_detail.configure(text=f"已等待 {int(waited)} 秒。助手可能还在保存战斗录像。"
                                               "请稍等，助手不会强制结束。")
        self.root.after(1000, self._tick)

    def _update_manual(self):
        if self.status_key != "manual":
            return
        if getattr(self, "manual_since", None):
            m = int(time.time() - self.manual_since)
            self.manual_text.configure(text=f"请在模拟器中完成这场战斗 · 已等待 {m // 60} 分 {m % 60:02d} 秒\n"
                                            "助手等你打完，只看画面，不会点击或滑动。")
        elif self.wait_since:
            m = int(time.time() - self.wait_since)
            self.manual_text.configure(text=f"需要你在模拟器中操作 · 已等待 {m // 60} 分 {m % 60:02d} 秒\n"
                                            + getattr(self, "wait_text", "")[:200])

    # ---------------------------------------------------------------- output handling
    _BATTLE_END = re.compile(r"^\[battle wait\] (ended|left|timeout|error|not_waited|fighter_\w+): ")
    _EXC_LINE = re.compile(r"^(?:[\w.]+\.)?(\w*(?:Error|Exception|Exit)): (.+)$")
    _ARGPARSE = re.compile(r"^[\w.\-]+(?:\.py)?: error: (.+)$")

    def _reason(self, text: str, prio: int):
        """Keep the most specific failure reason: 需要处理 (3) > 入口导航失败 (2) > exception / usage (1)."""
        text = text.strip()
        if text and prio >= getattr(self, "_reason_prio", 0):
            self.last_reason, self._reason_prio = text, prio

    def _busy_title(self) -> str:
        return {"navigate": "前往肉鸽主页", "check": "只读检测中"}.get(self.runner.action, "运行中")

    def handle_line(self, line: str):
        tag = None
        text = line
        m_exc = self._EXC_LINE.match(line.strip())
        m_arg = self._ARGPARSE.match(line.strip())
        if line.startswith("RESULT "):
            try:
                self.last_result = json.loads(line[7:])
                self._apply_hud(self.last_result)
                text = f"探索结果 · {self.last_result.get('outcome')} · {self.last_result.get('message') or ''}"
            except ValueError:
                pass
            tag = "dim"
        elif line.startswith("需要处理"):
            tag = "error"
            reason = line.split("·", 1)[-1].strip()
            self._reason(reason, 3)
            self.set_status("attention", "需要处理", reason)
        elif line.startswith("已停止"):
            tag = "ok"
        elif line.startswith("模型会话"):
            tag = "app"
            parts = [s.strip() for s in line.split("·")]
            if len(parts) >= 4 and parts[1] in LLM_MODES:
                self._bound_mode = parts[1]
                label = LLM_MODES[self._bound_mode][0]
                model = f" · {' · '.join(parts[2:-1])}" if self._bound_mode in LOCAL_MODES else ""
                self.lbl_llm_status.configure(text=f"本局 · {label}{model} · {parts[-1]}")
        elif line.startswith(("等待模型决策", "[等待模型决策]")):
            tag = "app"
            if not self.stop_requested_at:
                agent = (self._bound_mode or self.v_llm_mode.get()) == "agent"
                detail = ("请让同一对话中的 Agent 在项目目录运行 python rhodes.py decision，"
                          "读完地图和攻略后用 python rhodes.py choose 答复。" if agent else
                          "模型正在核对当前画面和攻略。")
                self.set_status("decision", "等待 Agent 答复" if agent else "等待模型决策",
                                detail + "等待时可点「停止 / 取消」。")
        elif line.startswith(("模型已选择", "[模型已选择]")):
            tag = "ok"
            if not self.stop_requested_at:
                self.set_status("running", "运行中", line[:220])
        elif line.startswith("模型决策 · "):
            tag = "app"
            if not self._bound_mode:
                self.lbl_llm_status.configure(text=f"新局设置 · {LLM_MODES[self.v_llm_mode.get()][0]}")
        elif line.startswith("[入口导航]"):
            step = line[len("[入口导航]"):].strip()
            self.nav_step = step
            failed = bool(re.search(r"失败|已取消", step))
            tag = "error" if "失败" in step else "app"
            if failed:
                self._reason(step, 2)
            if self.status_key == "manual" and self.wait_since and not getattr(self, "manual_since", None):
                self.wait_since = None
                self.set_status("busy", self._busy_title())
            if self.status_key in ("busy", "running"):
                self.lbl_detail.configure(text="当前步骤 · " + step[:220])
        elif line.startswith("[等待操作]"):
            todo = line[len("[等待操作]"):].strip()
            tag = "manual"
            self.manual_since = None
            if not self.wait_since:
                self.wait_since = time.time()
            self.wait_text = todo
            self.set_status("manual", "需要你操作",
                            ("当前步骤 · " + self.nav_step[:160] + "\n") if self.nav_step else
                            "请在模拟器里完成这一步，助手会自动继续。")
        elif line.startswith("[一层自动战斗]"):
            tag = "app"
            self.manual_since = self.wait_since = None
            self.set_status("running", "一层自动战斗", line.partition("]")[2].strip())
        elif line.startswith("[handover]") or line.startswith("[handover→fighter]"):
            tag = "manual"
            self.manual_since = time.time()
            self.wait_since = None
            note = line.split("]", 1)[1].strip().splitlines()[0] if "]" in line else ""
            self.set_status("manual", "等待你手动战斗",
                            "这场战斗交给你。结算后助手会自动继续。"
                            + (f"\n{note[:160]}" if note else ""))
        elif self._BATTLE_END.match(line):
            kind = self._BATTLE_END.match(line).group(1)
            tag = "ok" if kind in ("ended", "left") else "warn"
            if self.status_key == "manual" or self.lbl_status.cget("text") == "一层自动战斗":
                self.manual_since = None
                self.set_status("running", "运行中", {"ended": "战斗结束，助手已接手。",
                                                   "left": "已离开编队页，助手继续操作。"}.get(
                    kind, "等待战斗结算时遇到问题：" + line.split(": ", 1)[-1][:160]))
        elif line.startswith("[battle wait]"):
            tag = "dim"
        elif line.startswith("[forever]") and "结束" in line:
            self.runs_done += 1
            tag = "ok"
        elif line.startswith("作战体系设置"):
            tag = "app"
        elif line.startswith("已连接本机 MuMu"):
            tag = "ok"
            self.lbl_check.configure(text=line)
        elif line.startswith(("正在连接", "正在重新连接", "重开 · ")):
            tag = "app"
            if self.status_key == "busy":
                self.lbl_detail.configure(text=line)
        elif line.startswith(("接管当前探索", "开局设置")):
            tag = "app"
            self.set_status("running", "运行中", line)
        elif m_arg:
            tag = "error"
            msg = m_arg.group(1)
            if "invalid choice" in msg and self.runner.action:
                msg = f"当前版本不接受动作「{self.runner.action}」（{msg}）"
            self._reason(msg, 1)
        elif m_exc:
            tag = "error"
            self._reason(f"{m_exc.group(1)}: {m_exc.group(2)}", 1)
        elif line.startswith("Traceback"):
            tag = "error"
        elif re.search(r"警告|失败|错误", line):
            tag = "warn"
        if self.status_key == "busy" and self.runner.action != "check" and not tag and line.strip():
            self.lbl_detail.configure(text=line[:200])
        self.log_line(text, tag, stamp=True)

    def handle_exit(self, rc: int):
        action = self.runner.action
        if self._bound_mode is None:
            self.lbl_llm_status.configure(text=f"新局设置 · {LLM_MODES[self.v_llm_mode.get()][0]}")
        self.manual_since = None
        self.wait_since = None
        if self.closing:
            self.log_line(f"—— 会话结束 · 退出码 {rc}", "dim")
            self.root.after(50, self._finish_close)
            return
        reason = self.last_reason
        if action == "check":
            if rc == 0:
                self.set_status("done", "检测完成", "模拟器已连接，结果见「连接诊断」。")
            else:
                self.set_status("attention", "检测失败", reason or f"会话退出码 {rc}，请查看日志。")
                self.lbl_check.configure(text=reason or f"检测失败（退出码 {rc}）。")
        elif action == "navigate":
            if rc == 0:
                self.set_status("done", "已到达肉鸽主页",
                                "已到黑流树海主页。点「开始 / 继续」开局或接着打。")
            elif rc == 20:
                self.set_status("stopped", "已取消导航", "助手已停下，不会再操作游戏。")
            else:
                self.set_status("attention", "导航未完成", reason or f"会话退出码 {rc}，请查看日志。")
        else:
            key, title, detail = EXIT_TEXT.get(rc, ("attention", "异常退出", f"会话退出码 {rc}，请查看日志。"))
            if rc not in (0, 20) and reason:
                detail = reason
            if rc == 0 and self.runs_done:
                detail += f" 本次完成 {self.runs_done} 局。"
            self.set_status(key, title, detail)
        self.log_line(f"—— 会话结束 · 退出码 {rc}" + (f" · 原因：{reason}" if rc not in (0, 20) and reason else ""),
                      "ok" if rc == 0 else ("warn" if rc == 20 else "error"))
        self.stop_requested_at = None
        self._reason_prio = 0
        self._refresh_buttons()
        self._state_mtime = None

    def log_line(self, text: str, tag: str | None = None, stamp: bool = True):
        now = datetime.now().strftime("%H:%M:%S")
        for w, limit in ((self.log, self.max_log_lines), (self.recent, 3)):
            w.configure(state="normal")
            if stamp:
                w.insert("end", now + "  ", "time")
            w.insert("end", text + "\n", tag or ())
            lines = int(w.index("end-1c").split(".")[0])
            if lines > limit:
                w.delete("1.0", f"{lines - limit}.0")
            w.configure(state="disabled")
        if self.v_follow.get():
            self.log.see("end")
        self.recent.see("end")

    def _drain(self):
        for _ in range(300):
            try:
                kind, val = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "line":
                self.handle_line(val)
            elif kind == "exit":
                self.handle_exit(val)
            elif kind == "state":
                self._apply_state(val)
            elif kind == "diag":
                self._apply_diag(*val)
            elif kind == "guide_error":
                self.log_line(f"无法打开本地攻略。{val}", "error")
            elif kind == "models":
                self._apply_models(*val)
        self.root.after(self.POLL_MS, self._drain)

    # ---------------------------------------------------------------- live state
    def _poll_live_state(self):
        if not self._state_busy:
            try:
                mtime = self.live_state_path.stat().st_mtime
            except OSError:
                mtime = None
            if mtime != self._state_mtime:
                self._state_mtime = mtime
                self._state_busy = True

                def work(path=self.live_state_path, mt=mtime):
                    self.events.put(("state", (read_live_state(path), mt)))
                    self._state_busy = False
                threading.Thread(target=work, daemon=True).start()
        self.root.after(self.STATE_MS, self._poll_live_state)

    def _apply_state(self, item):
        d, mtime = item if isinstance(item, tuple) else (item, None)
        self._state_file_mtime = mtime
        self._last_state = d
        if not d:
            self.lbl_state_meta.configure(text="暂无 探索记录（首次运行后出现）")
            return
        self._apply_hud(d)
        self.hud["squad"].configure(text=d.get("squad_name") or "—")
        diff = "—" if d.get("difficulty") is None else str(d["difficulty"])
        self.hud["diff"].configure(text=f"{diff} / {d.get('target_ending') or '—'}")
        meta = (self._state_age_text(mtime) + f"\n局 {d.get('run_id') or '—'} · 记录于 "
                f"{str(d.get('updated_at') or '—').replace('T', ' ')}")
        if d.get("ended"):
            meta += " · 该局已结束"
        reason = (d.get("paused_reason") or "").strip()
        if reason and not self.runner.running:
            meta += "\n上次停在：" + reason.splitlines()[0][:120]
        self.lbl_state_meta.configure(text=meta)

    def _state_age_text(self, mtime) -> str:
        """Make clear the panel shows pilot's last saved record, not what is on screen right now."""
        if not mtime:
            return "最近记录（时间未知），不代表当前画面"
        age = max(0, int(time.time() - mtime))
        ago = f"{age} 秒前" if age < 60 else (f"{age // 60} 分钟前" if age < 3600 else
                                             (f"{age // 3600} 小时前" if age < 86400 else f"{age // 86400} 天前"))
        if self.runner.running and self.runner.action in ("start", "restart") and age < 180:
            return f"最近记录 · {ago}保存，探索时会更新"
        return f"历史记录 · {ago}写入，不代表当前画面"

    def _apply_hud(self, d: dict):
        def frac(a, b):
            if a is None:
                return "—"
            return f"{a}/{b}" if b else str(a)
        if "floor" in d:
            fl = d.get("floor")
            name = d.get("floor_name")
            self.hud["floor"].configure(text="—" if fl is None else (f"{fl} · {name}" if name else f"第 {fl} 层"))
        if "life" in d:
            self.hud["life"].configure(text=frac(d.get("life"), d.get("life_max")))
        if "ingots" in d:
            self.hud["ingots"].configure(text="—" if d.get("ingots") is None else str(d["ingots"]))
        if "hope" in d:
            self.hud["hope"].configure(text=frac(d.get("hope"), d.get("hope_max")))

    # ---------------------------------------------------------------- diagnostics (local only)
    def run_diagnostics(self):
        self.btn_diag.state(["disabled"])
        for dot, val in self.diag_rows.values():
            dot.configure(fg=C["line"])
            val.configure(text="检查中…")

        def work():
            for key, ok, text in diagnostics(self.backend, self.live_state_path, self.session_py):
                self.events.put(("diag", (key, ok, text)))
            self.events.put(("diag", ("__done__", True, "")))
        threading.Thread(target=work, daemon=True).start()

    def _apply_diag(self, key: str, ok, text: str):
        if key == "__done__":
            self.btn_diag.state(["!disabled"])
            return
        dot, val = self.diag_rows[key]
        dot.configure(fg={True: C["accent"], False: C["danger"], None: C["warn"]}[ok])
        val.configure(text=text, foreground=C["fg"] if ok else (C["danger"] if ok is False else C["warn"]))

    # ---------------------------------------------------------------- log helpers
    def _current_log(self) -> Path | None:
        if self.runner.log_path:
            return self.runner.log_path
        if self.last_session and (self.last_session / "session.log").is_file():
            return self.last_session / "session.log"
        return None

    def open_log(self):
        path = self._current_log()
        if path is None:
            messagebox.showinfo(APP_NAME, "开始会话后才能查看日志。", parent=self.root)
            return
        self._open_or_warn(path)

    def open_session_dir(self):
        folder = self.runner.folder or self.last_session
        self._open_or_warn(folder if folder else self.data_dir / "sessions")

    def _open_or_warn(self, path: Path):
        path = Path(path)
        if not path.exists():
            messagebox.showinfo(APP_NAME, f"尚不存在：\n{path}", parent=self.root)
        elif not open_path(path):
            messagebox.showwarning(APP_NAME, f"无法打开：\n{path}", parent=self.root)

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.log.get("1.0", "end-1c"))

    def clear_log(self):
        for w in (self.log, self.recent):
            w.configure(state="normal")
            w.delete("1.0", "end")
            w.configure(state="disabled")

    # ---------------------------------------------------------------- closing
    def on_close(self):
        if self.closing:
            return
        if self.runner.running:
            if not messagebox.askyesno(APP_NAME, "会话仍在运行。\n停止本会话并退出吗？\n正在进行的战斗会继续。",
                                       parent=self.root):
                return
            self.closing = True
            if not self.stop_requested_at:
                self.stop_requested_at = time.time()
            self.runner.request_stop()
            self.log_line("已请求停止。会话结束后，窗口会自动关闭。", "app")
            self.set_status("stopping", "正在停止并退出", "正在结束会话。保存战斗录像可能需要一点时间。")
            self._refresh_buttons()
            self.root.after(200, self._wait_close)
            return
        self.closing = True
        self._finish_close()

    def _wait_close(self):
        """Keep waiting while the worker is busy (it may be stopping the recorder); the window stays responsive."""
        if not self.runner.running:
            self._finish_close()
            return
        waited = int(time.time() - (self.stop_requested_at or time.time()))
        self.pill.configure(text=f"● 正在退出 · {waited} 秒")
        self.root.after(200, self._wait_close)

    def _finish_close(self):
        if getattr(self, "_closed", False):
            return
        self._closed = True
        self.save_prefs()
        try:
            for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
                self.root.after_cancel(job)
        except tk.TclError:
            pass
        self.root.destroy()


class ScrollFrame(ttk.Frame):
    """A vertically scrollable area; the scrollbar appears only when the content is taller than the view."""

    def __init__(self, parent, bg: str):
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, background=bg, highlightthickness=0, borderwidth=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._on_scroll)
        self.inner = ttk.Frame(self.canvas)
        self._win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._sync)
        self.canvas.bind("<Configure>", self._sync)
        self.canvas.bind_all("<MouseWheel>", self._wheel, add="+")

    def _sync(self, _e=None):
        self.canvas.itemconfigure(self._win, width=self.canvas.winfo_width())
        self.canvas.configure(scrollregion=(0, 0, self.inner.winfo_reqwidth(), self.inner.winfo_reqheight()))

    def _on_scroll(self, lo, hi):
        if float(lo) <= 0.0 and float(hi) >= 1.0:
            self.bar.grid_remove()
        else:
            self.bar.grid(row=0, column=1, sticky="ns")
        self.bar.set(lo, hi)

    def overflow(self) -> bool:
        return self.inner.winfo_reqheight() > self.canvas.winfo_height() + 1

    def _wheel(self, e):
        # only for the widget under the pointer inside this area (the log page's Text scrolls itself)
        if not self.winfo_ismapped() or not str(getattr(e, "widget", "")).startswith(str(self)):
            return
        if self.overflow():
            self.canvas.yview_scroll(int(-e.delta / 120) or (-1 if e.delta > 0 else 1), "units")


class RestartDialog:
    """Explicit confirmation: the checkbox must be ticked before 「确认重开」 is enabled."""

    def __init__(self, app: App, s: dict):
        self.result = False
        p = app.px
        top = self.top = tk.Toplevel(app.root)
        top.withdraw()
        top.title("确认放弃并重开")
        top.configure(background=C["card"])
        top.resizable(False, False)
        top.transient(app.root)
        body = ttk.Frame(top, style="Inner.TFrame", padding=(p(24), p(20)))
        body.pack(fill="both", expand=True)
        tk.Label(body, text="放弃当前探索并重开", font=app.f["h2"], bg=C["card"], fg=C["danger"]).pack(anchor="w")
        squad = "自动选择" if s["squad"] == "auto" else s["squad"]
        system = next((label for k, label, _d in app.systems if k == s.get("recruit_system", "auto")), "通用")
        msg = ("确认后，助手会在黑流树海主页点「放弃本次探索」。本局进度、藏品和源石锭都无法恢复。\n\n"
               "• 战斗还没结束时不能重开。\n"
               "• 如果已经弹出放弃提示，请先在游戏里取消。\n"
               f"• 重开后按当前设置开局：{squad} · 作战体系 {system} · 难度 {s['difficulty']} · 结局 {s['ending']}"
               f" · 共 {s['runs']} 局。")
        ttk.Label(body, text=msg, style="Card.TLabel", justify="left", wraplength=p(440)).pack(anchor="w", pady=(p(10), 0))
        self.v_ok = tk.BooleanVar(value=False)
        ttk.Checkbutton(body, text="我已了解，放弃当前探索", variable=self.v_ok, command=self._toggle).pack(
            anchor="w", pady=(p(16), 0))
        bar = ttk.Frame(body, style="Inner.TFrame")
        bar.pack(fill="x", pady=(p(18), 0))
        self.btn_ok = ttk.Button(bar, text="确认重开", style="Danger.TButton", command=self._ok)
        self.btn_ok.pack(side="right")
        self.btn_ok.state(["disabled"])
        ttk.Button(bar, text="取消", command=top.destroy).pack(side="right", padx=(0, p(10)))
        top.bind("<Escape>", lambda _e: top.destroy())
        top.update_idletasks()
        x = app.root.winfo_rootx() + (app.root.winfo_width() - top.winfo_reqwidth()) // 2
        y = app.root.winfo_rooty() + (app.root.winfo_height() - top.winfo_reqheight()) // 3
        top.geometry(f"+{max(0, x)}+{max(0, y)}")
        hook = getattr(app, "_dialog_hook", None)
        if hook:                       # tests: drive the dialog without ever showing it
            hook(self)
            return
        top.deiconify()
        top.grab_set()
        top.focus_set()
        top.wait_window()

    def _toggle(self):
        self.btn_ok.state(["!disabled"] if self.v_ok.get() else ["disabled"])

    def _ok(self):
        if self.v_ok.get():
            self.result = True
            self.top.destroy()


def diagnostics(backend: "Backend", live_state: Path = LIVE_STATE, session_py: Path = SESSION_PY):
    """(key, ok True/False/None=warning, text) for the local environment; no game input, no emulator access."""
    exe = console_python()
    yield "python", Path(exe).is_file(), f"{exe} · Python {sys.version.split()[0]}"
    if not backend.ok:
        yield "session", False, "session.py 无法加载：" + backend.error
    else:
        try:
            backend.default_request()
            src = session_py.read_text(encoding="utf-8", errors="replace")
            nav = '"navigate"' in src
            lv = backend.levels
            text = (f"默认设置可用 · 难度 {lv[0]}～{lv[-1]} · {len(backend.squads)} 个分队" if lv
                    else "默认设置可用 · 数据库中没有难度等级")
            yield "session", (True if nav and lv else None), text + ("" if nav else " · 当前版本不支持自动导航")
        except ValueError as exc:
            yield "session", False, f"默认设置无法使用：{exc}"
    names, _desc, warn = load_squads()
    yield "db", not warn, warn or f"{DB_PATH.name} · {len(names)} 个分队"
    yield "config", PILOT_CONFIG.is_file(), str(PILOT_CONFIG) if PILOT_CONFIG.is_file() else f"缺少 {PILOT_CONFIG}"
    vpy = ROOT.parent / "runtime" / "python.exe"
    if not vpy.is_file():
        vpy = ARKFAST / "venv" / "Scripts" / "python.exe"
    yield "arkfast", vpy.is_file(), str(vpy) if vpy.is_file() else "缺少 ~/.arkfast/venv。请先运行 1-setup.cmd。"
    script = next((p for p in (ROOT.parent / "recognition/scripts/arkd.py", Path.home() / ".codex/skills/arknights-fast/scripts/arkd.py",
                               Path.home() / ".claude/skills/arknights-fast/scripts/arkd.py") if p.is_file()), None)
    yield "arkd", script is not None, str(script) if script else "找不到 recognition/scripts/arkd.py，请检查项目是否解压完整。"
    try:
        with socket.create_connection(("127.0.0.1", LIVE_PORT), timeout=0.6):
            pass
        yield "port", True, "识别服务已在运行"
    except OSError:
        yield "port", None, "未运行（开始会话时会自动启动）"
    st = read_live_state(live_state)
    if st is None:
        yield "state", None, "暂无记录"
    else:
        yield "state", True, f"局 {st.get('run_id') or '—'} · 更新于 {str(st.get('updated_at') or '—').replace('T', ' ')}"


# ---------------------------------------------------------------------------------------------- entry points
def enable_dpi_awareness():
    if os.name != "nt":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--selftest" in argv:
        return selftest(keep="--keep" in argv)
    enable_dpi_awareness()
    root = tk.Tk()
    try:
        root.tk.call("tk", "useinputmethods", "1")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
    return 0


# ---------------------------------------------------------------------------------------------- offline self-test
# Mock worker speaking the session.py protocol.  The scenario comes from BF_MOCK_SCENARIO (inherited env).
MOCK_SESSION = r'''
import json, os, sys, time
from pathlib import Path
action, folder = sys.argv[1], Path(sys.argv[2])
req = json.loads((folder / "request.json").read_text(encoding="utf8"))
assert folder.is_absolute()
sc = os.environ.get("BF_MOCK_SCENARIO", "battle")
def say(m): print(m, flush=True)
def stopped():
    if sc == "slowstop":
        say("[battle wait] 正在停止战斗录像并保存…"); time.sleep(2.5)
    say("已停止。再次开始可接管当前探索。"); sys.exit(20)
def wait(sec):
    end = time.time() + sec
    while time.time() < end:
        if (folder / "stop").exists():
            stopped()
        time.sleep(0.05)
if sc == "badchoice":
    say("usage: session.py [-h] {start,restart,check} session")
    say("session.py: error: argument action: invalid choice: 'navigate' (choose from start, restart, check)")
    sys.exit(2)
say("正在连接 MuMu，并启动本地识别服务…")
wait(0.2)
if action == "check":
    say("已连接本机 MuMu · 已在黑流树海主页（rogue_main）"); sys.exit(0)
if sc == "nav":
    say("[入口导航] 首页 → goto terminal")
    wait(0.2)
    say("[等待操作] 请在模拟器里关闭公告弹窗，关掉后自动继续")
    wait(0.6)
    say("[入口导航] 终端 → 点「集成战略」")
    wait(0.2)
    say("[入口导航] 已到达 沉沦者的黑流树海 主题主页")
    sys.exit(0)
if sc == "navfail":
    say("[入口导航] 首页 → goto terminal")
    say("[入口导航] 导航到「沉沦者的黑流树海」失败: 主题列表拖动 3 次仍未找到")
    say("Traceback (most recent call last):")
    say("RuntimeError: 导航到「沉沦者的黑流树海」失败: 主题列表拖动 3 次仍未找到")
    say("需要处理 · 导航到「沉沦者的黑流树海」失败: 主题列表拖动 3 次仍未找到")
    sys.exit(4)
if sc == "exc":
    say("Traceback (most recent call last):")
    say('  File "session.py", line 1, in <module>')
    say("ConnectionResetError: [WinError 10054] 远程主机强迫关闭了一个现有的连接")
    sys.exit(1)
if sc in ("long", "slowstop", "navlong"):
    say("[入口导航] 首页 → goto terminal" if sc == "navlong" else "开局设置 · 长会话")
    wait(60); sys.exit(0)
if sc == "fail":
    say("需要处理 · 无法连接 MuMu（模拟）"); sys.exit(4)
if sc == "decision":
    say("等待模型决策 · 待选路线 R1 / R2")
    if req["llm_mode"] == "agent":
        wait(60)
    else:
        wait(0.35)
        say("模型已选择 · R1")
        wait(0.35)
    sys.exit(0)
say("接管当前探索，沿用本局的队伍和难度。")
say("[handover] 编队页：请你自己打 猎犬病原")
wait(0.6)
say("[battle wait] battle scene=in_battle → user")
wait(0.3)
say("[battle wait] ended: 战斗结束 (12 次查看, 40 秒)")
result = {"outcome": "done", "step": 9, "message": "run-end", "floor": 3, "life": 9, "ingots": 12, "hope": 5}
# Mirror the worker's saved state so the polling timer sees the same result.
snapshot = Path(__file__).with_name("run_state.json")
data = json.loads(snapshot.read_text(encoding="utf8"))
snapshot.write_text(json.dumps(dict(data, **result)), encoding="utf8")
say("RESULT " + json.dumps(result))
say("[forever] 第 1 局结束，开始下一局")
sys.exit(0)
'''


def selftest(keep: bool = False) -> int:
    """Drive the real App against the mock worker with the window withdrawn and every dialog suppressed.

    No visible GUI (unless --keep), no emulator, no arkd.  Prints PASS/FAIL lines; returns 0 when all pass."""
    tmp = Path(tempfile.mkdtemp(prefix="blackflow_app_selftest_"))
    mock = tmp / "mock_session.py"
    mock.write_text(MOCK_SESSION, encoding="utf-8")
    state = tmp / "run_state.json"
    write_json(state, {"run_id": "20261127-000000", "updated_at": "2026-11-27T10:00:00", "squad_name": "多边贸易分队",
                       "difficulty": 9, "target_ending": "IV", "floor": 2, "floor_name": "蔓生之野", "life": 10,
                       "life_max": 10, "hope": 4, "hope_max": 17, "ingots": 30, "ended": False})
    old = time.time() - 3 * 3600
    os.utime(state, (old, old))
    cmds: list[list[str]] = []
    dialogs: list[tuple] = []

    def factory(action, folder):
        cmd = [console_python(), "-u", "-B", "-X", "utf8", str(mock), action, str(folder)]
        cmds.append(cmd)
        return cmd

    saved_mb = {n: getattr(messagebox, n) for n in ("showinfo", "showwarning", "showerror", "askyesno")}
    if not keep:
        for n in saved_mb:
            setattr(messagebox, n, lambda *a, _n=n, **k: dialogs.append((_n, a)) or True)
    saved_env = os.environ.get("BF_MOCK_SCENARIO")
    root = tk.Tk()
    if not keep:
        root.withdraw()              # never shown: created and withdrawn before the first update
    app = App(root, data_dir=tmp / "userdata", command_factory=factory, live_state=state)
    app.STOP_NOTICE_S = 0.5
    results: list[tuple[str, bool, str]] = []

    def check(name, cond, info=""):
        results.append((name, bool(cond), info))
        print(("PASS " if cond else "FAIL ") + name + (f" · {info}" if info and not cond else ""), flush=True)

    def pump_until(cond, timeout=10.0):
        end = time.time() + timeout
        while time.time() < end:
            root.update()
            if cond():
                return True
            time.sleep(0.02)
        return False

    def run(action, scenario):
        os.environ["BF_MOCK_SCENARIO"] = scenario
        return app.launch(action)

    def idle():
        # Process exit can precede the queue's exit event. Wait for Tk to unlock the form, too.
        return pump_until(lambda: not app.runner.running and not app._ui_busy and app.events.empty(), 10)

    try:
        root.update()
        check("window stays withdrawn", keep or root.state() == "withdrawn", root.state())
        check("backend loaded (session.py)", app.backend.ok, app.backend.error)
        import session as real
        check("difficulty from session.difficulty_levels()",
              list(app.cb_diff.cget("values")) == ["自动", *[f"{g} 级" for g in real.difficulty_levels()]],
              str(app.cb_diff.cget("values")))
        check("squads from session.squads()", app.squads == real.squads())
        check("defaults are session.DEFAULTS", app.defaults == real.DEFAULTS)
        check("旧设置沿用内置规则", app.collect()["llm_mode"] == "rules" and not app.llm_local.winfo_manager())
        app.llm_buttons["local"].invoke()
        check("本地模型默认端口", app.v_llm_port.get() == "11434" and app.llm_local.winfo_manager() == "grid")
        for model, port in (("", "11434"), ("http://example.invalid", "11434"), ("model", "0"), ("model", "65536")):
            app.v_llm_model.set(model)
            app.v_llm_port.set(port)
            try:
                app.collect()
                valid = True
            except ValueError:
                valid = False
            check(f"拒绝无效本地模型设置 {model!r} {port!r}", not valid)
        app.v_llm_model.set("local/test:7b")
        app.v_llm_port.set("12345")
        check("保存本地模型设置", app.save_prefs())
        app.v_llm_mode.set("rules")
        app._load_prefs()
        local = app.collect()
        check("恢复本地模式、名称和端口", local["llm_mode"] == "local" and
              local["llm_model"] == "local/test:7b" and local["llm_port"] == 12345)
        check("会话配置保留模型设置", real.runtime_config(local)["llm_model"] == local["llm_model"])
        from unittest.mock import patch
        release = threading.Event()
        calls = []

        def fake_models(port):
            calls.append((port, threading.current_thread() is not threading.main_thread()))
            if port == 12345:
                release.wait(2)
                return ["previous"]
            if port == 12347:
                raise ValueError("本机模型服务没响应，请核对端口和服务状态。")
            return ["demo/first", "demo/second"]

        with patch("guide.model.list_models", side_effect=fake_models):
            app.btn_models.invoke()
            app.btn_models.invoke()
            check("刷新时窗口可响应，按钮防连点", app._models_busy and app.btn_models.instate(["disabled"]))
            app.v_llm_port.set("12346")
            release.set()
            check("端口变更后忽略上次的模型列表", pump_until(lambda: not app._models_busy)
                  and not app.ent_llm_model.cget("values") and calls == [(12345, True)])
            app.llm_buttons["responses"].invoke()
            check("连续会话 API 支持手填，切换模式不发请求", len(calls) == 1
                  and app.llm_local.winfo_manager() == "grid" and app.ent_llm_model.instate(["!readonly"])
                  and "/v1/responses" in app.lbl_llm_hint.cget("text"))
            app.btn_models.invoke()
            check("按本机端口异步刷新，保留已填的模型名", pump_until(lambda: not app._models_busy)
                  and calls[-1] == (12346, True)
                  and tuple(app.ent_llm_model.cget("values")) == ("demo/first", "demo/second")
                  and app.v_llm_model.get() == "local/test:7b")
            app.ent_llm_model.current(1)
            check("连续会话 API 保存下拉选中的模型", app.collect()["llm_model"] == "demo/second"
                  and app.save_prefs())
            app.llm_buttons["rules"].invoke()
            app._load_prefs()
            saved_api = app.collect()
            check("恢复连续会话 API 配置", saved_api["llm_mode"] == "responses"
                  and saved_api["llm_model"] == "demo/second" and saved_api["llm_port"] == 12346)
            with patch.dict(os.environ):
                lines = []
                real.configure_decisions(saved_api, tmp, lines.append)
                check("连续会话 API 传递给决策进程", os.environ.get("RHODES_LLM_MODE") == "responses"
                      and os.environ.get("RHODES_LLM_MODEL") == "demo/second"
                      and os.environ.get("RHODES_LLM_PORT") == "12346" and "/v1/responses" in lines[-1])
            app.v_llm_port.set("12347")
            app.btn_models.invoke()
            check("刷新失败仍可手填", pump_until(lambda: not app._models_busy)
                  and "没响应" in app.lbl_models.cget("text") and app.collect()["llm_model"] == "demo/second")
            app.v_llm_port.set("65536")
            app.btn_models.invoke()
            check("错误端口不访问本机服务", len(calls) == 3 and not app._models_busy)
            app.v_llm_port.set("12346")
            rejected = 0
            for name in ("", "sk-invalid", "Bearer invalid", "x" * 257):
                try:
                    real.settings(dict(saved_api, llm_model=name))
                except ValueError:
                    rejected += 1
            check("连续会话 API 拒绝空名、密钥和超长名称", rejected == 4)
        app.llm_buttons["rules"].invoke()
        app.handle_line("模型会话 " + "a" * 32 + " · responses · demo/second · 第 7 轮")
        check("继续旧局显示实际绑定的模型和轮次", "demo/second" in app.lbl_llm_status.cget("text")
              and "第 7 轮" in app.lbl_llm_status.cget("text") and app.collect()["llm_mode"] == "rules")
        app.handle_line("模型会话 " + "b" * 32 + " · agent · 宿主 Agent · 第 8 轮")
        app.handle_line("等待模型决策 · 待选路线 R1 / R2")
        check("恢复旧局时按实际模式提示", "rhodes.py decision" in app.lbl_detail.cget("text"))
        app.llm_buttons["local"].invoke()
        check("本地模型等待状态", run("start", "decision") and pump_until(lambda: app.status_key == "decision"))
        check("等待时锁定模型设置", app.ent_llm_port.instate(["disabled"]) and
              app.ent_llm_model.instate(["disabled"]) and app.llm_buttons["rules"].instate(["disabled"])
              and app.btn_models.instate(["disabled"]))
        check("模型答复后恢复运行", pump_until(lambda: app.status_key == "running" and
              "R1" in app.lbl_detail.cget("text")))
        idle()
        app.llm_buttons["agent"].invoke()
        check("宿主模式不在桌面指定模型", not app.llm_local.winfo_manager()
              and "客户端选模型" in app.lbl_llm_hint.cget("text"))
        check("宿主 Agent 等待提示", run("start", "decision") and pump_until(
              lambda: app.status_key == "decision" and "rhodes.py decision" in app.lbl_detail.cget("text")))
        proc = app.runner.proc
        app.on_stop()
        check("等待 Agent 时可以停止", idle() and app.status_key == "stopped" and proc.returncode == 20)
        app.llm_buttons["rules"].invoke()
        app.v_llm_model.set("")
        app.v_llm_port.set("11434")
        check("一层自动战斗默认开启", app.v_f1_auto.get())
        app.v_f1_auto.set(False)
        check("可关闭一层自动战斗", not app.collect()["angelina_f1_auto"])
        app.v_f1_auto.set(True)
        app.v_squad.set("文明开化分队")
        app.v_diff.set(f"{real.difficulty_levels()[-1]} 级")
        app.v_end.set("结局 III")
        app.v_runs.set("2")
        app.v_bank.set("reserve")
        app._on_bank()
        app.v_cash.set("20")
        app.v_keep.set("40")
        app.v_record.set(False)
        check("作战体系 defaults to 通用", app.v_system.get() == "通用（默认）" and app.system_key() == "auto",
              app.v_system.get())
        check("作战体系 choices = session.RECRUIT_SYSTEMS",
              list(app.cb_system.cget("values")) == ["通用（默认）", "塔露拉火雨", "予愿安洁莉娜", "望", "机械师"]
              and app.systems == [tuple(x) for x in real.RECRUIT_SYSTEMS], str(app.cb_system.cget("values")))
        rows = {w: int(w.grid_info()["row"]) for w in (app.cb_squad, app.cb_system, app.lbl_system_desc,
                                                        app.cb_diff, app.sp_runs)}
        check("作战体系 row between squad and difficulty",
              rows[app.cb_squad] < rows[app.cb_system] < rows[app.lbl_system_desc] < rows[app.cb_diff]
              < rows[app.sp_runs] and app.cb_system.master is app.cb_squad.master, str(rows.values()))
        app.v_system.set("塔露拉火雨")
        check("all builds show midgame recruits", all(_MIDGAME_NOTE in note for _, _, note in app.systems)
              and app.systems == FALLBACK_SYSTEMS, str(app.systems))
        check("talulah note names 诺威尔", "医者典训优先给诺威尔" in app.lbl_system_desc.cget("text")
              and "不改游戏内设置" in app.lbl_system_desc.cget("text"), app.lbl_system_desc.cget("text"))
        s = app.collect()
        check("collect = session.settings(form)",
              s == real.settings(dict(squad="文明开化分队", difficulty=real.difficulty_levels()[-1], ending="III",
                                      runs="2", bank_mode="reserve", bank_cash_target="20",
                                      bank_keep_balance="40", record=False, lifegame=False, rewards=True,
                                      recruit_system="talulah", angelina_f1_auto=True)), str(s))
        app.v_system.set("诺威尔体系")
        try:
            app.collect()
            check("backend rejects an unlisted 作战体系", False)
        except ValueError as exc:
            check("backend rejects an unlisted 作战体系", "作战体系" in str(exc), str(exc))
        app.v_system.set("塔露拉火雨")
        check("amounts editable only for reserve", str(app.sp_cash.cget("state")) == "normal")
        for mode in ("guide", "off"):
            app.v_bank.set(mode)
            app._on_bank()
            check(f"amounts locked for {mode}", str(app.sp_cash.cget("state")) == "disabled"
                  and str(app.sp_keep.cget("state")) == "disabled")
        app.v_bank.set("reserve")
        app._on_bank()
        app.v_runs.set("0")
        try:
            app.collect()
            check("backend rejects runs=0", False)
        except ValueError as exc:
            check("backend rejects runs=0", "探索局数" in str(exc))
        check("live state labelled as history", pump_until(lambda: "历史记录" in app.lbl_state_meta.cget("text"), 5),
              app.lbl_state_meta.cget("text"))

        # navigate works with invalid form settings: it sends the backend defaults
        check("navigate launches with invalid form", run("navigate", "nav"))
        f_nav = app.runner.folder
        req = json.loads((f_nav / "request.json").read_text(encoding="utf-8"))
        check("navigate request = session defaults", req == real.settings(dict(real.DEFAULTS)), str(req))
        check("command: session.py protocol",
              cmds[-1][1:5] == ["-u", "-B", "-X", "utf8"] and cmds[-1][-2:] == ["navigate", str(f_nav)])
        check("session folder unique (uuid)", re.fullmatch(r"\d{8}-\d{6}-navigate-[0-9a-f]{8}", f_nav.name),
              f_nav.name)
        check("bank amounts locked while busy", str(app.sp_cash.cget("state")) == "disabled")
        check("nav step shown", pump_until(lambda: "goto terminal" in app.lbl_detail.cget("text"), 5),
              app.lbl_detail.cget("text"))
        check("[等待操作] → 需要你操作", pump_until(lambda: app.status_key == "manual", 5), app.status_key)
        check("wait banner text", "关闭公告弹窗" in app.manual_text.cget("text") and
              app.manual_bar.winfo_manager() == "grid", app.manual_text.cget("text"))
        check("next nav step leaves wait", pump_until(lambda: app.status_key == "busy", 5), app.status_key)
        idle()
        check("navigate done", app.status_key == "done" and "肉鸽主页" in app.lbl_status.cget("text"),
              app.lbl_status.cget("text"))
        app.v_runs.set("2")

        # navigate cancel
        run("navigate", "navlong")
        f2 = app.runner.folder
        pump_until(lambda: "goto terminal" in app.lbl_detail.cget("text"), 5)
        app.on_stop()
        check("cancel touches stop", (f2 / "stop").exists())
        idle()
        check("navigate cancelled", app.status_key == "stopped" and "取消" in app.lbl_status.cget("text"),
              app.lbl_status.cget("text"))

        # specific reasons first
        run("navigate", "navfail")
        idle()
        check("nav failure shows 需要处理 reason", app.status_key == "attention"
              and "拖动 3 次仍未找到" in app.lbl_detail.cget("text"), app.lbl_detail.cget("text"))
        run("navigate", "badchoice")
        idle()
        check("argparse rejection explained", "不接受动作「navigate」" in app.lbl_detail.cget("text"),
              app.lbl_detail.cget("text"))
        run("start", "exc")
        idle()
        check("exception line is the reason", "ConnectionResetError" in app.lbl_detail.cget("text"),
              app.lbl_detail.cget("text"))
        run("start", "fail")
        idle()
        check("需要处理 on exit 4", app.status_key == "attention" and "无法连接" in app.lbl_detail.cget("text"))

        # start → manual battle → done
        check("start launches", run("start", "battle"))
        f3 = app.runner.folder
        req = json.loads((f3 / "request.json").read_text(encoding="utf-8"))
        check("start request = form", req["squad"] == "文明开化分队" and req["runs"] == 2
              and req["recruit_system"] == "talulah", str(req))
        check("作战体系 locked while running", str(app.cb_system.cget("state")) == "disabled")
        check("运行时锁定本会话的战斗开关", app.cb_f1_auto.instate(["disabled"]))
        check("buttons locked while running", app.btn_nav.instate(["disabled"]) and
              app.btn_start.instate(["disabled"]) and app.btn_stop.instate(["!disabled"]))
        check("manual battle status", pump_until(lambda: app.status_key == "manual" and
                                                 "完成这场战斗" in app.manual_text.cget("text"), 8), app.status_key)
        check("battle end resumes", pump_until(lambda: app.status_key in ("running", "done"), 8), app.status_key)
        idle()
        check("session done", app.status_key == "done", app.status_key)
        check("RESULT updates HUD", app.last_result.get("ingots") == 12 and app.hud["ingots"].cget("text") == "12",
              app.hud["ingots"].cget("text"))
        check("session.log written", "[handover]" in (f3 / "session.log").read_text(encoding="utf-8"))
        prefs = json.loads(app.prefs_path.read_text(encoding="utf-8"))["settings"]
        check("prefs persisted", prefs["squad"] == "文明开化分队" and prefs["recruit_system"] == "talulah", str(prefs))
        check("一层自动战斗开关已保存", prefs.get("angelina_f1_auto") is True)
        check("作战体系 unlocked when idle", str(app.cb_system.cget("state")) == "readonly")

        # check uses defaults too
        app.v_runs.set("0")
        run("check", "battle")
        idle()
        check("check with invalid form", app.status_key == "done" and "黑流树海主页" in app.lbl_check.cget("text"),
              app.lbl_check.cget("text"))
        req = json.loads((app.runner.folder / "request.json").read_text(encoding="utf-8"))
        check("check request carries 作战体系", req == real.settings(dict(real.DEFAULTS, recruit_system="talulah")),
              str(req))
        app.v_runs.set("2")

        # restart dialog never shown in tests; tick required
        app._dialog_hook = lambda dlg: (dlg._ok(), dlg.top.destroy())
        n = len(cmds)
        app.on_restart()
        check("restart needs explicit tick", len(cmds) == n and not app.runner.running)
        texts = []

        def confirm(dlg):
            stack = [dlg.top]
            while stack:
                w = stack.pop()
                stack.extend(w.winfo_children())
                try:
                    texts.append(str(w.cget("text")))
                except tk.TclError:
                    pass
            dlg.v_ok.set(True), dlg._toggle(), dlg._ok()
        app._dialog_hook = confirm
        os.environ["BF_MOCK_SCENARIO"] = "battle"
        app.on_restart()
        check("restart confirmed", cmds[-1][-2] == "restart")
        check("restart dialog names 作战体系", any("作战体系 塔露拉火雨" in x for x in texts), str(texts))
        req = json.loads((app.runner.folder / "request.json").read_text(encoding="utf-8"))
        check("restart request carries 作战体系", req["recruit_system"] == "talulah", str(req))
        idle()
        app._dialog_hook = None

        # stop during recorder cleanup: never killed, notice shown, exits by itself
        run("start", "slowstop")
        pump_until(lambda: app.status_key == "running", 5)
        proc = app.runner.proc
        app.on_stop()
        check("stop notice while worker cleans up",
              pump_until(lambda: "不会强制结束" in app.lbl_detail.cget("text"), 4), app.lbl_detail.cget("text"))
        idle()
        check("slow stop exits 20 by itself", proc.returncode == 20, str(proc.returncode))

        for k in ("log", "diag", "session"):
            app.show_page(k)
            root.update()
        for label, saved in (("old prefs → 通用", {"squad": "文明开化分队", "runs": 3}),
                             ("unknown saved 作战体系 → 通用", {"squad": "文明开化分队", "recruit_system": "bogus"}),
                             ("saved 作战体系 restored", {"squad": "文明开化分队", "recruit_system": "mechanic"})):
            own = app.prefs_path
            app.prefs_path = Path(tempfile.mkdtemp(prefix="prefs_", dir=tmp)) / "app_settings.json"
            write_json(app.prefs_path, {"settings": saved, "geometry": None, "last_session": None})
            try:
                app._load_prefs()
                want = "mechanic" if saved.get("recruit_system") == "mechanic" else "auto"
                check(label, app.system_key() == want and app.collect()["squad"] == "文明开化分队",
                      app.v_system.get())
            finally:
                if app._save_job is not None:
                    root.after_cancel(app._save_job)
                    app._save_job = None
                app.prefs_path = own
        app._load_prefs()
        check("own prefs reloaded", app.system_key() == "talulah", app.v_system.get())
        check("重新打开时恢复一层自动战斗开关", app.v_f1_auto.get())
        check("pages switch", app.page == "session")
        check("no dialog shown", not [d for d in dialogs if d[0] != "askyesno"], str(dialogs))

        # close while busy and slow to stop: keeps waiting, then closes
        run("start", "slowstop")
        pump_until(lambda: app.status_key == "running", 5)
        proc = app.runner.proc
        if keep:
            for n_, f in saved_mb.items():
                setattr(messagebox, n_, f)
            root.deiconify()
            root.mainloop()
            return 0
        app.on_close()
        t0 = time.time()
        while time.time() - t0 < 10 and not getattr(app, "_closed", False):
            try:
                root.update()
            except tk.TclError:
                break
            time.sleep(0.02)
        check("close waited for worker (no kill)", proc.returncode == 20 and time.time() - t0 >= 1.2,
              f"rc={proc.returncode} t={time.time() - t0:.1f}")
        check("window closed after worker exit", getattr(app, "_closed", False))
    finally:
        for n_, f in saved_mb.items():
            setattr(messagebox, n_, f)
        if saved_env is None:
            os.environ.pop("BF_MOCK_SCENARIO", None)
        else:
            os.environ["BF_MOCK_SCENARIO"] = saved_env
        if app.runner.running:
            app.runner.request_stop()
            app.runner.proc.wait(timeout=10)
        try:
            root.destroy()
        except tk.TclError:
            pass
    failed = [r for r in results if not r[1]]
    print(f"\n自检 {len(results) - len(failed)}/{len(results)} 通过 · 临时目录 {tmp}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
