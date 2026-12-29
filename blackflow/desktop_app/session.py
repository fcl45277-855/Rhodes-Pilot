"""Desktop session settings and the bridge to the installed blackflow pilot."""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
from contextlib import closing, contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PILOT = ROOT / "pilot_live"
DATA = HERE / "userdata"
sys.path.insert(0, str(PILOT))
sys.path.insert(1, str(ROOT))
if str(ROOT.parent) not in sys.path:
    sys.path.insert(2, str(ROOT.parent))

if __name__ == "__main__" and sys.argv[1:2] in (["start"], ["resume"], ["restart"]):
    from pilot_cache import prepare
    prepare(PILOT, ROOT.parent / ".runtime" / "pilot-cache")

import pilot
from battlerec import retention
from bfpilot import arkclient, parse, postrun, types as T
from guide.model import check_model
from tools import restart

DEFAULTS = dict(squad="多边贸易分队", difficulty="auto", ending="I", runs=1,
                bank_mode="guide", bank_cash_target=15, bank_keep_balance=30,
                record=False, lifegame=False, rewards=True, recruit_system="auto", angelina_f1_auto=True,
                civ_combo_supplies=False, jibu_norwell_only=False, llm_mode="rules", llm_model="", llm_port=11434)
COMBO_SQUAD = "文明开化分队"
COMBO_ENDINGS = ("II", "IV")

# 作战体系: chosen independently of the squad; PilotConfig.recruit_system through the session's config.json.
# (key, label, description) in display order; keys and labels come from the pilot's own table.
_SYSTEM_NOTES = {"auto": "按分队策略开局。",
                 "talulah": "塔露拉开局，医者典训优先给诺威尔。",
                 "angelina": "优先招募和进阶予愿安洁莉娜。",
                 "wang": "优先招募和进阶望。",
                 "mechanic": "优先招募和进阶机械师。"}
_MIDGAME_NOTE = "三层起优先补齐塔露拉、冻河和诺威尔。"
RECRUIT_SYSTEMS = [(k, T.RECRUIT_SYSTEM_LABELS[k], _SYSTEM_NOTES.get(k, "") + _MIDGAME_NOTE)
                   for k in T.RECRUIT_SYSTEMS]


def system_label(key):
    return T.RECRUIT_SYSTEM_LABELS.get(key, key)


def squads():
    with closing(sqlite3.connect((ROOT / "blackflow.db").as_uri() + "?mode=ro", uri=True)) as db:
        names = [row[0] for row in db.execute("SELECT DISTINCT name FROM rc_squads WHERE name IS NOT NULL ORDER BY name")]
    return list(dict.fromkeys(["多边贸易分队", "文明开化分队", *names]))


def difficulty_levels():
    with closing(sqlite3.connect((ROOT / "blackflow.db").as_uri() + "?mode=ro", uri=True)) as db:
        return [str(row[0]) for row in db.execute(
            "SELECT grade FROM rc_difficulties WHERE mode='NORMAL' ORDER BY grade")]


def settings(values):
    s = {k: values.get(k, v) for k, v in DEFAULTS.items()}
    if s["squad"] not in ["auto", *squads()]:
        raise ValueError("请选择列表中的分队")
    if s["difficulty"] not in ["auto", *difficulty_levels()] or s["ending"] not in ("auto", "I", "II", "III", "IV"):
        raise ValueError("难度或结局无效")
    if s["bank_mode"] not in ("guide", "off", "reserve"):
        raise ValueError("银行策略无效")
    if s["recruit_system"] not in T.RECRUIT_SYSTEMS:
        raise ValueError("请从列表中选择作战体系")
    if s["llm_mode"] not in ("rules", "local", "responses", "agent"):
        raise ValueError("请选择内置规则、本地模型、连续会话 API 或宿主 Agent。")
    model = s["llm_model"]
    s["llm_model"] = "" if isinstance(model, str) and not model.strip() else check_model(model)
    if s["llm_mode"] in ("local", "responses") and not s["llm_model"]:
        raise ValueError("请手填模型名，或点「刷新列表」后从下拉框选择。")
    for k, label, lo, hi in (("runs", "探索局数", 1, 99), ("bank_cash_target", "随身目标", 0, 999),
                             ("bank_keep_balance", "银行保留", 0, 999), ("llm_port", "本地模型端口", 1, 65535)):
        if not str(s[k]).isdecimal() or not lo <= int(s[k]) <= hi:
            raise ValueError(f"{label}须为 {lo}～{hi} 的整数")
        s[k] = int(s[k])
    for k in ("record", "lifegame", "rewards", "angelina_f1_auto", "civ_combo_supplies", "jibu_norwell_only"):
        if type(s[k]) is not bool:
            raise ValueError("开关设置无效")
    return s


def check_settings(folder):
    """The read-only check never needs valid exploration settings: a bad or missing request -> the defaults.
    The effective config is still written to the session folder, as for start / restart."""
    try:
        s = settings(json.loads((folder / "request.json").read_text(encoding="utf-8-sig")))
    except (OSError, ValueError, sqlite3.Error):
        s = dict(DEFAULTS)
    try:
        write_json(folder / "config.json", runtime_config(s))
    except (OSError, ValueError):
        pass
    return s


def write_json(path, d):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def runtime_config(s):
    cfg = json.loads((PILOT / "config.json").read_text(encoding="utf-8-sig"))
    cfg.update({k: s[k] for k in ("bank_mode", "bank_cash_target", "bank_keep_balance")})
    cfg.update(battle_mode="user", manual_battles_only=True, battlerec=s["record"], exact_difficulty=True,
               recruit_system=s["recruit_system"], angelina_f1_auto=s["angelina_f1_auto"],
               jibu_norwell_only=s.get("jibu_norwell_only") is True,
               civ_combo_supplies=bool(s.get("civ_combo_supplies")))
    for key in ("llm_mode", "llm_model", "llm_port"):
        cfg[key] = s.get(key, DEFAULTS[key])
    return cfg


def configure_decisions(s, folder, log):
    """Set the policy inputs in this session process, including its cooperative stop signal."""
    mode, port, model = s["llm_mode"], s["llm_port"], s["llm_model"]
    os.environ.update(RHODES_LLM_MODE=mode, RHODES_LLM_MODEL=model, RHODES_LLM_PORT=str(port),
                      RHODES_LLM_DIR=str(ROOT.parent / ".runtime" / "decisions"),
                      RHODES_LLM_STOP=str(folder.resolve() / "stop"))
    if mode in ("local", "responses"):
        label, path = ("连续会话 API", "responses") if mode == "responses" else ("本地模型", "chat/completions")
        log(f"模型决策 · 新局使用{label} {model}（127.0.0.1:{port}/v1/{path}），续局沿用原设置。")
    elif mode == "agent":
        log("模型决策 · 新局由当前客户端对话里的 Agent 决策，请在客户端选择模型。续局沿用原设置。")
    else:
        log("模型决策 · 新局使用内置规则。已有模型会话的探索会沿用原设置。")


def combo_note(s):
    """One log line for the 文明开化「为蓝图Ⅱ＋Ⅳ连打备货」 option ('' = off)."""
    if not s.get("civ_combo_supplies"):
        return ""
    if s.get("squad") == COMBO_SQUAD and s.get("ending") in COMBO_ENDINGS:
        return "已开启蓝图Ⅱ＋Ⅳ连打备货。助手会多备沙盘、大飞等物资，不保证同局打两个结局。"
    return "这局不备货。蓝图Ⅱ＋Ⅳ连打备货只适用于文明开化分队，且目标须为结局 II 或 IV。"


class Stopped(KeyboardInterrupt):
    pass


def mumu_logs(manager, devices, endpoint):
    """Use only a local instance reporting the same ADB port as this service."""
    if not manager or not re.fullmatch(r"(?:127\.0\.0\.1|localhost):\d+", endpoint or ""):
        return None
    matches = [d for d in devices if str(d.get("adb_port")) == endpoint.split(":")[-1]
               and d.get("is_process_started")]
    if len(matches) != 1:
        return None
    vm = matches[0]
    name = f"MuMuPlayer-{vm.get('android_version')}-{vm.get('index')}"
    if not re.fullmatch(r"MuMuPlayer-\d+(?:\.\d+)*-\d+", name):
        return None
    return Path(manager).parent.parent / "vms" / name / "logs"


def pause_reason(logs):
    """MuMu can keep serving the same frame and acknowledge taps while suspended."""
    if logs is None:
        return ""
    def tail(file, size):
        with file.open("rb") as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - size))
            return stream.read(size)
    status = logs / "vboxmanager.log"
    try:
        if abs(time.time() - status.stat().st_mtime) > 5:
            return ""
        states = re.findall(rb"VboxMachine::GetState[^\r\n]*return = (\w+)",tail(status,4096))
    except OSError:
        return ""
    if not states or states[-1] != b"Paused":
        return ""
    try:
        if b"VERR_VD_DISKFULL" in tail(logs / "shell.log", 262144):
            return f"MuMu 已暂停，日志报告 {logs.drive} 磁盘空间不足。腾出空间并恢复模拟器后可继续原局。"
    except OSError:
        pass
    return "MuMu 虚拟机暂停中，已停止发送操作。恢复模拟器后可继续原局。"


class DesktopClient(arkclient.ArkClient):
    continuous_recording = True
    def __init__(self, cancelled):
        super().__init__("live", port=T.LIVE_PORT, live_flag=True)
        self.cancelled = cancelled
        self.opening_replay_enabled = False
        self.vm_logs = None
        self.vm_check_due = 0.0
        self.review_check_due = time.monotonic() + 15

    def check(self):
        if self.cancelled():
            raise Stopped()
        if self.vm_logs and time.monotonic() >= self.vm_check_due:
            reason = pause_reason(self.vm_logs)
            if reason:
                raise RuntimeError(reason)
            self.vm_check_due = time.monotonic() + 0.5
        if time.monotonic() >= self.review_check_due:
            self.review_check_due = time.monotonic() + 15
            for message in retention.release_ready():
                print(message, flush=True)

    def recording_finished(self, context_file):
        try:
            message = retention.discard_completed(Path(context_file).parent)
        except (OSError, TypeError, RuntimeError, ValueError) as exc:
            message = f"录像清理稍后重试（{exc}）"
        if message:
            print(message, flush=True)

    def post(self, script, timeout=None):
        self.check()
        return super().post(script, timeout)

    def service_status(self):
        self.check()
        try:
            with self._opener.open(self._url("/ping"), timeout=1) as response:
                return response.read(512).decode("utf-8", "replace").strip()
        except (OSError, urllib.error.URLError):
            return ""

    def post_replay(self, *args, **kwargs):
        self.check()
        if not self.opening_replay_enabled:
            raise RuntimeError("本次会话未启用一层自动战斗")
        return super().post_replay(*args, **kwargs)


def connect(client, log):
    status = client.service_status()
    if status == "ready":
        return
    if not status:
        root = Path.home()
        python = ROOT.parent / "runtime" / "python.exe"
        if not python.is_file():
            python = root / ".arkfast/venv/Scripts/python.exe"
        script = next((p for p in (ROOT.parent / "recognition/scripts/arkd.py", root / ".codex/skills/arknights-fast/scripts/arkd.py",
                                   root / ".claude/skills/arknights-fast/scripts/arkd.py") if p.is_file()), None)
        if not python.is_file() or script is None:
            raise RuntimeError("找不到识别服务或 Python 环境。请检查解压目录里的 recognition/scripts/arkd.py，再运行 1-setup.cmd。")
        log("正在连接 MuMu，并启动本地识别服务…")
        env = os.environ.copy()
        env.pop("ARKFAST_OFFLINE", None)
        env["ARKFAST_PORT"] = str(T.LIVE_PORT)
        subprocess.run([str(python), str(script), "spawn"], cwd=str(script.parent), env=env,
                       capture_output=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW, check=True)
    elif status.startswith("error"):
        log("正在重新连接 MuMu…")
        try:
            client.post("retry", timeout=3)
        except arkclient.ArkError as exc:
            # arkd acknowledges a retry with HTTP 503 while it reloads its device.
            if "HTTP 503" not in str(exc):
                raise
    for _ in range(80):
        status = client.service_status()
        if status == "ready":
            return
        if status.startswith("error"):
            break
        time.sleep(.5)
    raise RuntimeError("无法连接 MuMu。请启动安卓实例，等明日方舟进入首页后重新检测。"
                       f"识别服务返回：{status or '无响应'}。")


@contextmanager
def session_lock():
    import msvcrt
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / "active.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("另一个黑流助手窗口正在使用模拟器") from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def restart_run(client, log):
    """Use the pilot's explicit restart sequence, bound to the verified BlackFlow theme."""
    armed = False
    for _ in range(restart.MAX_STEPS):
        raw = client.observe().see.raw
        scene, _, info = restart.lines(raw)
        kind, xy, reason = restart.decide(raw, confirm=True)
        confirmation = "放弃本次探索的确认弹窗" in info
        if confirmation and not armed:
            raise RuntimeError("请先在游戏里取消放弃提示，再回到助手点「放弃并重开」。")
        if scene == "rogue_main" and not confirmation:
            if "主题=沉沦者的黑流树海" not in info:
                raise RuntimeError("未认出黑流树海主题，已停止重开。")
            armed = kind == "tap" and "放弃本次探索" in reason
        elif not confirmation and kind != "wait":
            armed = False
        if confirmation:
            armed = False
        log("重开 · " + reason)
        if kind in ("abandoned", "main_free"):
            return kind
        if kind == "battle":
            raise RuntimeError("战斗仍在进行，请完成战斗后再重开")
        if kind == "wait":
            res = client.run("ready 5")
        elif kind == "tap":
            res = client.run(f"tap {xy[0]},{xy[1]}; ready 3")
        else:
            raise RuntimeError(reason)
        if not res.ok:
            raise RuntimeError("重开中断，请检查模拟器画面。")
    raise RuntimeError("重开时未能回到主题主页或结算页。")


def pilot_args(s, folder, command, *, new_runs=0, choosing_squad=False):
    args = ["--live", "--no-nav", "--battle-mode", "user", "--config", str(folder / "config.json"),
            "--log-dir", str(folder / "pilot"), "-v", command]
    if command == "run":
        if new_runs:
            args += ["--forever", "--new-run", "--max-runs", str(new_runs),
                     "--difficulty", s["difficulty"], "--ending", s["ending"]]
            if s["squad"] != "auto":
                args += ["--squad", s["squad"]]
        else:
            args += ["--until", "run-end"]
            if s["ending"] != "auto" or choosing_squad:
                args += ["--ending", s["ending"]]
            if choosing_squad:
                if s["squad"] != "auto":
                    args += ["--squad", s["squad"]]
        if not s["record"]:
            args += ["--no-recorder"]
    if command == "postrun" or new_runs:
        if not s["lifegame"]:
            args.append("--no-lifegame")
        if not s["rewards"]:
            args.append("--no-theme-rewards")
    return args


def same_opening(page, saved):
    """Match the interrupted pre-run screen to the same unfinished opening."""
    flags = (saved or {}).get("flags", {})
    if page.kind == T.PageKind.DIFFICULTY:
        from bfpilot.policy_opening import parse_difficulty
        view = parse_difficulty(page)
        return bool(saved and saved.get("run_id") and not saved.get("ended") and saved.get("floor") is None
                    and flags.get("_opening_fresh") == saved["run_id"] and page.signature
                    and page.signature == saved.get("last_page_sig") and view.middle_direct
                    and not view.conflict and view.middle not in view.locked and view.select_xy
                    and view.middle == flags.get("difficulty_target"))
    return bool(page.kind == T.PageKind.CARDS and saved and saved.get("run_id") and not saved.get("ended")
                and saved.get("floor") is None and flags.get("_opening_started")
                and flags.get("_opening_fresh") == saved["run_id"]
                and page.signature and page.signature == saved.get("last_page_sig"))


def adopt_squad_opening(page, settings, path):
    """An explicit start at squad selection belongs to a new exploration, even if
    the previous run's credits were dismissed manually. Never reset an opening
    already bound to this run, or infer its difficulty from the previous run."""
    from bfpilot import state as S
    if (page.kind != T.PageKind.CARDS or getattr(page.payload, "step", "") != "选择分队"
            or not any(item.name.endswith("分队") for item in page.payload.options)):
        return False
    prior = S.load_state(str(path), mode="live")
    if (not prior.ended and prior.floor is None and not prior.squad
            and prior.flags.get("_opening_fresh") == prior.run_id):
        return False
    goal = settings["ending"] if settings["ending"] != "auto" else "I"
    fresh = S.new_run(prior, target_ending=goal, mode="live")
    for key in ("squad_override", "target_ending_fixed", "difficulty_target", "sandbox",
                "strong_team", "has_arts_dps", "stable_dps", "has_heavy_blocker"):
        fresh.flags.pop(key, None)
    if settings["difficulty"] != "auto":
        fresh.difficulty = int(settings["difficulty"])
        fresh.flags["difficulty_target"] = fresh.difficulty
        fresh.flags["difficulty_source"] = "requested_at_squad_selection"
    fresh.flags.update(_opening_started=True, _opening_fresh=fresh.run_id)
    S.save_state(fresh, str(path))
    return True


def drive_session(client, s, folder, action, log, invoke, *, saved=None):
    from home_nav import active_battle, ensure_blackflow, observe_page
    if action == "restart" and active_battle(observe_page(client)):
        raise RuntimeError("战斗仍在进行，请完成战斗后再重开")
    try:
        ensure_blackflow(client, log, client.cancelled, route_external=True)
    except RuntimeError:
        client.check()
        raise
    page = observe_page(client)
    if page.kind == T.PageKind.DIFFICULTY:
        if "back" not in page.widgets or not client.run("back; ready 3").ok:
            raise RuntimeError("请先从保密等级页面返回黑流树海主页，再继续。")
        page = observe_page(client)
        if page.kind != T.PageKind.ROGUE_MAIN or not any("主题=沉沦者的黑流树海" in ln for ln in page.info):
            raise RuntimeError("返回后未识别到黑流树海主页，请查看模拟器。")
    pk = postrun.post_kind(page)
    # A player can open a new run, choose its difficulty and return to the
    # theme before handing it over. Read the actual opening before binding
    # a model, otherwise a previous end-credit screen can supply stale state.
    # A failed run can also leave a continue-only card until its settlement is
    # dismissed. Inspect it before deciding whether to resume or start a run.
    if (action == "start" and pk == "rogue_main"
            and (page.payload.unfinished_at == "浅文明之地"
                 or (page.payload.continue_xy and not page.payload.giveup_xy))
            and any("主题=沉沦者的黑流树海" in line for line in page.info)):
        xy = page.payload.continue_xy
        if (not xy or xy == page.payload.giveup_xy or not any(
                a.kind == T.ActKind.ENTER_RUN and a.xy == xy for a in page.actions)):
            raise RuntimeError("未核对到继续探索按钮，当前探索已保留。")
        log("黑流树海显示继续探索，先核对局内进度或上局结算。")
        if not client.run(f"expect 继续探索; tap {xy[0]},{xy[1]}; ready 5").ok:
            raise RuntimeError("继续探索结果不明确，未重试。")
        page = observe_page(client)
        for _ in range(4):
            if page.kind not in (T.PageKind.UNKNOWN, T.PageKind.ROGUE_MAIN):
                break
            client.run("ready 2")
            page = observe_page(client)
        if page.kind in (T.PageKind.UNKNOWN, T.PageKind.ROGUE_MAIN):
            raise RuntimeError("继续探索后无法确认页面，未重复点击。")
        pk = postrun.post_kind(page)
    outside = pk in postrun.POSTRUN_ENTRY
    resume = not outside and (pk != "rogue_main" or postrun.parse_main(page).unfinished)
    if action == "resume" and (not resume or (pk != "rogue_main" and page.kind in
                                               (T.PageKind.UNKNOWN, T.PageKind.DIFFICULTY, T.PageKind.CARDS)
                                               and not same_opening(page, saved))):
        raise RuntimeError("从当前画面看不出是否有未完成的探索，助手已停下。")
    remaining = 1 if action == "resume" else s["runs"]
    if action == "restart":
        if outside or restart_run(client, log) == "abandoned":
            rc = invoke(pilot_args(s, folder, "postrun"))
            if rc:
                return rc
        resume = False
    if resume:
        end_label = "沿用本局目标" if s["ending"] == "auto" else f"结局 {s['ending']}"
        log(f"接管当前探索，沿用本局的队伍和难度 · 作战体系 {system_label(s['recruit_system'])} · {end_label}")
        if s.get("civ_combo_supplies"):
            log("已开启蓝图Ⅱ＋Ⅳ连打备货。助手按本局的分队和目标判断，只有文明开化分队走结局 II 或 IV 才会备货。")
        choosing = page.kind == T.PageKind.CARDS and "分队" in (getattr(page.payload, "step", "") or "")
        if choosing and action == "start" and adopt_squad_opening(page, s, T.LIVE_STATE_PATH):
            log("已从选择分队页建立新局记录，难度先按指定值记录，进图后核对。")
        rc = invoke(pilot_args(s, folder, "run", choosing_squad=choosing))
        if rc:
            return rc
        rc = invoke(pilot_args(s, folder, "postrun"))
        if rc:
            return rc
        remaining -= 1
    if remaining:
        log(f"开局设置 · {s['squad']} · 作战体系 {system_label(s['recruit_system'])} · 难度 {s['difficulty']}"
            f" · 共 {remaining} 局")
        if combo_note(s):
            log(combo_note(s))
        return invoke(pilot_args(s, folder, "run", new_runs=remaining))
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=("start", "resume", "restart", "check", "navigate"))
    ap.add_argument("session", type=Path)
    ap.add_argument("--expected-run-id")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--confirmed-skill-step",type=int)
    group.add_argument("--skip-sent-charge",action="store_true")
    args = ap.parse_args()
    if (args.confirmed_skill_step is not None or args.skip_sent_charge) and args.action != "resume":
        ap.error("只可在恢复暂停的同一局时使用已确认的技能步骤")
    sys.path.insert(0, str(ROOT.parent))
    import rhodes
    from maa_agent.runner import device_lock
    settings_file = Path.home() / ".arkfast/config.json"
    if settings_file.is_file():
        resources = json.loads(settings_file.read_text(encoding="utf-8-sig")).get("maa_resource") or []
        if resources:
            os.environ["BLACKFLOW_MAA_RESOURCE"] = resources if isinstance(resources, str) else resources[0]
    folder = args.session
    client = DesktopClient(lambda: (folder / "stop").exists())
    def log(msg):
        print(msg, flush=True)
    with session_lock(), device_lock():
        if args.action == "resume":
            live = json.loads(Path(T.LIVE_STATE_PATH).read_text(encoding="utf-8-sig"))
            if not args.expected_run_id or live.get("run_id") != args.expected_run_id or live.get("ended"):
                raise RuntimeError("当前探索已结束或编号已变化，未接管")
            if folder.resolve().parent != retention.SESSIONS.resolve():
                raise RuntimeError("这条记录来自另一份助手，请在原目录继续。")
            (folder / "stop").unlink(missing_ok=True)
        if args.action in ("start", "resume", "restart"):
            requested = json.loads((folder / "request.json").read_text(encoding="utf-8-sig"))
            if args.action == "resume":
                from guide import session_state
                if session_state.KEY in live.get("flags", {}):
                    bound = live["flags"][session_state.KEY]
                    session_state.check(bound, live["run_id"])
                    requested.update(llm_mode=bound["mode"], llm_model=bound["model"] or "",
                                     llm_port=bound["port"] or 11434)
            s = settings(requested)
            configure_decisions(s, folder, log)
        try:
            manager = rhodes.manager()
            if manager:
                client.vm_logs = mumu_logs(manager, rhodes.devices(manager),
                                           rhodes.read(rhodes.LOCAL / "device.json").get("address"))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass  # Standalone ADB and other emulator installations have no MuMu state log.
        connect(client, log)
        rhodes.check_service()
        if args.action in ("navigate", "start", "resume", "restart"):
            from harness import ensure_game
            cfg = rhodes.read(settings_file)
            ensure_game(cfg["adb"], cfg["address"], log)
        if args.action == "navigate":
            from home_nav import ensure_blackflow
            try:
                ensure_blackflow(client, log, client.cancelled, hub_only=True)
            except RuntimeError:
                client.check()
                raise
            log("已到达黑流树海主题主页。")
            return 0
        if args.action == "check":
            from home_nav import classify, observe_page, title_start
            page = observe_page(client)
            kind = classify(page)
            hints = {"login": "游戏启动页，可自动唤醒" if title_start(page) else "等待启动按钮或登录验证",
                     "protected": "等待玩家处理验证、交易或未保存的更改",
                     "dismiss": "检测到弹窗或子页面，进入主题前会先核对返回按钮",
                     "outside": "已识别局外页面，可尝试通过菜单进入终端",
                     "loading": "正在连接游戏服务器", "blackflow_main": "已在黑流树海主页",
                     "terminal": "已在终端，可自动进入集成战略", "other_main": "其他主题主页，可切换到黑流树海",
                     "theme_list": "集成战略主题列表", "takeover": "可接管当前局内或结算画面",
                     "unknown": "还没认出当前页面，等画面稳定后再检测"}
            hint = "游戏首页，可自动进入集成战略" if page.scene == "home" else hints.get(kind, page.scene)
            log(f"已连接本机 MuMu · {hint}（{page.scene}）")
            log(f"作战体系设置 · {system_label(check_settings(folder)['recruit_system'])}（只读检测，未改动游戏）")
            return 0
        if folder.resolve().parent == retention.SESSIONS:
            for message in retention.sweep():
                log(message)
        if args.action == "resume" and live.get("target_ending") in ("I", "II", "III", "IV"):
            s["ending"] = live["target_ending"]
        client.opening_replay_enabled = s["angelina_f1_auto"]
        write_json(folder / "config.json", runtime_config(s))
        invoked = False
        def invoke(argv):
            nonlocal invoked
            client.check()
            invoked = True
            result = pilot.main(argv, client_factory=lambda *a, **kw: client)
            client.check()
            return result
        last = rhodes.LOCAL / "last.json"
        prior = rhodes.read(last)
        write_json(last, {"session": str(folder.resolve()), "running": True})
        try:
            if args.confirmed_skill_step is not None or args.skip_sent_charge:
                from bfpilot.replay_resume import resume_skill
                resume_skill(client, args.expected_run_id, 5 if args.skip_sent_charge else args.confirmed_skill_step,
                             log, attempted=args.skip_sent_charge)
            return drive_session(client, s, folder, args.action, log, invoke,
                                 saved=live if args.action == "resume" else None)
        finally:
            # A queued next-decision read need not outlive this invocation.
            if (notify := getattr(sys.modules.get("guide.decisions"), "finish_wait", None)) is not None:
                notify("session_returned")
            if invoked:
                run_id = rhodes.read(rhodes.LIVE).get("run_id")
                write_json(last, {"session": str(folder.resolve()), "running": False, "run_id": run_id})
            else:
                # Navigation failed before the pilot could take over the existing exploration.
                write_json(last, dict(prior, running=False) if prior else {})


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Stopped:
        print("已停止。再次开始可接管当前探索。", flush=True)
        sys.exit(20)
    except Exception as exc:
        print(f"需要处理 · {exc}", flush=True)
        sys.exit(4)
