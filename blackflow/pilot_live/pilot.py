"""blackflow pilot CLI (DESIGN §12).  Owner: F.

    python -I -X utf8 pilot.py (--live | --offline | --fixture PATH) [options] <command> [args]

The last stdout line of every invocation is `RESULT {json}`.  Exit codes: 0 until/done, 10 handover (the
user's battle), 2 stop (question for the user), 3 blocked by safety, 4 ark/daemon error, 5 verify_fail/loop,
64 usage.

Implementers and tests never pass --live (H-01).  Offline mode refuses port 17317.
"""
from __future__ import annotations

import argparse
import inspect
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from bfpilot import battleflow as BF     # noqa: E402
from bfpilot import engine as E          # noqa: E402
from bfpilot import logs as L            # noqa: E402
from bfpilot import postrun as PR        # noqa: E402
from bfpilot import rognav as RN         # noqa: E402
from bfpilot import safety               # noqa: E402
from bfpilot import state as S           # noqa: E402
from bfpilot import types as T           # noqa: E402

USAGE_EXIT = 64


class UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # argparse would exit 2; DESIGN says 64
        raise UsageError(message)


def _add_globals(p: argparse.ArgumentParser, *, suppress: bool, skip: tuple = ()) -> None:
    """The global options.  On the main parser they carry the real defaults; every sub-command parser gets the
    same options with default=SUPPRESS, so `pilot.py step --offline --dry-run …` (options after the command,
    as the integration task wrote it) means exactly the same as `pilot.py --offline --dry-run … step`."""
    def kw(default):
        return {"default": argparse.SUPPRESS} if suppress else {"default": default}
    g = p.add_argument_group("mode (exactly one)") if not suppress else p
    g.add_argument("--live", action="store_true", help="the user's game on 17317 (user runs only)", **kw(False))
    g.add_argument("--offline", action="store_true", help="isolated offline daemon (default port 17318)",
                   **kw(False))
    g.add_argument("--fixture", metavar="PATH", help="no daemon: observations from a fixture file", **kw(None))
    p.add_argument("--port", type=int, **kw(None))
    p.add_argument("--frame", help="offline frame for every request", **kw(None))
    p.add_argument("--dry-run", action="store_true", **kw(False))
    p.add_argument("--validate", action="store_true", **kw(False))
    p.add_argument("--formation-picks", action="store_true", **kw(False))
    # LIVE_RUN_GAPS #11 (user 11-10 23:20): who fights.  fighter (default) = battles go to blackflow/fighter;
    # user = stop at the formation and wait for the user (the old behaviour).  --stop-at-formation /
    # --formation-handover are aliases of `--battle-mode user` (EV-05 / #30-fighter wording).
    p.add_argument("--battle-mode", choices=["fighter", "user"], **kw(None))
    p.add_argument("--stop-at-formation", "--formation-handover", dest="stop_at_formation", action="store_true",
                   **kw(False))
    p.add_argument("--new-run", action="store_true", **kw(False))
    if "--ending" not in skip:
        p.add_argument("--ending", choices=["I", "II", "III", "IV", "auto"],
                       help="target ending only (v0.3: the level stays the highest unlocked one; auto = clear)",
                       **kw(None))
    p.add_argument("--difficulty", metavar="N|auto", help="保密等级 for the next opening (auto = highest unlocked)",
                   **kw(None))
    p.add_argument("--squad", metavar="NAME", help="the user names the squad for this invocation's openings (SEL-01)",
                   **kw(None))
    p.add_argument("--high-roll", action="store_true", help="this invocation's runs aim to 胡: 多边贸易 first for "
                   "endings I–III when its 「鳍」 is lit (SEL-08)", **kw(False))
    p.add_argument("--state", **kw(None))
    p.add_argument("--log-dir", **kw(None))
    p.add_argument("--config", **kw(None))
    p.add_argument("--max-actions", type=int, **kw(None))
    p.add_argument("--json", action="store_true", **kw(False))
    p.add_argument("-v", "--verbose", action="store_true", **kw(False))
    p.add_argument("--no-nav", action="store_true", help="--live: do not walk to 黑流树海 rogue_main first (gap #36)",
                   **kw(False))


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="pilot.py", description="blackflow pilot (non-combat 黑流树海 autopilot)")
    _add_globals(p, suppress=False)
    sub = p.add_subparsers(dest="command", parser_class=_Parser)

    def cmd(name: str, skip: tuple = ()) -> argparse.ArgumentParser:
        sp = sub.add_parser(name)
        _add_globals(sp, suppress=True, skip=skip)
        return sp

    cmd("step")
    r = cmd("run")
    r.add_argument("--until", default="battle",
                   help="battle (stop at the hand-off, exit 10) | run-end (keep going through battles until the "
                        "run is over) | floor | N actions")
    r.add_argument("--through-battles", action="store_true",
                   help="at a battle hand-off: start the recorder, wait read-only for the result, then continue")
    r.add_argument("--forever", action="store_true",
                   help="like --until run-end, then start the next run (needs --new-run) and keep going")
    r.add_argument("--max-runs", type=int, default=None)
    r.add_argument("--battle-timeout", type=float, default=None, help="seconds to wait for one battle (default 3600)")
    r.add_argument("--no-recorder", action="store_true", help="do not start battlerec at the hand-off")
    cmd("plan")
    cmd("show")
    d = cmd("do")
    d.add_argument("text")
    rp = cmd("replay")
    rp.add_argument("source")
    rp.add_argument("--from", dest="from_", type=int, default=None)
    rp.add_argument("--to", type=int, default=None)
    rp.add_argument("--fresh-state", action="store_true")
    wb = cmd("wait-battle")
    wb.add_argument("--max", type=float, default=1800.0)
    stp = cmd("state", skip=("--ending",))
    stp.add_argument("op", choices=["show", "reset", "set"])
    stp.add_argument("kv", nargs="?")
    stp.add_argument("--ending", dest="state_ending", choices=["I", "II", "III", "IV"], default=None)
    cmd("review")
    cmd("nav")                                            # v0.5 (#36): any out-of-run page → 黑流树海 rogue_main
    pr = cmd("postrun")                                   # v0.2 postrun: results → theme rewards → 生命游戏 → opening
    pr.add_argument("--no-lifegame", action="store_true", help="do not spend 演化算子")
    pr.add_argument("--no-theme-rewards", action="store_true", help="do not open 源流堆栈 / 一键领取")
    for sp in (r, pr):
        sp.add_argument("--lifegame-skip", action="append", default=None, metavar="NAME",
                        help="生命游戏 node the user already has / does not want (repeatable)")
    r.add_argument("--no-lifegame", action="store_true", help="--forever: do not spend 演化算子")
    r.add_argument("--no-theme-rewards", action="store_true", help="--forever: do not claim theme rewards")
    return p


# ----------------------------------------------------------------------------------------------------------
# clients
# ----------------------------------------------------------------------------------------------------------
def _construct(cls, **kw):
    """Call cls with the subset of kw its signature accepts."""
    try:
        sig = inspect.signature(cls)
        params = sig.parameters
        if any(p.kind == p.VAR_KEYWORD for p in params.values()):
            return cls(**kw)
        return cls(**{k: v for k, v in kw.items() if k in params})
    except (TypeError, ValueError):
        return cls(**kw)


def make_client(mode: str, *, port=None, frame=None, fixture=None, live_flag=False, paths=None):
    """arkclient when available, else the engine's minimal fallbacks.  Port rules first (H-01)."""
    if mode == "fixture":
        safety.check_client("fixture", None, live_flag)
    else:
        safety.check_client(mode, port, live_flag)
    ak = E._try_import("arkclient")
    if mode == "fixture":
        if paths:
            if ak is not None and hasattr(ak, "ScriptedArk"):
                return ak.ScriptedArk(list(paths))
            return E.FallbackFixtureClient(list(paths), advance=True)
        if ak is not None and hasattr(ak, "FixtureArk"):
            return ak.FixtureArk.from_file(fixture)
        return E.FallbackFixtureClient.from_file(fixture)
    if ak is not None and hasattr(ak, "make_client"):
        c = ak.make_client(mode, port=port, live_flag=live_flag, frame=frame)
        safety.check_client(mode, getattr(c, "port", port), live_flag)
        return c
    if ak is not None and hasattr(ak, "ArkClient"):
        c = _construct(ak.ArkClient, mode=mode, port=port, frame=frame, live=live_flag, live_flag=live_flag)
        cport = getattr(c, "port", port)
        safety.check_client(mode, cport, live_flag)      # re-check what the client really uses
        return c
    return E.FallbackHttpClient(mode, port, frame, live_flag)


# ----------------------------------------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------------------------------------
def _emit(line: str) -> None:
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        print(line.encode("utf-8", "replace").decode("ascii", "replace"), flush=True)


def _finish(outcome: str, step: int, message: str, st, log_dir: str, log=None, **extra) -> int:
    if log is not None:
        line = log.result(outcome, step, message, st, **extra)
    else:
        line = L.result_line(outcome, step, message, st, log_dir=log_dir, **extra)
    _emit(line)
    return E.exit_code(outcome)


def main(argv=None, *, client_factory=None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except UsageError as e:
        _emit(f"usage error: {e}")
        _emit(L.result_line("usage", 0, str(e), None))
        return USAGE_EXIT
    except SystemExit as e:  # --help
        return int(e.code or 0)
    modes = [m for m, on in (("live", args.live), ("offline", args.offline), ("fixture", bool(args.fixture))) if on]
    if len(modes) != 1:
        msg = "exactly one of --live / --offline / --fixture PATH is required"
        _emit(L.result_line("usage", 0, msg, None))
        return USAGE_EXIT
    mode = modes[0]
    if not args.command:
        _emit(L.result_line("usage", 0, "missing command", None))
        return USAGE_EXIT
    port = args.port
    if mode == "live":
        port = port or T.LIVE_PORT
    elif mode == "offline":
        port = port or T.OFFLINE_PORT
    # H-01 port rules before anything else
    try:
        safety.check_client(mode, port if mode != "fixture" else None, args.live)
    except safety.SafetyError as e:
        _emit(L.result_line("usage", 0, f"refused: {e}", None))
        return USAGE_EXIT
    if mode == "offline" and args.command in ("step", "plan", "show", "do", "run", "postrun") and not args.frame:
        _emit(L.result_line("usage", 0, "--offline needs --frame for this command", None))
        return USAGE_EXIT
    if args.command == "replay" and mode == "live":
        _emit(L.result_line("usage", 0, "replay is offline only", None))
        return USAGE_EXIT
    if args.command == "wait-battle" and mode != "live":
        _emit(L.result_line("usage", 0, "wait-battle is a live read-only command", None))
        return USAGE_EXIT
    if args.validate and not args.dry_run:
        _emit(L.result_line("usage", 0, "--validate needs --dry-run", None))
        return USAGE_EXIT
    if args.formation_picks:
        # user rule 11-10 18:20: battles are the user's; the pilot never picks operators or skills
        _emit(L.result_line("usage", 0, "--formation-picks was removed: the pilot never picks operators/skills "
                                        "(battles are the user's, H-04)", None))
        return USAGE_EXIT
    if args.command == "run":
        if args.until not in ("battle", "run-end", "floor") and not str(args.until).isdigit():
            _emit(L.result_line("usage", 0, f"--until {args.until}: use battle | run-end | floor | N", None))
            return USAGE_EXIT
        if args.forever and not args.new_run:
            _emit(L.result_line("usage", 0, "--forever needs --new-run (each new run starts from rogue_main)", None))
            return USAGE_EXIT

    state_path = args.state or (T.LIVE_STATE_PATH if mode == "live" else T.OFFLINE_STATE_PATH)
    if mode != "live" and os.path.abspath(state_path) == os.path.abspath(T.LIVE_STATE_PATH):
        _emit(L.result_line("usage", 0, "offline/fixture runs never touch the live state file", None))
        return USAGE_EXIT
    st = S.load_state(state_path, mode=mode)
    st.mode = mode
    if args.ending and args.ending != "auto":
        if st.target_ending != args.ending:
            st.flags.pop("plan_ahead", None)
            if st.pending is not None and st.pending.kind in ("hop", "move_mode"):
                st.pending = None
        st.target_ending = args.ending

    # commands that need no client
    if args.command == "state":
        return cmd_state(args, st, state_path, mode)
    # After a stopped map read, allow one fresh whole-box read on resume.
    # Keep the per-position retry limit in force inside each invocation.
    if (args.command == "run" and not args.new_run and st.floor and st.box_count
            and st.last_page_kind == "map" and st.decisions and st.decisions[-1].outcome == "stop"
            and (len(st.parts or []) != st.box_count or st.flags.get("parts_partial"))):
        st.flags[f"parts_recheck_f{st.floor}"] = True
        st.flags.pop(f"parts_cmd_failed_f{st.floor}", None)
    try:
        apply_user_choices(st, args)
    except ValueError as e:
        _emit(L.result_line("usage", st.step, str(e), st))
        return USAGE_EXIT
    pd = E.load_pd()
    cli = {}
    if args.max_actions:
        cli["max_actions_per_run"] = args.max_actions
    if args.ending and args.ending != "auto":
        cli["target_ending"] = args.ending
    if args.new_run:
        cli["allow_new_run"] = True
    battle_mode = "user" if args.stop_at_formation else args.battle_mode
    if battle_mode:
        cli["battle_mode"] = battle_mode
    cfg = S.load_config(args.config or T.CONFIG_PATH, pd=getattr(pd, "raw", None), cli=cli)
    log = L.RunLog.for_mode(mode, st.run_id, log_dir=args.log_dir, echo=True)
    if args.command == "review":
        path = log.write_review(st)
        return _finish("done", st.step, f"review draft written: {path}", st, log.dir, log)

    try:
        if args.command == "replay":
            return cmd_replay(args, mode, port, st, state_path, pd, cfg, log)
        client = (client_factory or make_client)(mode, port=port, frame=args.frame, fixture=args.fixture, live_flag=args.live)
    except safety.SafetyError as e:
        return _finish("usage", st.step, f"refused: {e}", st, log.dir, log)
    except Exception as e:
        return _finish("error", st.step, f"client: {type(e).__name__}: {e}", st, log.dir, log)

    env = E.Env(client=client, state=st, config=cfg, pd=pd, kb=E.load_kb(), log=log, mode=mode,
                state_path=state_path, dry_run=args.dry_run, validate=args.validate,
                formation_picks=args.formation_picks, new_run=args.new_run, frame=args.frame,
                verbose=args.verbose)
    if args.command in ("show", "plan"):
        return cmd_show(env, args.command, log)
    if args.command == "nav":
        nres = RN.ensure_blackflow(env)
        return _finish("done" if nres.ok else "stop", st.step, nres.message, env.state, log.dir, log)
    nres = auto_nav(env, args, mode)
    if nres is not None and not nres.ok:
        return _finish("stop", st.step, nres.message, env.state, log.dir, log)
    bset = BF.BattleSettings.from_config(args.config or T.CONFIG_PATH, cfg, mode=cfg.battle_mode)
    if args.command == "wait-battle":
        bset.timeout_s = float(args.max)
        return cmd_wait_battle(env, bset, log)
    battle_msg = ""
    if args.command == "do":
        out = E.do_action(env, args.text)
    elif args.command == "step":
        out = E.step(env)
    elif args.command == "run":
        if args.battle_timeout:
            bset.timeout_s = float(args.battle_timeout)
        if args.no_recorder:
            bset.recorder = False
        if args.forever:
            out = cmd_forever(env, args, bset, log)          # v0.2 postrun: results/theme/生命游戏 between runs
        elif args.until == "run-end" or args.through_battles:
            out = BF.drive(env, until=args.until, forever=args.forever, settings=bset, max_runs=args.max_runs)
        else:
            if not args.dry_run:
                BF.finish_stale_context(env)       # run 29: the last plain hand-off's context.json
            out = E.run(env, until=args.until)
            if out.kind == "handover":
                _, battle_msg = BF.on_handover(env, out, bset)
    elif args.command == "postrun":
        out = cmd_postrun(env, args, log)
    else:
        return _finish("usage", st.step, f"unknown command {args.command}", st, log.dir, log)
    if out.kind == "handover" and args.command in ("step", "do", "postrun") and not args.dry_run:
        _, battle_msg = BF.on_handover(env, out, bset)
    if battle_msg:
        log.console(battle_msg)
        out.message = (out.message or "") + "\n" + battle_msg
    if out.kind == "handover" and cfg.battle_mode == "fighter" and not (
            args.command == "run" and (args.forever or args.until == "run-end" or args.through_battles)):
        # #11 / workflow rule: battle_mode fighter + the formation reached = 'battle_ready' (exit 10, the code the
        # fighter's `auto` bridge expects): a driver calls `fighter.py --live fight` now.
        out.kind = "battle_ready"
        out.message = "battle_ready: 到编队页了，交给 fighter（fighter.py --live fight）\n" + (out.message or "")
    oc = E.result_outcome(out.kind)
    extra = {}
    if out.decision is not None:
        choice, reason, cites = L.decision_triplet(out.decision)
        extra = {"choice": choice, "reason": reason, "cites": cites}
    return _finish(oc, out.step, out.message, env.state, log.dir, log, **extra)


def auto_nav(env: E.Env, args, mode: str):
    """LIVE_RUN_GAPS #36: before step / run / postrun in --live, walk from any out-of-run page (home, terminal, another
    theme …) to the 黑流树海 rogue_main (bfpilot/rognav.py).  None when not applicable; a failed walk = STOP."""
    if mode != "live" or getattr(args, "no_nav", False) or args.command not in ("step", "run", "postrun"):
        return None
    return RN.ensure_blackflow(env)          # it logs every step ([nav] lines) through env.log


def apply_user_choices(st, args) -> None:
    """v0.3 opening choices of this invocation (LIVE_RUN_GAPS #13, squad_selection SEL-01 / SEL-08):
    --ending X: the target ending only (flags.target_ending_fixed; the level stays the highest unlocked one);
    --difficulty N: the level (flags.difficulty_target); `auto` clears either.  --squad / --high-roll hold for
    this invocation only: they are cleared when not given (state.new_run carries them through the opening's
    reset inside the same invocation)."""
    fl = st.flags
    if args.ending == "auto":
        fl.pop("target_ending_fixed", None)
    elif args.ending:
        fl["target_ending_fixed"] = args.ending
    d = getattr(args, "difficulty", None)
    if d is not None:
        if str(d).lower() == "auto":
            fl.pop("difficulty_target", None)
        elif str(d).isdigit() and 0 <= int(d) <= 18:
            fl["difficulty_target"] = int(d)
        else:
            raise ValueError(f"--difficulty {d}: use a number 0-18 or auto")
    sq = (getattr(args, "squad", None) or "").strip()
    if sq:
        fl["squad_override"] = sq
        # LIVE_RUN_GAPS #59 (runs 21/22): tools/newrun.py picks the squad, so the pilot never saw the squad page and
        # state.squad_name stayed None → every 多边-scoped rule (macro plan, 先行一步, shop plan) was off. A run with
        # no squad name takes it from --squad.
        if not getattr(st, "squad_name", None):
            st.squad_name = sq if sq.endswith("分队") else sq + "分队"
        # user 2026-11-13 「Yes, 鳍 is lit」: 多边贸易's 生命游戏 鳍 node is unlocked (account-wide, permanent) → the 多边
        # squad profile applies (policy_common.lifegame_fin_of reads this flag); runs 20–22 played as 通用 without it
        if "多边贸易" in st.squad_name and fl.get("lifegame_fin") is None:
            fl["lifegame_fin"] = True
    else:
        fl.pop("squad_override", None)
    if getattr(args, "high_roll", False):
        fl["goal_high_roll"] = True
    else:
        fl.pop("goal_high_roll", None)


def _postrun_options(env: E.Env, args) -> "PR.PostrunOptions":
    cli = {"new_run": bool(env.new_run)}
    if getattr(args, "no_lifegame", False):
        cli["lifegame"] = False
    if getattr(args, "no_theme_rewards", False):
        cli["claim_theme_rewards"] = False
    opts = PR.load_options(args.config or T.CONFIG_PATH, cli=cli)
    extra = [s for s in (getattr(args, "lifegame_skip", None) or []) if s]
    if extra:
        opts.lifegame_skip_names = list(dict.fromkeys(list(opts.lifegame_skip_names) + extra))
    return opts


def cmd_postrun(env: E.Env, args, log) -> T.StepOutcome:
    """`pilot.py postrun`: the out-of-run flow (bfpilot/postrun.py).  With --new-run the engine's opening flow then
    starts the next run and this returns once it is on the map (or at any STOP)."""
    po = PR.drive(env, _postrun_options(env, args))
    out = po.outcome
    out.message = PR.summary_message(po)
    if po.status == "not_postrun":
        return T.StepOutcome(step=out.step, kind="stop", page_kind=out.page_kind, decision=out.decision,
                             message=f"这一页不是局外页面 ({out.page_kind})：{out.message}。局内请用 `run`。")
    if po.status == "opening":
        o2 = PR.run_opening(env)
        o2.message = f"{out.message} → {o2.message}"
        return o2
    return out


def cmd_forever(env: E.Env, args, bset, log) -> T.StepOutcome:
    """`run --forever --new-run`: postrun between runs, the battle-aware loop (battleflow, until run-end) inside a
    run.  Battles stay the user's: the runner hands over / waits read-only exactly like `run --until run-end`."""
    opts = _postrun_options(env, args)

    def runner(e: E.Env) -> T.StepOutcome:
        return BF.drive(e, until="run-end", forever=False, settings=bset)

    out, notes = PR.forever(env, opts, runner, max_runs=args.max_runs, emit=log.console)
    if notes:
        out.message = (out.message or "") + " | " + "；".join(notes[-6:])
    return out


def cmd_state(args, st, state_path: str, mode: str) -> int:
    if args.op == "show":
        _emit(json.dumps(T.to_jsonable(st), ensure_ascii=False, indent=1)[:20000])
        try:                                         # v10 H3-5: a user-played feature version waits to be saved
            from bfpilot import battleflow as _BF
            pend = _BF.pending_feature_text(st)
            if pend:
                _emit(pend)
        except Exception:                            # noqa: BLE001
            pass
        _emit(L.result_line("done", st.step, f"state {state_path}", st))
        return 0
    if args.op == "reset":
        new = S.new_run(st, target_ending=args.state_ending or (args.ending if args.ending != "auto" else None)
                        or st.target_ending, mode=mode)
        S.save_state(new, state_path)
        _emit(L.result_line("done", new.step, f"state reset ({new.run_id})", new))
        return 0
    if not args.kv or "=" not in args.kv:
        _emit(L.result_line("usage", st.step, "state set KEY=VALUE", st))
        return USAGE_EXIT
    k, v = args.kv.split("=", 1)
    try:
        S.set_value(st, k, v)
    except (KeyError, ValueError, AttributeError, TypeError) as e:
        _emit(L.result_line("usage", st.step, f"state set failed: {e}", st))
        return USAGE_EXIT
    S.save_state(st, state_path)
    _emit(L.result_line("done", st.step, f"set {k}={v}", st))
    return 0


def cmd_show(env: E.Env, command: str, log) -> int:
    """Read-only: never executes anything, even in live mode."""
    st = env.state
    try:
        obs, page = E.observe_and_classify(env)
    except Exception as e:
        return _finish("error", st.step, f"observe failed: {type(e).__name__}: {e}", st, log.dir, log)
    n = st.step + 1
    ctx = E.make_ctx(env, page, n)
    _emit(f"page: {page.kind.value} scene={page.scene} sig={page.signature}")
    if page.unknown_reason:
        _emit(f"unknown: {page.unknown_reason}")
    if page.hud is not None:
        _emit("hud: " + json.dumps(T.to_jsonable(page.hud), ensure_ascii=False))
    if command == "plan":
        pn = E._try_import("policy_nodes")
        if page.kind != T.PageKind.MAP or pn is None or not hasattr(pn, "plan_for_display"):
            return _finish("stop", st.step, "plan needs a map page and policy_nodes.plan_for_display", st, log.dir, log)
        try:
            plan, lines = pn.plan_for_display(page, ctx)
        except Exception as e:
            return _finish("error", st.step, f"plan failed: {type(e).__name__}: {e}", st, log.dir, log)
        for l in lines:
            _emit(l)
        return _finish("done", st.step, "plan shown", st, log.dir, log)
    for i, a in enumerate(page.actions, 1):
        v = safety.vet(T.Decision(kind=T.DecisionKind.ACT, action=a, reason="show"), page, ctx, user_choice=True,
                       formation_picks=env.formation_picks, new_run=env.new_run)
        tag = "ok" if v.ok else f"BLOCK {v.rule}"
        _emit(f"  {i:2d}. [{a.kind.value}/{a.safety.value}] {a.label}  <{a.script}>  safety:{tag}")
    d = E.decide(env, page, ctx)
    choice, reason, cites = L.decision_triplet(d)
    _emit(f"would decide: {d.kind.value} {choice} | {reason} | {' '.join(cites)}")
    _emit(f"state: floor={st.floor} ap={st.ap} life={st.life}{'(stale)' if st.life_stale else ''} "
          f"ingots={st.ingots} hope={st.hope}/{st.hope_max} loaded={st.loaded_item} pending={st.pending.kind if st.pending else None}")
    return _finish("done", st.step, "show (read-only)", st, log.dir, log, choice=choice, reason=reason, cites=cites)


def cmd_wait_battle(env: E.Env, bset, log) -> int:
    """Live, read-only: `see` only until a result page follows the battle (never sends input).  Formation,
    squad pick, battle (paused / failed), loading and battle-prep popups are still the user's (v0.2 fix: the old
    loop called SQUAD_PICK 'battle over')."""
    oc, msg = BF.wait_command(env, bset)
    return _finish(oc, env.state.step, msg, env.state, log.dir, log)


def _is_fixture(path: str) -> bool:
    """fixtures/*.txt layout: frame path on line 1, then '## ark: …' sections."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            head = f.read(4096)
    except OSError:
        return False
    return "## ark:" in head and "; see" in head or "## ark:" in head and "# scene=" in head


def _replay_sources(source: str) -> tuple[list[str], str]:
    """(paths, kind) where kind is 'fixture' (txt files with see sections) or 'frame' (jpg/png frames)."""
    if os.path.isdir(source):
        names = sorted(os.listdir(source))
        txt = [os.path.join(source, n) for n in names if n.endswith(".txt") and n != "manifest.txt"
               and _is_fixture(os.path.join(source, n))]
        img = [os.path.join(source, n) for n in names if n.lower().endswith((".jpg", ".jpeg", ".png"))]
        if img and not txt:
            return img, "frame"
        man = os.path.join(source, "manifest.txt")
        if not txt and os.path.exists(man):
            return _replay_sources(man)
        return txt, "fixture"
    paths = []
    with open(source, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            paths.append(line.split()[-1])
    kind = "frame" if paths and paths[0].lower().endswith((".jpg", ".jpeg", ".png")) else "fixture"
    return paths, kind


def cmd_replay(args, mode, port, st, state_path, pd, cfg, log) -> int:
    """Decide over a sequence of recorded frames; every action is validated (offline: 'load F; …'),
    never executed against a live game.  Fixture-kind sources need no daemon."""
    paths, kind = _replay_sources(args.source)
    lo = (args.from_ or 1) - 1
    hi = args.to or len(paths)
    paths = paths[lo:hi]
    if not paths:
        return _finish("usage", st.step, "replay: no frames", st, log.dir, log)
    if args.fresh_state:
        st = S.new_run(None, target_ending=st.target_ending, mode="offline" if mode == "offline" else "fixture")
    counts: dict[str, int] = {}
    last = None
    for p in paths:
        if kind == "frame":
            if mode != "offline":
                return _finish("usage", st.step, "frame replay needs --offline (isolated daemon)", st, log.dir, log)
            client = make_client("offline", port=port, frame=p)
            fr = p
        else:
            client = make_client("fixture", fixture=p)
            fr = None
        env = E.Env(client=client, state=st, config=cfg, pd=pd, kb=None, log=log,
                    mode="offline" if kind == "frame" else "fixture", state_path=state_path,
                    dry_run=True, validate=(kind == "frame"), formation_picks=args.formation_picks,
                    new_run=args.new_run, frame=fr, save=False)
        out = E.step(env)
        counts[out.kind] = counts.get(out.kind, 0) + 1
        last = out
    S.save_state(st, state_path)
    return _finish("done", st.step, f"replayed {len(paths)} frames: {counts}", st, log.dir, log, counts=counts)


if __name__ == "__main__":
    sys.exit(main())
