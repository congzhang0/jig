"""Run, protect and report acceptance checks."""

import hashlib
import json
import os
import re
import struct
import sys
import tempfile
import textwrap
import threading
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from math import isfinite
from pathlib import Path

from . import harness, runtime
from .gateway import BUDGET, Refused, api_problem, gateway, retry_notice
from .media import video_result
from .project import (
    JUDGE_CHARS, NO_ORIGIN, PRESERVED, changed_files, check_files, delivered, delivery_brief, file_digest,
    needs_inventory, original_files, panel_version, preservation_issue, proof_stamp, render_enabled, scenes, text_view,
)
from .prompts import JUDGE, JUDGE_SYSTEM
from .runtime import (
    Snapshot, WORKERS, auxiliary, collect, load, pending_goal, private, read,
    retry_delay, run, say, show,
)

CHECK_TIMEOUT = 300
JUDGE_TIMEOUT = 1200
REPORT = 20000  # characters of failing-check output a session is shown
JUDGES = threading.Semaphore(2)  # separate limit for large, text-only judgments within one runner
JUDGED = threading.Lock()  # the verdicts kept, written from several threads


def judge(root, f, budget=None):
    """(passed or None if unavailable, reasons) for a judged check. Every pattern on its first line must match.
    Two verdicts that agree decide; the result is kept, outside the project, until the criteria, the files or the model change."""
    head, _, criteria = read(f).partition("\n")
    if not head.lower().startswith("files:") or not criteria.strip():
        return False, "a judged check starts with a line `files: <paths or globs, comma-separated>`, then its criteria"
    files, chars = {}, 0
    for pattern in filter(None, (p.strip() for p in head[6:].split(","))):
        matched = False
        try:
            found = sorted(root.glob(pattern))
        except (ValueError, NotImplementedError, OSError):
            found = []
        for p in found:
            if not p.is_file() or not p.resolve().is_relative_to(root) or p.resolve().relative_to(root).parts[0] in (".jig", ".git"):
                continue
            name, matched = p.relative_to(root).as_posix(), True
            if name not in files:
                body, facts = text_view(p, JUDGE_CHARS - chars)
                if body is None:
                    return False, f"{name}: a judged check needs text, at most {JUDGE_CHARS} characters in all; split it or use Python"
                files[name] = f"## File: {name}\n{json.dumps(facts)}\n\n{body}"
                chars += len(files[name])
                if chars > JUDGE_CHARS:
                    return False, f"the judge reads at most {JUDGE_CHARS} characters including headings and format data; name fewer files"
        if not matched:
            return False, f"no project file matches `{pattern}`"
    if not files:
        return False, f"no file matches `{head[6:].strip()}`"
    text = "\n\n".join(files.values())
    if len(text) > JUDGE_CHARS:
        return False, f"the files it names hold {len(text)} characters, more than the judge reads ({JUDGE_CHARS}): the check must name fewer"
    try:
        setup = gateway(root)
    except (Refused, OSError) as e:
        return None, f"the judge cannot be reached ({e})"
    adapter = harness.current()
    key = hashlib.sha256("\0".join([JUDGE_SYSTEM, JUDGE, adapter.name, setup[1].get("ANTHROPIC_MODEL", ""), criteria.strip(), text]).encode()).hexdigest()
    kept = runtime.HOME / "run" / f"{zlib.crc32(str(root).encode()):08x}.judged.json"
    with JUDGED:
        hit = load(kept, {}).get(f.name)
    if isinstance(hit, dict) and hit.get("key") == key:
        return bool(hit.get("ok")), str(hit.get("out") or "")
    cmd = adapter.judge_cmd(setup[0], system_prompt=JUDGE_SYSTEM)
    judge_env = adapter.session_env(setup[1], role="judge", system_prompt=JUDGE_SYSTEM)
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
    votes = []
    for _ in range(6):
        with JUDGES, auxiliary(root, budget) as ready:
            if not ready:
                return None, BUDGET if budget and budget.is_set() else "Inspection interrupted"
            rc, out = run(cmd, root, JUDGE_TIMEOUT,
                          stdin=adapter.format_prompt(JUDGE.format(criteria=criteria.strip(), text=text), system_prompt=JUDGE_SYSTEM),
                          env={**env, **judge_env})
            d = adapter.parse_result(out)
            problem = api_problem(d, out if rc != 0 else "")
            if problem == BUDGET:
                if budget is not None:
                    budget.set()
                return None, BUDGET
        if problem and (d.get("api_error_status") == 413 or re.search(r"(?i)too long|too large|context (?:length|window)|maximum context", problem)):
            return False, f"the model refuses this judged check's input ({problem[:300]}): name fewer or smaller files, or write a Python check"
        if problem:
            break
        said = "" if rc != 0 or d.get("is_error") else str(d.get("result") or "").strip()
        last = said.split("\n")[-1].strip(" .*`#").upper()
        if last in ("PASS", "FAIL"):
            votes.append((last == "PASS", said.rsplit("\n", 1)[0].strip() if "\n" in said else ""))
            if [v for v, _ in votes].count(votes[-1][0]) == 2:
                break
        if runtime.STOP.is_set():
            break
    oks = [v for v, _ in votes]
    if max(oks.count(True), oks.count(False)) < 2:
        return None, "the judge gave no clear verdict"
    ok = oks.count(True) == 2
    reasons = next(r for v, r in reversed(votes) if v == ok)
    with JUDGED:
        verdicts = load(kept, {})
        verdicts[f.name] = {"key": key, "ok": ok, "out": reasons}
        try:
            private(kept, json.dumps(verdicts))
        except OSError:
            pass
    return ok, reasons


@contextmanager
def protect(root, *records, maker=False, undo=True):
    """Keep the rules of the trial out of the hands of both makers and executable checks."""
    if not undo:
        yield []
        return
    j = root / ".jig"
    checks = j / "checks"
    fixed = [j / name for name in ("goal.md", "kind", "reviews", "brief.json", "verdict.md", *records)]
    saved = Snapshot([*checks.rglob("*"), *fixed])
    folders = {f for f in (j, checks) if f.is_dir() and not f.is_symlink()}
    known = {f for f in [*checks.rglob("*"), *fixed] if f.is_dir()}
    touched = []

    def restore():
        for folder in (j, checks):  # first: through a link, the clean-up below would delete the project's own files
            if folder in folders and (folder.is_symlink() or not folder.is_dir()):
                touched.append(folder.relative_to(root).as_posix())
                folder.unlink(missing_ok=True)
                folder.mkdir()
        for f in [*checks.rglob("*"), *fixed]:
            if f in saved.files or f in known or not os.path.lexists(f):
                continue
            if f.is_symlink() or not f.is_dir():
                touched.append(f.relative_to(j).as_posix())
                f.unlink()
            elif f in fixed:
                touched.append(f.relative_to(j).as_posix())
                runtime.clear_path(f)
        for f, (_, size, digest) in saved.files.items():
            if f.is_symlink() or not f.is_file() or f.stat().st_size != size or file_digest(f) != digest:
                touched.append(f.relative_to(j).as_posix())
                saved.restore(f)

    if maker:
        runtime.KEPT["restore_rules"] = restore
    try:
        yield touched
    finally:
        if maker:
            runtime.KEPT.pop("restore_rules", None)
        try:
            restore()
        finally:
            saved.close()


def delivery_checks(root, res, course):
    """Existence and preservation supplement the independent checks; neither is sufficient by itself."""
    brief, error = delivery_brief(root)
    if error and (root / ".jig" / "brief.json").exists():
        res["_brief"] = False, error
    elif brief:
        missing = [name for name in brief["deliverables"] if not delivered(root, name)]
        res["_deliverables"] = not missing, "Missing or empty: " + ", ".join(missing) if missing else ""
        issue = preservation_issue(root, brief, course)
        if brief.get("preserve_files"):
            res["_preserved"] = not issue, issue
        elif issue:
            res["_inventory"] = False, issue
        if render_enabled(brief) and course and (course.get("render") or course.get("render_error")):
            res["_render"] = False, course.get("render_error") or "A requested render batch is incomplete. Resume the runner."
        if movie := video_result(root, brief):
            res["_video"] = movie


def run_checks(root, only=(), progress=lambda done, names: None, *, retry=None):
    """{name: (passed or None, output)}. A check must not be able to change what is being certified."""
    files = check_files(root, only)
    record = root / ".jig" / "state.json"
    state = runtime.STATE or load(record, {})
    course = ((state.get("checkpoint") or {}).get("course") or {}) if state or record.exists() else None
    empty = []
    for n, f in files.items():
        with f.open(encoding="utf-8", errors="replace") as src:
            if not any(chunk.strip() for chunk in iter(lambda: src.read(65536), "")):
                empty.append(n)
    for n in empty:
        del files[n]
    seen = {}
    before = proof_stamp(root, files=seen) if any(f.suffix == ".py" for f in files.values()) else ""
    version = panel_version(root, before) if retry is not None and before and any(f.suffix == ".md" for f in files.values()) else None
    reused = retry["results"] if version and retry.get("version") == version else {}
    with protect(root, "notes.md", "dispute.md", PRESERVED, undo=not os.environ.get("JIG_SESSION")) as touched:
        res = check_results(root, files, progress, reused)
    if only:
        res.pop("_views", None)
    issues = []
    if empty:
        res.update({n: (False, "Empty check: supply an independent test.") for n in empty})
        issues.append("Empty checks: " + ", ".join(empty))
    if touched:
        issues.append("Checks changed protected records; restored: " + ", ".join(touched))
    now = {}
    if before and before != proof_stamp(root, files=now):
        issues.append(f"The handoff changed while checks ran ({changed_files(seen, now)}). Inspect the change; checks must not write the delivery.")
    if issues:
        res["_integrity"] = False, " ".join(issues)
    if retry is not None:
        retry.clear()
        if version and not issues and any(ok is None for ok, _ in res.values()):
            keep = {n for n, f in files.items() if f.suffix == ".py"} | {"_views"}
            retry.update(version=version, results={n: res[n] for n in keep if n in res})
    if res and not only:
        delivery_checks(root, res, course)
    return res


def scene_measurements(root, folder, assets, check):
    """Collect fresh evidence from a successful independent importer, never from maker-supplied previews."""
    measured = {}
    for path in folder.glob("*.json"):
        if not delivered(folder, path.name) or path.stat().st_size > 8192:
            continue
        item = load(path, {})
        name, extent, count = item.get("file"), item.get("extent"), item.get("elements")
        if name not in assets or not delivered(root, name) or type(count) is not int or count < 1:
            continue
        if (not isinstance(extent, list) or len(extent) != 3
                or not all(type(x) in (float, int) and 0 <= x <= 1e100 and isfinite(x) for x in extent)
                or sum(x > 0 for x in extent) < 2):
            continue
        digest = file_digest(root / name).hex()
        if item.get("sha256") != digest:
            continue
        views, previous = [], []
        for i in range(1, 4):
            image = path.with_suffix(f".{i}.rgb")
            if not delivered(folder, image.name) or image.stat().st_size != 64 * 64 * 3:
                break
            rgb = image.read_bytes()
            pixels = [rgb[n:n+3] for n in range(0, len(rgb), 3)]
            if Counter(pixels).most_common(1)[0][1] > 4096 - 16:
                break
            if any(sum(any(abs(a-b) >= 4 for a, b in zip(p, q)) for p, q in zip(old, pixels)) < 16 for old in previous):
                break
            previous.append(pixels)
            views.append(hashlib.sha256(rgb).hexdigest())
        if len(views) == 3:
            measured[name] = dict(check=check, sha256=digest, extent=extent, elements=count, views=views)
    return measured


def gltf_container(path):
    """Cheap format sanity checks. The independent loader must still resolve buffers and validate the scene."""
    try:
        size = length = path.stat().st_size
        with path.open("rb") as src:
            if path.suffix.lower() == ".glb":
                if src.read(12) != struct.pack("<4sII", b"glTF", 2, size):
                    return False
                length, kind = struct.unpack("<I4s", src.read(8))
                if kind != b"JSON" or not length or length % 4 or length > size - 20:
                    return False
                src.seek(length, 1)
                while src.tell() < size:
                    count, kind = struct.unpack("<I4s", src.read(8))
                    if kind == b"JSON" or count % 4 or count > size - src.tell():
                        return False
                    src.seek(count, 1)
                src.seek(20)
            if length > 4 << 20:
                return src.read(4096).lstrip().startswith(b"{")
            manifest = json.loads(src.read(length).decode("utf-8-sig"))
        asset = manifest.get("asset") if isinstance(manifest, dict) else None
        return isinstance(asset, dict) and asset.get("version") == "2.0"
    except (OSError, ValueError, RecursionError, struct.error):
        return False


def scene_result(root, assets, records):
    for name in assets:
        if not delivered(root, name):
            return False, f"Missing 3D export: {name}"
        if Path(name).suffix.lower() in (".glb", ".gltf") and not gltf_container(root / name):
            return False, f"Invalid GLB/glTF 2 container: {name}. Re-export and reopen it."
    missing = [n for n in assets if n not in records]
    if missing:
        return False, ("No valid 3D measurements for: " + ", ".join(missing) + ". Check the importer, actual SHA-256, geometry, "
                       "three nonblank 64×64 RGB views with distinct perspectives and JIG_VIEWS. No placeholder or stale renders.")
    return True, json.dumps(records, sort_keys=True, ensure_ascii=False)


def check_results(root, files, progress, reused=None):
    """Retry actual failures alone, never turn a missing verdict into a product defect."""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(root), os.environ.get("PYTHONPATH")])),
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    reused = reused or {}
    done, names = {n: reused[n] for n in files if n in reused}, list(files)
    budget = threading.Event()
    assets = [n for n in scenes(delivery_brief(root)[0]) if delivered(root, n)]
    measurements = {}

    def one(f):
        if f.suffix == ".md":
            return judge(root, f, budget)
        if assets:
            with tempfile.TemporaryDirectory(prefix="jig-views-") as tmp:
                rc, out = run([sys.executable, str(f)], root, CHECK_TIMEOUT, env={**env, "JIG_VIEWS": tmp})
                if rc == 0:
                    measurements[f] = scene_measurements(root, Path(tmp).resolve(), assets, f.name)
        else:
            rc, out = run([sys.executable, str(f)], root, CHECK_TIMEOUT, env=env)
        return rc == 0, f"timed out after {CHECK_TIMEOUT}s" if rc is None else out.strip()[-1500:]

    progress(done, names)
    with ThreadPoolExecutor(WORKERS) as pool:
        jobs = {pool.submit(one, f): n for n, f in files.items() if n not in done}
        for job in collect(jobs):
            done[jobs[job]] = job.result()
            progress(done, names)
    res = {n: done[n] for n in names}
    for n, f in files.items():
        if n not in reused and res[n][0] is False:
            res[n] = one(f)
            progress(res, names)
    if assets and files:
        res["_views"] = reused.get("_views") or scene_result(root, assets, {n: v for f in files.values() for n, v in measurements.get(f, {}).items()})
    return res


def report(res, brief=True):
    good = [n for n, (ok, _) in res.items() if ok]
    lines, room = [f"pass  {len(good)} checks"] if brief and len(good) > 50 else ["pass  " + n for n in good], REPORT
    for n, (ok, out) in res.items():
        if not ok:
            detail = textwrap.indent(out or "(no output)", "      ") if room > 0 else "      (output left out: run the check to see it)"
            room -= len(detail)
            lines.append(f"{'WAIT' if ok is None else 'FAIL'}  {n}\n{detail}")
    return "\n".join(lines) or "(no checks yet)"


def check_context(root, res):
    """A rejected proposal loses approval, not the checks on disk."""
    if not res and (files := check_files(root)):
        return "No current results. Inspect the existing checks in .jig/checks/: " + ", ".join(f.name for f in files.values())
    return report(res)


def runner_originals(root, course):
    """Never ask a model to recreate goal-start originals, even if recording failed initially."""
    before, pause = original_files(root, course), 60
    while before is None and runtime.sessions_left > 0 and not pending_goal(root):
        notice = f"waiting for original record; retrying in {pause}s"
        say(root, notice)
        key = "_preserved" if delivery_brief(root)[0].get("preserve_files") else "_inventory"
        detail = NO_ORIGIN if course.get("origin") else ("No trusted goal-start inventory fingerprint. Stop and restore the original checkpoint "
                 "and inventory from backup, or verify the inputs yourself and start a new wish. Retrying cannot recreate originals.")
        show(root, doing=notice, feedback=detail, checks={key: (None, detail)}, checking=None, since=runtime.time.time(), sid=None)
        retry_delay(root, pause)
        pause = min(1800, pause * 2)
        before = original_files(root, course)
    return before


def check_round(root):
    """Missing evidence is neither a pass nor a reason to change the work. Wait without spending maker sessions."""
    pause, integrity, retry = 60, None, {}
    course = (runtime.STATE.get("checkpoint") or {}).get("course") or {}
    while True:
        if runtime.sessions_left > 0 and needs_inventory(delivery_brief(root)[0]):
            runner_originals(root, course)
        if pending_goal(root):
            return {}
        show(root, doing="running the checks", since=runtime.time.time(), sid=None)
        res = run_checks(root, retry=retry, progress=lambda done, names: show(root, checking=[[n, done[n][0] if n in done else None] for n in names]))
        if "_integrity" in res:
            integrity = res["_integrity"]
            if isinstance(checkpoint := runtime.STATE.get("checkpoint"), dict):
                checkpoint["integrity"] = integrity[1]
        elif integrity:
            res["_integrity"] = integrity
        key = "_preserved" if "_preserved" in res else "_inventory"
        if course.get("origin") and res.get(key) == (False, NO_ORIGIN):
            res[key] = None, NO_ORIGIN
        show(root, checks=res, checking=None)
        if runtime.sessions_left > 0 and res.get(key) == (None, NO_ORIGIN):
            continue
        waiting = [n for n, (ok, _) in res.items() if ok is None]
        if not waiting or runtime.sessions_left <= 0 or pending_goal(root):
            return res
        notice = retry_notice(pause, any(res[n][1] == BUDGET for n in waiting))
        say(root, f"waiting for judge: {', '.join(waiting)}; {notice}")
        show(root, doing=f"waiting for judge, {notice}", since=runtime.time.time())
        retry_delay(root, pause)
        pause = min(1800, pause * 2)
