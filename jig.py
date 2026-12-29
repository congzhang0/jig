"""jig - a verification-gated autonomous delivery loop around AI agent harnesses.

    jig [--root DIR] "goal"         make a wish, or update a stopped one (--kind to override automatic selection)
    jig [--root DIR]                continue it (does nothing if it is already running, or finished)
    jig [--root DIR] --status       show wish status (single wish when in/pointing to one, or all registered wishes)
    jig [--root DIR] --check        run the acceptance checks (add words to run only those whose names contain one)
    jig --demo                      catch a double-counted order offline, without an agent or project
    jig --web [--host 0.0.0.0]      open the dashboard (local single-user by default; optional team mode on LAN)
    jig --doctor | --init           check environment health, or run the interactive setup wizard

A reviewer interprets the goal and writes checks. A maker delivers the work. Fresh reviewers audit each slice
and the whole project. Acceptance requires all outputs, a finished plan, green checks and three consecutive
reviews with evidence for every requirement, all on the same version of the handoff.

Sessions run through a pluggable agent harness (auto-detected by default, or select claude,
codex, gemini, opencode, or a custom command). Additional specialists work independently with
read-only tools. jig schedules the work, protects and runs the checks, and tracks evidence and
unresolved challenges across sessions.
"""

import argparse
import os
import shutil
import signal
import sys
import tempfile
import time
import zlib
from contextlib import ExitStack
from pathlib import Path
from zipfile import BadZipFile
from zipimport import zipimporter

# Pin zipimport itself, not just child commands: a release symlink can move before a lazy import.
if __name__ == "__main__" and __spec__ and isinstance(__spec__.loader, zipimporter):
    sys.path[0] = str(Path(__spec__.loader.archive).resolve())

try:
    from jiglib import IDENTITY, JIG, check_installation, holds_jig, runtime
except ModuleNotFoundError as e:
    if e.name != "jiglib":
        raise
    raise SystemExit("jig: copy the jiglib/ folder alongside jig.py, or use the single-file jig.pyz release") from None

from jiglib.evidence import MAX_REVIEWS, MIN_REVIEWS, current_result, required_reviews
from jiglib.project import passed
from jiglib.prompts import KINDS
from jiglib.runtime import (
    goal_log, goal_met, goal_queue, load, lock, parse, pending_goal, read, register, retry_delay, say, show, stop_marker, write,
)


def whole(low, high=sys.maxsize):
    """An argparse type: a whole number within bounds."""
    def number(text):
        if not low <= (n := int(text)) <= high:
            raise argparse.ArgumentTypeError(f"must be at least {low}" if high == sys.maxsize else f"must be from {low} to {high}")
        return n
    return number


def parse_args():
    ap = argparse.ArgumentParser(prog="jig", description="Make a wish. jig drives an AI agent harness to deliver it and requires consecutive acceptance reviews backed by tool results (default: 3).")
    ap.add_argument("--version", action="version", version=IDENTITY, help="show the release version and build ID")
    ap.add_argument("--self-test", action="store_true", help="check this installation offline, without opening a project or starting a server")
    ap.add_argument("--demo", action="store_true", help="run real checks on two made-up sample reports offline (no agent or project needed)")
    ap.add_argument("--doctor", action="store_true", help="inspect Python, agent harnesses, git, FFmpeg, process isolation and configuration")
    ap.add_argument("--init", action="store_true", help="interactive setup wizard writing private ~/.jig/config.json (mode 0600)")
    ap.add_argument("--list-harnesses", action="store_true", help="list registered agent harnesses, availability on PATH and capabilities")
    ap.add_argument("goal", nargs="*", help='what to deliver ("@file" reads it from a file); omit to resume the wish')
    ap.add_argument("--root", help="project directory (default: current directory)")
    ap.add_argument("--kind", choices=("auto", *KINDS), help="infer from the goal and project (auto), or select the kind of deliverable")
    ap.add_argument("--harness", help="agent harness to run (auto, claude, codex, gemini, opencode, command; default: auto)")
    ap.add_argument("--check", action="store_true", help="run the acceptance checks and exit (words given: only the checks whose names contain one)")
    ap.add_argument("--status", action="store_true", help="show wish status (this wish if --root or inside a wish, otherwise all registered wishes)")
    ap.add_argument("--max-sessions", type=whole(0), default=sys.maxsize, help="maker/reviewer session allowance, excluding specialists, judges and retries (default: no limit)")
    ap.add_argument("--reviews", type=int, choices=range(MIN_REVIEWS, MAX_REVIEWS + 1), metavar="N",
                    help=f"consecutive acceptance reviews required before declaring done ({MIN_REVIEWS}-{MAX_REVIEWS}; default: 3)")
    ap.add_argument("--notify", action="store_true", help="send the wish's status to the configured webhook now without changing the log")
    ap.add_argument("--web", action="store_true", help="serve the dashboard (local-first on 127.0.0.1; use --host 0.0.0.0 for team access)")
    ap.add_argument("--no-browser", action="store_true", help="do not open the dashboard automatically in a browser when starting --web")
    ap.add_argument("--set-admin-password", action="store_true", help="set or reset the dashboard admin password privately in a terminal")
    ap.add_argument("--admin-view", action="store_true", help="serve a read-only administrator dashboard on 127.0.0.1 without changing the team service")
    ap.add_argument("--host", default="127.0.0.1", help="dashboard address (default: 127.0.0.1, this machine only; 0.0.0.0 for the team)")
    ap.add_argument("--port", type=whole(0, 65535), help="dashboard port (default: 8765, or a free one if that is taken)")
    args = ap.parse_args()
    if args.self_test and len(sys.argv) != 2:
        ap.error("use --self-test on its own")
    if args.demo and len(sys.argv) != 2:
        ap.error("use --demo on its own")
    if (args.doctor or args.init or args.list_harnesses) and (args.goal or args.check or args.status or args.notify or args.web or args.admin_view or args.set_admin_password or args.reviews):
        ap.error("--doctor, --init and --list-harnesses cannot be combined with wish, status, check or dashboard flags")
    if args.status and (args.goal or args.check or args.notify or args.web or args.admin_view or args.set_admin_password or args.reviews):
        ap.error("--status cannot be combined with wish, check, notify or dashboard flags")
    if (args.set_admin_password or args.admin_view) and (args.goal or args.check or args.status or args.notify or args.kind or args.harness or args.reviews):
        ap.error("administrator options take no wish or password arguments and cannot run checks or notifications")
    if args.admin_view and (args.web or args.host != "127.0.0.1"):
        ap.error("--admin-view is a separate, loopback-only dashboard; omit --web and --host")
    if os.environ.get("JIG_SESSION") and (not args.check or args.status or args.web or args.notify or args.doctor or args.init or args.list_harnesses):
        raise SystemExit(f'jig: a session only runs the checks: "{Path(sys.executable).as_posix()}" "{JIG.as_posix()}" '
                         f'--root "{os.environ["JIG_SESSION"]}" --check [words]')
    return args


def self_test() -> int:
    try:
        check_installation()
    except (ImportError, OSError, ValueError, SyntaxError, BadZipFile, zlib.error) as e:
        raise SystemExit(f"{IDENTITY}: installation check failed: {e}") from None
    print(f"{IDENTITY}: self-test OK")
    return 0


def list_harnesses() -> int:
    from jiglib import config, harness

    mode = config.current()["harness"]
    active = harness.current().name
    if mode == "auto":
        print(f"Configured mode: auto (resolved to {active})\n")
    for info in harness.list_info():
        mark = "*" if info["name"] == active else " "
        status = f"ready ({info['path']})" if info["available"] else "not found on PATH"
        caps = ", ".join(k for k, v in info["capabilities"].items() if v) or "basic"
        print(f"{mark} {info['name']:<8} {info['display_name']:<18} [{status}]")
        if info.get("description"):
            print(f"           {info['description']}")
        print(f"           capabilities: {caps}")
    return 0


def doctor() -> int:
    from jiglib import config, harness

    diag = config.diagnostics()
    pub = config.public()
    active = diag["harness"]
    mode = diag.get("harness_mode", "auto")
    print(f"{IDENTITY}")
    print(f"  [OK]   Python {diag['python']} ({diag['platform']})")
    tag = "OK" if active["available"] else "MISS"
    print(f"  [{tag:<4}] Active harness: {active['display_name']} ({active['name']}, mode: {mode}) — {active['path'] or 'not found on PATH'}")
    for h in harness.list_info():
        if h["name"] != active["name"] and h["available"]:
            print(f"  [INFO] Also detected: {h['display_name']} ({h['name']}) — {h['path']}")
    print(f"  [{'OK' if diag['git']['available'] else 'WARN':<4}] Git: {diag['git']['path'] or 'not found (recommended for change history)'}")
    print(f"  [{'OK' if diag['ffmpeg']['available'] else 'INFO':<4}] FFmpeg: {diag['ffmpeg']['path'] or 'not found (optional; required only for video wishes)'}")
    iso = diag["isolation"]
    print(f"  [{'OK' if iso['available'] else 'WARN':<4}] Process isolation: {iso['label']} ({iso['path'] or 'unavailable'})")
    print(f"  [INFO] Config file: {pub['config_path']} ({'present' if diag['config_exists'] else 'using defaults'})")
    if pub["gateway_url"]:
        print(f"  [INFO] Gateway: {pub['gateway_url']} (API key: {'configured' if pub['api_key_set'] else 'not set'})")
    if pub["preferred_model"]:
        print(f"  [INFO] Preferred model: {pub['preferred_model']}")
    if pub["env_overrides"]:
        print(f"  [INFO] Env overrides: {', '.join(pub['env_overrides'])}")
    if not active["available"]:
        print("\nNext step: install any supported CLI (claude, codex, gemini, opencode) on PATH, set JIG_HARNESS=command, or run `jig --init`.")
        return 1
    return 0


def init_wizard() -> int:
    import getpass
    from jiglib import config, harness

    if not sys.stdin or not sys.stdin.isatty():
        raise SystemExit("jig: --init requires an interactive terminal (or edit ~/.jig/config.json / run jig --web)")
    infos = harness.list_info()
    cur = config.current()
    default_choice = cur["harness"] or "auto"
    print(f"{IDENTITY} — interactive setup (writes {config.config_path()}, mode 0600)\n")
    print("Available harnesses:")
    print("  - auto     (Auto-detect first installed CLI on PATH)")
    for h in infos:
        state = f"detected: {h['path']}" if h["available"] else "not on PATH"
        print(f"  - {h['name']:<8} ({h['display_name']}) [{state}]")
    try:
        chosen = input(f"\nAgent harness [{default_choice}]: ").strip().lower() or default_choice
        if chosen != "auto" and chosen not in harness.available():
            raise SystemExit(f"jig: unknown harness '{chosen}' (choose: auto, {', '.join(harness.available())})")
        patch: dict = {"harness": chosen}
        if chosen == "command":
            cmd = input(f"Custom harness command [{cur['harness_cmd']}]: ").strip() or cur["harness_cmd"]
            if not cmd:
                raise SystemExit("jig: command harness requires a command")
            patch["harness_cmd"] = cmd
        model = input(f"Preferred model (blank = harness default) [{cur['preferred_model']}]: ").strip()
        if model:
            patch["preferred_model"] = model
        gw = input(f"Custom gateway URL (blank = local CLI default) [{cur['gateway_url']}]: ").strip()
        if gw:
            patch["gateway_url"] = gw
            key = getpass.getpass("Gateway API key (write-only, blank to skip/keep): ").strip()
            if key:
                patch["api_key"] = key
        ws_default = cur["workspace"] or str(Path.home() / "jig-missions")
        ws = input(f"Default dashboard workspace [{ws_default}]: ").strip()
        if ws:
            patch["workspace"] = ws
        wh_fmt = input(f"Webhook format (json/slack/discord/teams) [{cur['webhook_format']}]: ").strip().lower()
        if wh_fmt:
            patch["webhook_format"] = wh_fmt
        wh_url = getpass.getpass("Webhook URL (optional, write-only, blank to skip/keep): ").strip()
        if wh_url:
            patch["webhook_url"] = wh_url
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("\njig: setup cancelled; nothing changed") from None
    err, _ = config.update(patch)
    if err:
        raise SystemExit(f"jig: {err}")
    print(f"\nSaved private configuration to {config.config_path()}.")
    print("Next: run `jig --doctor` to verify your setup, or `jig --web` to open the local dashboard.")
    return 0


def main():
    for stream in (sys.stdout, sys.stderr):
        if reconfigure := getattr(stream, "reconfigure", None):  # not present on captured output or without a console
            reconfigure(encoding="utf-8", errors="replace")
    args = parse_args()
    if args.self_test:
        return self_test()
    if args.demo:
        from jiglib.demo import demo

        try:
            return demo()
        except (OSError, ValueError) as error:
            raise SystemExit(f"jig: demo failed: {error}") from None
    if args.harness:
        from jiglib.harness import get as get_harness
        try:
            get_harness(args.harness)
        except ValueError as e:
            raise SystemExit(f"jig: {e}") from None
        os.environ["JIG_HARNESS"] = args.harness
    if args.list_harnesses or args.doctor or args.web or args.admin_view or not (args.init or args.status or args.check or args.notify or args.set_admin_password):
        from jiglib.config import config_path
        from jiglib.harness import current
        try:
            current()
        except ValueError as e:
            raise SystemExit(f"jig: {e}; correct JIG_HARNESS or \"harness\" in {config_path()}") from None
    if args.list_harnesses:
        return list_harnesses()
    if args.doctor:
        return doctor()
    if args.init:
        return init_wizard()
    root = Path(args.root or ".").expanduser().resolve()
    if args.set_admin_password:
        from jiglib.admin import set_password
        set_password()
        if not (args.web or args.admin_view):
            return 0
    if args.web or args.admin_view:
        from jiglib.dashboard import web
        return web(root if args.root else None, args.port, args.host, admin_view=args.admin_view, open_browser=not args.no_browser)
    if args.status:
        return status_command(root if args.root else None)
    return mission_command(root, args)


def status_command(explicit_root) -> int:
    from jiglib.project import delivered, delivery_brief
    from jiglib.views import web_missions, web_snapshot

    labels = {"running": "running", "met": "accepted", "stopped": "stopped", "new": "new"}
    cwd = Path(".").resolve()
    target = explicit_root or (cwd if (cwd / ".jig" / "goal.md").exists() else None)
    if target is not None:
        if not (target / ".jig" / "goal.md").exists():
            raise SystemExit(f"jig: no wish found in {target}")
        owners = load(runtime.OWNERS, {})
        summary, log, state = web_snapshot(target, owners.get(str(target)) or {})
        done, plan_total = summary["plan"]
        checks = state.get("checks") or {}
        failing = sorted(n for n, v in checks.items() if isinstance(v, list) and v and v[0] is False)
        doc, _ = delivery_brief(target)
        outputs = {name: delivered(target, name) for name in doc.get("deliverables", [])}
        status = labels.get(summary["status"], summary["status"])
        if summary["status"] == "running" and summary.get("doing"):
            status = f"running ({summary['doing']})"
        elif summary.get("stale"):
            status = "needs review (handoff changed)"
        print(f"Wish:         {summary['name']}  [{status}]")
        print(f"Root:         {target}")
        print(f"Kind:         {summary['kind']}")
        print(f"Goal:         {summary['goal'] or '(empty)'}")
        if summary["total"]:
            extra = f" (failing: {', '.join(failing[:5])})" if failing else ""
            print(f"Checks:       {summary['pass']}/{summary['total']} passed{extra}")
        else:
            print("Checks:       none yet")
        print(f"Reviews:      {summary['accepted']}/{summary['finals']} consecutive")
        if plan_total:
            print(f"Plan:         {done}/{plan_total} steps done")
        if outputs:
            ready = [f"{name} ({'ready' if ok else 'missing'})" for name, ok in outputs.items()]
            print(f"Deliverables: {', '.join(ready)}")
        if state.get("feedback") and summary["status"] != "met":
            print(f"Next action:  {state['feedback']}")
        if log:
            print(f"Last event:   {log[-1]}")
        return 0

    owners = load(runtime.OWNERS, {})
    roots = web_missions("local", owners)
    if not roots:
        print("No wishes recorded yet. Start one with `jig \"<goal>\"` or `jig --web`.")
        return 0
    order = {"running": 0, "stopped": 1, "met": 2, "new": 3}
    rows = []
    for r in roots:
        try:
            snap = web_snapshot(r, owners.get(str(r)) or {})[0]
            rows.append(snap)
        except OSError:
            continue
    rows.sort(key=lambda m: (order.get(m["status"], 9), -(m.get("last") or 0)))
    print(f"{'WISH':<24} {'STATUS':<11} {'KIND':<9} {'CHECKS':<10} {'REVIEWS':<8} ROOT")
    for m in rows:
        checks_str = f"{m['pass']}/{m['total']}" if m["total"] else "—"
        rev_str = f"{m['accepted']}/{m['finals']}" if m["finals"] else "—"
        st = "stale" if m.get("stale") else labels.get(m["status"], m["status"])
        print(f"{m['name'][:23]:<24} {st:<11} {m['kind']:<9} {checks_str:<10} {rev_str:<8} {m['root']}")
    return 0


def mission_command(root, args):
    os.environ.pop("JIG_ADMIN_PASSWORD", None)  # never pass the dashboard override to a CLI wish or check
    if args.notify:
        from jiglib.runner import notify
        prev = parse(read(root / ".jig" / "state.json"))
        runtime.STATE.update(prev if isinstance(prev, dict) else {})
        met = goal_met(goal_log(root)) and not pending_goal(root) and current_result(root, runtime.STATE)
        options = {} if met else {"title": "Wish in progress", "style": "warning"}
        return 0 if notify(root, log=False, **options) else 1
    if args.check:
        from jiglib.checks import report, run_checks
        if not root.is_dir():
            raise SystemExit(f"jig: no such project directory: {root}")
        res = run_checks(root, args.goal)
        print(report(res, brief=False))
        return 0 if res and passed(res) == len(res) else 1
    return run_wish(root, args)


def run_wish(root, args):
    """Own the project lock and process lifetime across rounds and queued revisions."""
    goal = " ".join(args.goal).strip()
    if goal.startswith("@"):
        try:
            goal = Path(goal[1:]).expanduser().read_text(encoding="utf-8-sig").strip()
        except OSError as e:
            raise SystemExit(f"jig: cannot read the goal from {goal[1:]}: {e.strerror or e}") from None
    if holds_jig(root):  # its sessions would edit jig itself, and with it the checks' judge
        raise SystemExit(f"jig: {root} holds {JIG.name} itself; name the project's folder: python {JIG.name} --root DIR ...")
    if ".jig" in root.parts:
        raise SystemExit(f"jig: {root} is inside a wish's records (.jig); name the project's folder: python {JIG.name} --root DIR ...")
    if not goal and not (root / ".jig" / "goal.md").exists():
        raise SystemExit(f'jig: no wish here yet; make a wish: python {JIG.name} "..."')
    (root / ".jig" / "checks").mkdir(parents=True, exist_ok=True)
    with ExitStack() as cleanup:
        runtime.KEPT["lock"] = lock(root)
        # keep() can replace a deleted lock. Release the current one after temp cleanup.
        cleanup.callback(lambda: runtime.KEPT.pop("lock").close())
        return _run_locked(root, args, goal, cleanup)


def _run_locked(root, args, goal, cleanup):
    from jiglib.runner import begin_goal, loop, notify
    from jiglib.sessions import forget_baseline

    stop_marker(root).unlink(missing_ok=True)  # any explicit start ends an earlier Stop
    register(root)
    if not goal and not pending_goal(root) and goal_met(goal_log(root)) and current_result(root, load(root / ".jig" / "state.json", {})):
        print("jig: wish fulfilled; make a new wish to continue")
        return 0

    def stop(sig, _):  # a plain kill, or the terminal closing (a logout), ends the session and checks it runs too, and says so
        for name in ("SIGTERM", "SIGHUP"):  # a service stop signals the whole group again; finish recording this stop
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), signal.SIG_IGN)
        raise KeyboardInterrupt(signal.Signals(sig).name)

    for sig in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, sig):
            signal.signal(getattr(signal, sig), stop)
    runtime.sessions_left = args.max_sessions
    tmp = os.path.join(tempfile.gettempdir(), f"jig-{root.name}-{zlib.crc32(str(root).encode()):08x}")
    try:
        runtime.own_temp(tmp)
    except OSError as e:
        raise SystemExit(f"jig: cannot use the temp folder: {e}") from None
    os.environ.update(TMP=tmp, TEMP=tmp, TMPDIR=tmp)  # sessions and checks share one temp folder of the mission's own, emptied before every session
    cleanup.callback(shutil.rmtree, tmp, ignore_errors=True)
    write(root / ".jig" / ".gitignore", "*\n")
    if args.kind or goal and not (root / ".jig" / "kind").exists():
        write(root / ".jig" / "kind", (args.kind or "auto") + "\n")
    reviews = getattr(args, "reviews", None)
    if reviews is not None:
        write(root / ".jig" / "reviews", f"{reviews}\n")
    elif goal:
        (root / ".jig" / "reviews").unlink(missing_ok=True)
    queue = goal_queue(root)
    applying = queue.with_suffix(".applying")
    try:  # from here a stop is recorded, so a dashboard can tell it from a crash
        if goal:
            queue.unlink(missing_ok=True)
            applying.unlink(missing_ok=True)
            begin_goal(root, goal)
        else:
            say(root, "resumed")  # so the log no longer ends in an earlier Stop
            prev = load(root / ".jig" / "state.json", {})
            show(root, doing="starting", started=time.time(), since=time.time(), checking=None, sid=None, accepted=0,
                 checks=prev.get("checks"), models=prev.get("models"), checkpoint=prev.get("checkpoint"), feedback=prev.get("feedback"))
        while True:
            try:
                if queue.exists():  # claim this revision atomically; a later edit remains queued
                    queue.replace(applying)
                if applying.exists():  # also recover a revision interrupted while applying it
                    begin_goal(root, read(applying))
                    applying.unlink()
                done, res = loop(root)
                if done and not current_result(root, runtime.STATE):
                    show(root, accepted=0, feedback="The handoff changed before completion. Recheck the current files.")
                    continue
                show(root, doing="finishing", since=time.time(), sid=None, checking=None)
                if queue.exists():
                    continue
                break
            except Exception as e:  # one bad round (a locked file, a full disk) must not end a mission meant to run for weeks
                try:
                    say(root, f"jig fault: {type(e).__name__}: {' '.join(str(e).split())}; going on in 5 min")
                    show(root, doing=f"fault ({type(e).__name__}), going on in 5 min", since=time.time())
                except OSError:
                    pass
                retry_delay(root, 300)
    except KeyboardInterrupt as e:
        say(root, f"stopped by {e.args[0] if e.args else 'Ctrl+C'}")  # first: a restarted dashboard resumes wishes by this line
        show(root, doing="stopped", checking=None)
        return 130
    finally:
        forget_baseline()
        if snapshot := runtime.KEPT.pop("files", None):
            snapshot.close()
    if done:
        try:
            notify(root)  # before the last line: that is how the dashboard and the next jig tell that the goal is met
        except Exception as e:  # a notification must never keep a met wish from being recorded
            say(root, f"could not send notification ({type(e).__name__})")
    finals = required_reviews(root)
    show(root, doing="goal met" if done else "stopped", checking=None)
    say(root, f"goal met: {passed(res)}/{len(res)} checks pass, every requirement met in {finals} acceptance review{'s' if finals != 1 else ''} in a row" if done else
        f"goal not met after {args.max_sessions} sessions: {passed(res)}/{len(res)} checks pass")
    return 0 if done else 1


if __name__ == "__main__":
    sys.exit(main())
