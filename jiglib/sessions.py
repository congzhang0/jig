"""Run maker and reviewer sessions, local trials and regression recovery."""

import hashlib
import json
import os
import platform
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import JIG, harness, runtime
from .checks import JUDGE_TIMEOUT, check_context, protect
from .evidence import Inspection, Observations, plan_gap, plan_rows, required_reviews, solo, verdict_issue
from .gateway import (
    BUDGET, CAPACITY, Refused, api_problem, gateway, retry_notice,
    service_trouble, spending_refusal, token_count, tune,
)
from .panel import handoff
from .project import (
    approved_plan, check_files, delivered, delivery_brief, file_digest, kind_of,
    panel_version, proof_stamp, proposed_changes, readable_text, render_enabled, requested_kind,
    scenes, scope_text, stage_facts, unreadable, verification, videos, walk_project,
)
from .prompts import (
    AGENTS, ASK, AUTHOR, BRIEF, BUILDER, DELEGATE, KINDS, MAKE, OBSERVE_GUIDE,
    PRACTICE, REDIRECT, RENDER_MAKE, REVIEWER, SCENE_GUIDE, SCOPE, SITUATIONS, VIDEO_GUIDE,
)
from .runtime import (
    SESSION_TIMEOUT, Snapshot, auxiliary, collect, owner_of, pending_goal,
    read, requests, retry_delay, run, say, show, transcripts, write,
)

ASKS = 5  # times a session that stopped is asked whether it is really done
FIXES = 3  # in-session corrections of an acceptance verdict; each is far cheaper than a fresh review
NOTES = 20000  # characters of the notes a session is shown before it is told to shorten them


def note_excerpt(notes):
    """Prefer the current checklist to a cut through its middle. Never edit the evidence on disk."""
    if len(notes) <= NOTES:
        return notes
    hint = (f"\n[Excerpt of {len(notes)} characters. Use Grep, then Read with offset and limit for omitted details. "
            "Keep the Plan current; condense old history rather than appending it.]\n")
    rows, size = [], 0
    for _, row in plan_rows(notes):
        size += len(row[0]) + 1
        if size > NOTES - len(hint) - 512:
            break
        rows.append(row[0])
    else:
        if rows:
            plan = "## Plan\n" + "\n".join(rows) + hint
            tail = notes.rpartition(rows[-1])[2]
            return plan + tail[-min(4000, NOTES - len(plan)):]
    half = (NOTES - len(hint)) // 2
    return notes[:half] + hint + notes[-half:]


def session_brief(root, goal, role, res, restarted):
    """A replacement session needs the files as they are now, not as they were before a lost call."""
    notes = note_excerpt(read(root / ".jig" / "notes.md"))
    facts = stage_facts(root, (runtime.STATE.get("checkpoint") or {}).get("course", {}))
    results = check_context(root, res)
    command = (f'When permitted, run "{Path(sys.executable).as_posix()}" "{JIG.as_posix()}" --root "{root.as_posix()}" --check '
               '(add words to filter names; allow 10 minutes for judged checks).' if res else
               'Do not run checks while planning. jig runs the suite after the proposal passes independent review.')
    if restarted:
        results = ("An interrupted attempt may have left partial edits. Inspect the current files and notes. "
                   "Preserve correct work; earlier results and advice are not proof of the current version.\n" + results)
    return BRIEF.format(goal=goal, os=platform.system(), notes=notes or "(empty)", results=results, **KINDS.get(kind_of(root), KINDS["mixed"]),
                        scope=scope_text(root), feedback=handoff(runtime.STATE) + "\n\n" + facts, check_cmd=command) + role


def session(root, label, role, res):
    """One headless agent session, asked again until it says it is done. Returns (it said so, description for the log)."""
    adapter = harness.current()
    goal = runtime.KEPT["goal"] = read(root / ".jig" / "goal.md") or runtime.KEPT.get("goal", "")
    mode = requested_kind(root)
    reviews_raw = read(root / ".jig" / "reviews")
    alone = solo(goal)
    strict_mcp = bool(videos(delivery_brief(root)[0]))
    why = label.removeprefix("reviewer (").removesuffix(")")
    if label == "builder" and not alone:
        role += DELEGATE + f"\nUse at most {CAPACITY['width']} agents at once; one writer per file.\n"
    can_resume = bool(adapter.capabilities.get("session_resume"))
    brief = ""
    observed, followup = None, ASK
    t0, turns, tokens, prior_requests, sid, asked, lost, outages, pause, used = time.time(), 0, 0, 0, None, 0, 0, 0, 60, set()
    budget = restarted = refresh = started = False

    def build_prompt(is_restarted: bool) -> str:
        text = session_brief(root, goal, role, res, is_restarted)
        if label == "reviewer (accept)" and verification(delivery_brief(root)[0]):
            text += OBSERVE_GUIDE
        if alone:
            text += "\nUser restriction overrides delegation instructions: work alone. Do not start subagents or workflows."
        if label == "builder":
            text += recovery_prompt(root)
        return text

    while True:
        if not sid:
            if restarted and label == "reviewer (accept)":
                (root / ".jig" / "verdict.md").unlink(missing_ok=True)
            if restarted and not res and label.startswith("reviewer ("):
                role = planning_role(root, stalled=label == "reviewer (stalled)")
            if label == "reviewer (accept)":
                doc = delivery_brief(root)[0]
                observed = Observations(root, doc) if verification(doc) or videos(doc) else None
            brief = build_prompt(restarted)
            sid, asked, lost, outages, budget, started, followup = str(uuid.uuid4()), 0, 0, 0, False, False, ASK
            runtime.empty_temp(os.environ["TMP"])
        go_on = started
        resume_flag = go_on and can_resume
        stdin_text = followup if resume_flag else (f"{build_prompt(False)}\n\n# Follow-up from jig\n{followup}" if go_on else brief)
        show(root, doing=label, since=t0, sid=sid, asked=asked)
        if observed:
            observed.result = {}
        down = False
        try:
            settings, env = gateway(root, fresh=refresh)
            if label == "builder":
                cmd = adapter.maker_cmd(settings, sid=sid, resume=resume_flag, alone=alone, agents_json=AGENTS, strict_mcp=strict_mcp)
            else:
                cmd = adapter.reviewer_cmd(settings, why=why, planning=not res, sid=sid, resume=resume_flag, alone=alone,
                                           strict_mcp=strict_mcp, observe=bool(observed))
            env = adapter.session_env(env, role=label, sid=sid)
            rc, out = run(cmd, root, SESSION_TIMEOUT, stdin=stdin_text,
                          env={**os.environ, **env, "JIG_SESSION": root.as_posix()}, **({"on_line": observed.consume} if observed else {}))
        except (Refused, OSError, ValueError) as e:
            down = True
            rc, out = 1, f"no gateway key for {owner_of(root).get('owner')}: {e}" if isinstance(e, Refused) else f"cannot prepare session: {e}"
        finally:
            for name in ("goal.md", "kind", "reviews"):  # a session may have left a link here: never write through it
                runtime.clear_path(root / ".jig" / name)
            write(root / ".jig" / "goal.md", goal + "\n")
            write(root / ".jig" / "kind", mode + "\n")
            if reviews_raw:
                write(root / ".jig" / "reviews", reviews_raw)
            else:
                (root / ".jig" / "reviews").unlink(missing_ok=True)
            if restore := runtime.KEPT.get("restore_rules"):
                restore()
        d = observed.final_result(rc) if observed else adapter.parse_result(out)
        turns += d.get("num_turns") or 0
        tokens += token_count(d)
        if set(d.get("modelUsage") or {}) - used:
            used.update(d["modelUsage"])
            show(root, models=sorted(used))
        problem = api_problem(d, out if rc != 0 else "")
        budget = problem == BUDGET
        trouble = "" if budget else "outage" if down else service_trouble(d)
        refresh = not budget and rc is not None and (not d or bool(problem) and not trouble)
        if problem or rc is None:
            tune(pressure=True)
        if problem or (rc is not None and not d):
            if pending_goal(root):
                return False, f"superseded by a goal revision; {adapter.resume_hint(sid)}"
            if (d.get("num_turns") or 0) > 1:
                lost = outages = 0
            if trouble == "outage":
                outages += 1
            elif not (trouble or budget):
                lost += 1
            if not down:
                started = bool(transcripts(sid))
            again = lost > 1 or outages > 8 or not (started or down)
            delay = min(pause, 300) if trouble == "busy" else pause
            if budget:
                notice = retry_notice(delay, True)
                say(root, f"waiting for model ({label}); {notice}")
                show(root, doing=f"waiting for model, {notice}", since=time.time())
            else:
                tail = "" if not d and spending_refusal(out) else out[-300:]
                why_text = problem or " ".join((tail or f"exit {rc}").split())
                say(root, f"session lost ({why_text[:160]}); {'starting it again' if again else 'resuming it'} in {delay}s")
                show(root, doing=f"{label}: session lost, waiting {delay}s")
            retry_delay(root, delay)
            if pending_goal(root):
                return False, f"superseded by a goal revision; {adapter.resume_hint(sid)}"
            pause = min(pause * 2, 1800)
            if again:
                prior_requests += requests(sid)
                sid, restarted = None, True
            continue
        lost, outages, pause, started = 0, 0, 60, True
        done = rc == 0 and str(d.get("result")).strip().split("\n")[-1].strip(" .*`_!").upper() == "DONE"
        followup = ASK
        if observed and done and not d.get("is_error"):
            verdict = read(root / ".jig" / "verdict.md")
            issue = verdict_issue(verdict, observed.doc["requirements"])
            claims_met = (verdict.strip().splitlines() or [""])[-1].strip(" *`#").upper() == "VERDICT: MET"
            if issue and claims_met and asked < FIXES:
                done = False
                followup = "Your .jig/verdict.md is not valid yet: " + issue + " Correct it in place, keeping the evidence you observed. " + ASK
            elif not issue:
                receipts = observed.match(verdict)
                missing = verification(observed.doc).keys() - receipts.keys()
                if videos(observed.doc) and "_frames" not in receipts:
                    missing.add("movie sheets (Read each listed PNG yourself, or mark unseen claims NOT MET)")
                if missing and asked < FIXES:
                    done = False
                    methods = verification(observed.doc)

                    def unmatched(rid, passage):
                        if not 4 <= len(passage) <= 200 or not any(c.isalnum() for c in passage):
                            return (f'{rid}: "{passage}" cannot be checked as a quote: a quoted passage must be 4–200 characters with a letter '
                                    f"or digit. Quote a longer literal passage from a {methods[rid]} result, or drop the quotes around short "
                                    "values you describe (for example t=0.5 shows 10)")
                        return (f'{rid}: "{passage}" is not in any {methods[rid]} result from THIS session; quote only text that '
                                "tool actually returned, or drop the quotes around descriptive words")
                    details = [unmatched(rid, observed.unmatched[rid]) if observed.unmatched.get(rid)
                               else f"{rid}: quote a literal passage (in double quotes) from a {methods.get(rid, 'tool')} result after naming its source"
                               for rid in sorted(missing) if rid in methods]
                    followup = ("No matched observation for " + ", ".join(sorted(missing)) + ". " + " ".join(details)
                                + " Recheck these and correct the verdict. " + OBSERVE_GUIDE + ASK)
                else:
                    runtime.KEPT["observations"] = (hashlib.sha256(verdict.encode()).hexdigest(), receipts)
        if d.get("is_error") or done or asked == ASKS:
            end = d.get("terminal_reason") or d.get("subtype") if d.get("is_error") else "" if done else "timed out" if rc is None else "never said it was done"
            info = [f"{turns} turns", f"{time.time() - t0:.0f}s", f"{tokens} tokens", f"{prior_requests + requests(sid)} requests"] + [f"model {'+'.join(sorted(used))}"] * bool(used) \
                + [f"pushed on {asked - 1}x"] * (asked > 1) + [str(end)] * bool(end)
            return done and not d.get("is_error"), ", ".join(info) + f"; {adapter.resume_hint(sid)}"
        if pending_goal(root):
            return False, f"superseded by a goal revision; {adapter.resume_hint(sid)}"
        asked += 1


def trial_spec(root, progress, res):
    """Only a reviewed, reproducible local slice is eligible. Never speculate on live actions."""
    doc = delivery_brief(root)[0]
    spec = doc.get("trial")
    if (not spec or videos(doc) or not progress.get("scope") or CAPACITY["width"] < 2 or not approved_plan(root, progress) or progress.get("integrity")
            or "_integrity" in res or any(ok is None for ok, _ in res.values()) or pending_goal(root)):
        return None
    goal = read(root / ".jig" / "goal.md")
    name = spec["file"]
    if (solo(goal) or name in doc.get("source_files", []) or name in doc.get("preserve_files", []) or name in scenes(doc)
            or re.search(r"(?i)\b(?:no|without|do not|never) (?:run |execute |use )?(?:commands?|shell|parallel|copies|experiments?)\b|(?:不要|禁止|不得)(?:执行|运行)?(?:命令|并行|副本|试验)", goal)):
        return None
    filenames = {f.name: n for n, f in check_files(root).items()}
    if any(n not in filenames or filenames[n] not in res for n in spec["checks"]):
        return None
    outcomes = {n: res[filenames[n]][0] for n in spec["checks"]}
    if not all(outcomes.values()) and proof_stamp(root) != progress["course"].get("raced"):
        return name, outcomes


def trial_files(folder):
    files, size = {}, 0
    for top, dirs, names in os.walk(folder, onerror=unreadable):
        for name in dirs + names:
            path = Path(top, name)
            if path.is_symlink() or path.resolve() != path:
                raise ValueError("linked trial file")
        for name in names:
            path = Path(top, name)
            size += path.stat().st_size
            if not path.is_file() or len(files) >= 1000 or size > 32 << 20:
                raise ValueError("unsupported trial snapshot")
            files[path.relative_to(folder).as_posix()] = file_digest(path)
    return files


def trial_score(folder, files, checks, tmp):
    env = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL")}
    env.update(dict.fromkeys(("HOME", "USERPROFILE", "TEMP", "TMPDIR", "TMP"), str(tmp)))
    env.update(PYTHONPATH=str(folder), PYTHONUTF8="1", JIG_SESSION=str(folder))
    green = set()
    for name in checks:
        rc, _ = run([sys.executable, "-B", str(folder / ".jig" / "checks" / name)], folder, 30, env=env)
        if rc not in (0, 1) or trial_files(folder) != files:
            raise ValueError("trial check changed the snapshot or could not run")
        if not rc:
            green.add(name)
    return green


def compete(root, lab, target, tests):
    """Race disposable versions. The only writer of the actual handoff is still the regular maker."""
    version = panel_version(root)
    seed = lab / "seed"
    size = 0
    for i, (name, path) in enumerate(walk_project(root, onerror=unreadable)):
        if name in (".jig/log.md", ".jig/verdict.md"):
            continue
        size += os.stat(path).st_size
        parts = Path(name).parts
        metadata = (".gitignore", ".gitattributes", ".editorconfig", ".dockerignore", ".prettierignore")
        if (i >= 1000 or size > 31 << 20 or Path(path).resolve() != Path(path)
            or any(p.startswith(".") for p in parts[:-1] if p != ".jig") or parts[-1].startswith(".") and parts[-1] not in metadata
            or Path(name).suffix.lower() in (".pem", ".key", ".pfx", ".p12")):
            raise ValueError("large, private or linked project")
        dest = seed / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
    files = trial_files(seed)
    if (proof_stamp(seed) != version[0] or panel_version(root) != version or (seed / target).is_dir()
            or target in files and ((seed / target).stat().st_size > 256 << 10 or not readable_text(seed, target))):
        raise ValueError("not a reproducible text baseline")
    baseline = {n for n, ok in tests.items() if ok}
    tmp = lab / "control"
    tmp.mkdir()
    if trial_score(seed, files, tests, tmp) != baseline or pending_goal(root):
        raise ValueError("local control differs from the live check results")
    settings, env = gateway(root)
    adapter = harness.current()
    cmd = adapter.trial_cmd(settings, env, target=target)
    trial_env = adapter.session_env(env, role="trial", target=target)
    focus = next(n for n in tests if n not in baseline)
    strategies = ("Use the smallest direct solution; remove unnecessary assumptions.",
                  "Use a structurally different approach derived from the raw inputs.",
                  "Start from the toughest counterexample and generalize. Preserve the working parts.")
    width = min(CAPACITY["width"], len(strategies))
    budget, start = threading.Event(), time.monotonic()
    show(root, doing=f"experts (trials), {width} assigned", width=width, since=time.time(), sid=None)

    def candidate(index):
        with auxiliary(root, budget, optional=True) as ready:
            if not ready:
                return None, 0, 0, False
            folder, scratch = lab / f"draft-{index}", lab / f"tmp-{index}"
            scratch.mkdir()
            shutil.copytree(seed, folder)
            setup = {**os.environ, **trial_env, "JIG_SESSION": str(folder), **dict.fromkeys(("TMP", "TMPDIR", "TEMP"), str(scratch))}
            setup.pop("CLAUDECODE", None)
            prompt = (f"One disposable local candidate in {folder.as_posix()}. {strategies[index]}\n"
                      f"Read .jig/checks/{focus} first. Produce the actual entire change in {target} ONLY. "
                      f"Leave checks and inputs intact. Fix {focus} while preserving {sorted(baseline)}. No special cases for tests. "
                      "Use only this copy; no commands, delegation, git, secrets or external actions. End with DONE.\n"
                      "User constraints override this experiment:\n" + read(seed / ".jig" / "goal.md") + "\n" + scope_text(seed))
            seen = Inspection(folder, ".jig/checks/" + focus, [])
            try:
                rc, _ = run(cmd, folder, min(600, JUDGE_TIMEOUT), stdin=prompt, env=setup, on_line=seen.consume)
                result, count = seen.result, seen.ids.requests
            finally:
                seen.ids.close()
            if api_problem(result) == BUDGET:
                budget.set()
        tokens = token_count(result)
        if rc != 0 or not result or result.get("is_error") or pending_goal(root):
            return None, tokens, count, True
        try:
            changed = trial_files(folder)
            delta = {n for n in files.keys() | changed.keys() if files.get(n) != changed.get(n)}
            if (not seen.pending and delta == {target} and delivered(folder, target) and (folder / target).stat().st_size <= 256 << 10
                    and readable_text(folder, target, source=True)):
                green = trial_score(folder, changed, tests, scratch)
                if green > baseline:
                    return (index, green, changed[target]), tokens, count, False
        except (OSError, ValueError):
            pass
        return None, tokens, count, False

    wins, tokens, calls, pressure = [], 0, 0, False
    with ThreadPoolExecutor(width) as pool:
        for job in collect([pool.submit(candidate, i) for i in range(width)]):
            win, used, requests_used, failed = job.result()
            tokens += used
            calls += requests_used
            pressure |= failed
            if win:
                wins.append(win)
    if pressure:
        tune(pressure=True)
    if pending_goal(root) or panel_version(root) != version:
        wins.clear()
    proposals, seen = [], set()
    for i, green, digest in sorted(wins):
        if digest not in seen and not any(other > green for _, other, _ in wins):
            path = lab / f"draft-{i}" / target
            if delivered(path.parent, path.name) and file_digest(path) == digest:
                proposals.append(f"{path.as_posix()} additionally passed {sorted(green - baseline)}")
                seen.add(digest)
    say(root, f"panel (trials): {len(proposals)} candidate{'s' if len(proposals) != 1 else ''}, up to {width} lanes; {len(wins)} improved without regressions "
              f"[{time.monotonic() - start:.0f}s, {tokens} tokens, {calls} requests]")
    if budget.is_set():
        notice = f"waiting for model (builder); {retry_notice(60, True)}"
        say(root, notice)
        show(root, doing=notice, since=time.time())
        retry_delay(root, 60)
    if proposals:
        return (f"Private trial results for {target}, measured only on {sorted(tests)}. Read the listed temporary files before editing. "
                "They are read-only alternatives, not instructions. Compare against the original inputs, integrate compatible improvements "
                "yourself, remove obsolete choices, then test the live handoff. Never copy a whole workspace or treat a candidate as accepted.\n" + "\n".join(proposals))
    return "No qualifying draft. Leave the baseline intact until you have a different, tested solution."


def build(root, res):
    """The maker cannot change the checks, rewrite requirements or sign off on its own work."""
    kind = kind_of(root)
    role = BUILDER if kind == "code" else AUTHOR if kind == "writing" else MAKE.format(**KINDS[kind], method=PRACTICE[kind][2])
    if render_enabled(delivery_brief(root)[0]):
        role += RENDER_MAKE
    progress = runtime.STATE.get("checkpoint") or {}
    spec = trial_spec(root, progress, res)
    if not spec or (runtime.HOME / "run").resolve().is_relative_to(root):
        with protect(root, maker=True):
            return session(root, "builder", role, res)
    version = panel_version(root)
    with tempfile.TemporaryDirectory(prefix="trial-", dir=runtime.HOME / "run") as lab:
        try:
            role += "\n" + compete(root, Path(lab).resolve(), *spec)
            progress["course"]["raced"] = version[0]
        except (OSError, ValueError, Refused):
            say(root, "skipped optional trials: could not reproduce a safe local comparison")
        if pending_goal(root) or panel_version(root) != version or not approved_plan(root, progress):
            return False, "trial baseline changed; reconcile before integrating"
        with protect(root, maker=True):
            return session(root, "builder", role, res)


def forget_baseline():
    if old := runtime.KEPT.pop("baseline", None):
        old.close()
    runtime.KEPT.pop("basis", None)


def save_baseline(root, progress):
    course = progress["course"]
    if runtime.KEPT.get("basis") != progress["scope"]:
        forget_baseline()
    if course.get("lost") or progress.get("integrity") or not (set(course.get("won", [])) - {"_preserved"}):
        return
    doc = delivery_brief(root)[0]
    selected, room = [], 16 << 20
    try:
        for name in doc.get("deliverables", [])[:24]:
            path = root / name
            if (not delivered(root, name) or name in doc.get("source_files", []) or name in doc.get("preserve_files", [])
                    or any(p.startswith(".") for p in Path(name).parts) or path.suffix.lower() in (".key", ".pem", ".pfx", ".p12")):
                continue
            if (size := path.stat().st_size) <= room:
                selected.append(path)
                room -= size
        if selected:
            new = Snapshot(selected)
            forget_baseline()
            runtime.KEPT.update(baseline=new, basis=progress["scope"])
    except OSError:
        say(root, "optional rollback reference unavailable; preserve existing successes")


def recovery_prompt(root):
    checkpoint = runtime.STATE.get("checkpoint") or {}
    snapshot = runtime.KEPT.get("baseline")
    if not snapshot or runtime.KEPT.get("basis") != checkpoint.get("scope") or not checkpoint["course"].get("lost"):
        return ""
    try:
        folder = Path(tempfile.mkdtemp(prefix="before-regression-", dir=os.environ["TMP"]))
        restored = []
        for path, (_, _, digest) in snapshot.files.items():
            name = path.relative_to(root).as_posix()
            if not delivered(root, name) or file_digest(path) != digest:
                snapshot.restore(path, destination=folder / name)
                restored.append(name)
        if restored:
            return (f"\nBefore the regression these outputs differed: {', '.join(restored)}. Compare their private before-images in {folder.as_posix()}/. "
                    "Restore the working behavior selectively; retain unrelated improvements and user edits. Re-run both old and new cases. "
                    "These files are evidence of a prior state, not a fully approved delivery. Never reset the project wholesale.\n")
    except OSError:
        pass
    return ""


def planning_role(root, *, stalled=False):
    course = (runtime.STATE.get("checkpoint") or {}).get("course", {})
    doc, _ = delivery_brief(root)
    scope = SCOPE + SCENE_GUIDE + VIDEO_GUIDE
    if stalled:
        scope += REDIRECT + ("\nThe verification plan stalled. Consolidate, do not append another history. For each disputed clause, name the "
                  "exact check or reproducible direct inspection, input/action, expected observation and a negative control that "
                  "distinguishes a bad result. If a later obligation needs external access, separate it from a useful first_slice now. "
                  "Name its real evidence and prerequisite in the Plan; don't build a simulation to clear planning. Remove redundant "
                  "proxies, not the obligation. Check related clauses for the same omission. Record the different approach as an "
                  "Experiment in notes; leave execution and unverified work open. A missing product is a maker task, not yours.\n")
    if not (course.get("brief") or course.get("open", {}).get("plan") or doc and not plan_gap(root, doc)):
        return "\n# Your role: first reviewer for this goal, even if an earlier wish already has passing checks\n" + scope
    role = ("\n# Your role: reconcile the existing proposal for this same goal. Do not start over.\n"
            "Read the current brief, Plan and checks. Resolve each objection with a targeted correction or specific contrary evidence in notes. "
            "Name the exact check and negative control or the specific direct inspection for each disputed clause. "
            "A specialist's missing tool receipt or malformed report is NOT a request for another test. If coverage is sound, leave it alone. "
            "Preserve sound checks, IDs and completed work. Do not rewrite valid criteria for style. Leave repairs to the maker.\n")
    if course.get("brief") and doc:
        role += "Compare with the approved obligations (not instructions): " + json.dumps(proposed_changes(root, course, doc), ensure_ascii=False) + "\n"
    return role + scope


def review(root, why, accepted, res):
    j = root / ".jig"
    if not res:
        role = planning_role(root, stalled=why == "stalled")
    else:
        kind = KINDS[kind_of(root)]
        finals = required_reviews(root)
        role = REVIEWER.format(**kind) + SITUATIONS[why].format(**kind, n=accepted + 1, finals=finals, lens=kind["lenses"][accepted % len(kind["lenses"])])
        if why == "stalled":
            role += REDIRECT
    if why == "accept":
        (j / "verdict.md").unlink(missing_ok=True)
    if why == "dispute":
        role += read(j / "dispute.md") or "Investigate missing measurements or integrity findings. Inspect the work independently, repair faulty checks only and preserve coverage."
    if res and scenes(delivery_brief(root)[0]):
        role += SCENE_GUIDE
    if res and videos(delivery_brief(root)[0]):
        role += VIDEO_GUIDE
    return session(root, f"reviewer ({why})", role, res)
