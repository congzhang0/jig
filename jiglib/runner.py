"""Manage goal revisions, round advancement, resumption and completion notifications."""

import hashlib
import json
import platform
import re
import sys
import time
from urllib.parse import quote

from . import config, runtime
from .checks import check_round, runner_originals
from .evidence import (
    current_result, movie_observations, observation_issue, plan_complete, plan_gap, required_reviews, unmet_rows,
    verdict_issue, verdict_met, witness_id,
)
from .gateway import BUDGET, Refused, http
from .panel import consult_panel, failed_method, method_of
from .production import REQUEST, render
from .project import (
    NO_ORIGIN, approved_plan, approved_revision, arrowed, changed_files, check_files, check_samples, check_versions, delivered,
    delivery_brief, fresh_revision, needs_inventory, panel_version, passed, project_hashes, proof_stamp,
    readable_text, record_line, record_lines, reference_issue, render_enabled, replacements, scenes, scope_id, verification, videos,
)
from .prompts import PIVOTS
from .runtime import (
    event_time, goal_log, goal_queue, keep, owner_of, pending_goal, private, read,
    recorded_reviews, retry_delay, say, show, totals, write,
)
from .sessions import build, forget_baseline, review, save_baseline, trial_spec

STALL = 3  # unproductive attempts, including failed reviews, before changing approach


def _summary_facts(root, title="Wish fulfilled", style="good"):
    log, checks, who = goal_log(root), runtime.STATE.get("checks") or {}, owner_of(root)
    since = event_time(log.first) if log else None
    counts, brief = totals(log), delivery_brief(root)[0]
    outputs = [p for p in brief.get("deliverables", []) if delivered(root, p)]
    passing = sum(1 for v in checks.values() if v and v[0])
    end = event_time(log.completion) or time.time()
    took = int(end - since) if since else 0
    took_str = f"{took // 86400}d {took % 86400 // 3600}h" if took >= 86400 else f"{took // 3600}h {took % 3600 // 60}m" if took >= 3600 else f"{took // 60}m"
    reviews = recorded_reviews(log) or runtime.STATE.get("accepted")
    url = read(runtime.HOME / "dashboard.url")
    goal_text = " ".join(read(root / ".jig" / "goal.md").split())[:600]
    return dict(title=title, style=style, name=root.name, root=str(root), owner=who.get("owner") or platform.node(),
                model=who.get("model"), end=end, elapsed=took_str, passing=passing, total_checks=len(checks),
                sessions=counts["sessions"], tokens=counts["tokens"], outputs=outputs, reviews=reviews,
                goal=goal_text, dashboard_url=url)


def teams_card(root, title="Wish fulfilled", style="good"):
    """Adaptive Card payload for Microsoft Teams / Power Automate webhooks."""
    f = _summary_facts(root, title, style)
    big = lambda n: f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}k" if n >= 1e3 else str(n)

    def stat(label, value):
        return {"type": "Column", "width": "stretch", "items": [
            {"type": "TextBlock", "text": value, "size": "ExtraLarge", "weight": "Bolder", "spacing": "None"},
            {"type": "TextBlock", "text": label, "size": "Small", "isSubtle": True, "spacing": "None"}]}

    body = [{"type": "Container", "style": style, "bleed": True, "items": [{"type": "ColumnSet", "columns": [
                {"type": "Column", "width": "auto", "verticalContentAlignment": "Center",
                 "items": [{"type": "TextBlock", "text": "✅" if style == "good" else "⚠️", "size": "ExtraLarge"}]},
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": title.upper(), "size": "Small", "weight": "Bolder", "color": "Good" if style == "good" else "Warning"},
                    {"type": "TextBlock", "text": f["name"], "size": "ExtraLarge", "weight": "Bolder", "spacing": "None", "wrap": True},
                    {"type": "TextBlock", "text": " · ".join(filter(None, [f["owner"], f["model"], time.strftime("%b %d, %H:%M", time.localtime(f["end"]))])),
                     "size": "Small", "isSubtle": True, "spacing": "Small"}]}]}]},
            {"type": "TextBlock", "text": f["goal"], "wrap": True, "maxLines": 4, "spacing": "Medium"},
            {"type": "ColumnSet", "separator": True, "spacing": "Large", "columns": [
                stat("checks pass", f"{f['passing']}/{f['total_checks']}"), stat("elapsed", f["elapsed"]),
                stat("sessions", str(f["sessions"])), stat("tokens", big(f["tokens"]))]}]
    if f["outputs"]:
        body += [{"type": "TextBlock", "text": "Deliverables", "weight": "Bolder", "spacing": "Large"},
                 {"type": "TextBlock", "text": " · ".join(f["outputs"][:10]), "wrap": True, "spacing": "Small"}]
    message = "The goal is not met yet: this is the project as it stands."
    if style == "good":
        message = f"All checks passed, followed by a whole-project audit and {f['reviews']} consecutive acceptance reviews." if f["reviews"] else "Accepted (legacy record)."
    body.append({"type": "TextBlock", "spacing": "Large", "size": "Small", "isSubtle": True, "wrap": True, "text": message})
    url = f["dashboard_url"]
    actions = [{"type": "Action.OpenUrl", "title": "Open in jig", "url": f"{url}#/m/{quote(f['root'], safe='')}"},
               {"type": "Action.OpenUrl", "title": "Download the project", "url": f"{url}api/download?root={quote(f['root'], safe='')}"}] if url else []
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4",
            "msteams": {"width": "Full"}, "body": body, "actions": actions}
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": card}]}


def notification_payload(root, fmt, title="Wish fulfilled", style="good"):
    """Format a mission notification for teams, slack, discord or generic json webhooks."""
    if fmt == "teams":
        return teams_card(root, title, style)
    f = _summary_facts(root, title, style)
    summary = (f"[jig] {title}: {f['name']} ({f['passing']}/{f['total_checks']} checks, "
               f"{f['sessions']} sessions, {f['elapsed']})")
    if fmt == "slack":
        return {"text": summary, "blocks": [
            {"type": "header", "text": {"type": "plain_text", "text": f"{title}: {f['name']}"}},
            {"type": "section", "text": {"type": "mrkdwn", "text": f["goal"] or "(no goal)"}},
            {"type": "context", "elements": [{"type": "mrkdwn", "text": f"Checks: *{f['passing']}/{f['total_checks']}* · Sessions: *{f['sessions']}* · Elapsed: *{f['elapsed']}*"}]},
        ]}
    if fmt == "discord":
        return {"content": summary, "embeds": [{
            "title": f"{title}: {f['name']}",
            "description": f["goal"][:2000],
            "color": 0x42C7A0 if style == "good" else 0xFBB315,
            "fields": [
                {"name": "Checks", "value": f"{f['passing']}/{f['total_checks']}", "inline": True},
                {"name": "Sessions", "value": str(f["sessions"]), "inline": True},
                {"name": "Elapsed", "value": f["elapsed"], "inline": True},
            ],
        }]}
    return {"event": "wish_fulfilled" if style == "good" else "wish_status", **f}


def notify(root, log=True, **card):
    """Send a completion/status webhook if configured in ~/.jig/config.json or JIG_WEBHOOK_URL."""
    cfg = config.current()
    url, fmt = cfg["webhook_url"], cfg["webhook_format"]
    if not url:
        if not log:
            print("jig: no notification webhook configured (set webhook_url in ~/.jig/config.json or JIG_WEBHOOK_URL)", file=sys.stderr)
        return False
    try:
        http(url, notification_payload(root, fmt, **card), timeout=60, direct=False)
        if log:
            say(root, "sent notification")
        return True
    except Refused as e:
        if log:
            say(root, f"could not send notification ({e})")
        else:
            print(f"jig: could not send notification ({e})", file=sys.stderr)
        return False


def send_test_notification(url=None, fmt=None):
    """Verify the configured (or candidate) webhook from the dashboard Settings page."""
    cfg = config.current()
    url = str(url).strip() if url is not None and str(url).strip() else cfg["webhook_url"]
    fmt = str(fmt).strip().lower() if fmt is not None and str(fmt).strip() else cfg["webhook_format"]
    if not url:
        return "no webhook URL is configured"
    if not config.valid_url(url):
        return "webhook_url must be a valid http:// or https:// URL"
    if fmt not in config.WEBHOOK_FORMATS:
        return f"webhook_format must be one of: {', '.join(config.WEBHOOK_FORMATS)}"
    text = f"jig test notification from {platform.node()}"
    if fmt == "teams":
        payload = {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None,
                   "content": {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4",
                               "body": [{"type": "TextBlock", "text": text, "wrap": True}]}}]}
    elif fmt == "slack":
        payload = {"text": text}
    elif fmt == "discord":
        payload = {"content": text}
    else:
        payload = {"event": "test", "message": text, "host": platform.node(), "timestamp": int(time.time())}
    try:
        http(url, payload, timeout=30, direct=False)
        return None
    except Refused as e:
        return str(e)


def begin_goal(root, goal):
    forget_baseline()
    j = root / ".jig"
    write(j / "goal.md", goal + "\n")
    for name in ("brief.json", "verdict.md", "dispute.md"):
        (j / name).unlink(missing_ok=True)
    runtime.STATE.clear()
    course = {"goal": hashlib.sha256(goal.strip().encode()).hexdigest()}
    show(root, doing="starting", started=time.time(), since=time.time(), accepted=0, checkpoint={"course": course})
    say(root, "new goal: " + " ".join(goal.split())[:120])
    try:
        original = json.dumps(project_hashes(root), sort_keys=True)
        private(goal_queue(root).with_suffix(".origin"), original)
        course["origin"] = hashlib.sha256(original.encode()).hexdigest()
        show(root, checkpoint={"course": course})
    except OSError:
        say(root, "could not record initial files; goal-start comparison unavailable")


def slice_passed(res):
    checks = [ok for n, (ok, _) in res.items() if n != "_deliverables"]
    return bool(checks) and all(ok is True for ok in checks)


def next_role(res, dispute, stall, green):
    if "_integrity" in res:
        return "dispute"
    if stall >= STALL:
        return "stalled"
    if not res:
        return "start"
    if dispute.exists():
        return "dispute"
    if (res.get("_views", (True, ""))[0] is False and res["_views"][1].startswith("No valid")
            and all(ok for n, (ok, _) in res.items() if not n.startswith("_"))):
        return "dispute"
    if green == "repair":
        return "build"
    if passed(res) == len(res):
        return "audit" if green == "build" else green
    return green if green in ("audit", "slice") and slice_passed(res) else "build"


def review_gap(root, why, finished, doc, error, res, changed):
    if error:
        return error
    if not finished:
        return f"The {why} review did not finish. Verify its work before continuing."
    if not res:
        return "Write independent acceptance checks for the current brief. File presence alone is not evidence."
    if waiting := [out for ok, out in res.values() if ok is None]:
        if NO_ORIGIN in waiting:
            return NO_ORIGIN
        cause = BUDGET if BUDGET in waiting else "Missing judgment"
        return cause + ". Complete the pending checks before advancing."
    if not slice_passed(res) or why in ("start", "stalled", "dispute"):
        return ""
    if changed:
        return "The work or checks changed during review. Audit the updated version."
    if why != "audit" and passed(res) != len(res):
        return "Produce the missing deliverables and verify them against the brief."
    if why in ("slice", "accept") and not plan_complete(root):
        return "The Plan is missing or has open or unnamed items. Verify them, add failing checks for gaps, or correct a stale plan with evidence."
    return verdict_issue(read(root / ".jig" / "verdict.md"), doc["requirements"]) if why == "accept" else ""


def progress_for(scope, previous):
    return {"scope": scope, "stamp": "", "next": "audit", "accepted": 0,
            "stall": previous.get("stall", 0), "course": previous.get("course", {}).copy(),
            **({"integrity": previous["integrity"]} if previous.get("integrity") else {})}


def observe(root, course, res, *, attempt=False):
    versions = check_versions(root)
    if versions != course.get("suite"):
        course["samples"] = check_samples(root, versions)
    same = {n for n, digest in course.get("suite", {}).items() if versions.get(n) == digest}
    outcomes = {} if "_integrity" in res else {f.name: res[n][0] for n, f in check_files(root).items() if n in res}
    assets = scenes(course.get("brief", {}))
    if assets:
        if course.get("view_assets") == assets:
            same.add("_views")
        course["view_assets"] = assets
        complete = all(delivered(root, name) for name in assets)
        if "_integrity" not in res and (complete or "_views" in course.get("won", [])):
            outcomes["_views"] = complete and res.get("_views", (False,))[0]
    movies = videos(course.get("brief", {}))
    if movies:
        binding = witness_id(course["brief"]["videos"])
        if course.get("movie_specs") == binding:
            same.add("_video")
        else:
            course["movie_specs"], course["movies"] = binding, []
        if "_integrity" not in res:
            present = [name for name in movies if delivered(root, name)]
            if len(present) == len(movies) or "_video" in course.get("won", []):
                outcomes["_video"] = len(present) == len(movies) and res.get("_video", (False,))[0]
            if res.get("_video", (False,))[0] is True and not res.get("_render"):
                for name in present:
                    key = "movie: " + name
                    if name not in course["movies"]:
                        course["movies"].append(name)
                        course.setdefault("tried", []).append(key)
                    same.add(key)
                    outcomes[key] = True
            for name in course["movies"]:
                if name not in present:
                    same.add("movie: " + name)
                    outcomes["movie: " + name] = False
    if "_preserved" in res:
        binding = [course.get("origin"), sorted(course.get("brief", {}).get("preserve_files", []))]
        fingerprint = hashlib.sha256(json.dumps(binding).encode()).hexdigest()
        if course.get("preservation") == fingerprint:
            same.add("_preserved")
        course["preservation"] = fingerprint
        if "_integrity" not in res:
            outcomes["_preserved"] = res["_preserved"][0]
    green = {n for n, ok in outcomes.items() if ok is True}
    red = {n for n, ok in outcomes.items() if ok is False}
    won = set(course.get("won", [])) & same
    tried = set(course.get("tried", [])) & same
    lost = ((set(course.get("lost", [])) & same) | ((won | {"_preserved"}) & red)) - green
    gains = ((green & tried) - won) | (set(course.get("pending", [])) & same)
    credit = gains & green if not lost and None not in outcomes.values() else set()
    blocked = {n: age for n, age in course.get("blocked", {}).items() if n in same and n not in green}
    if attempt:
        for n in red & same:
            blocked[n] = blocked.get(n, 0) + 1
    course.update(suite=versions, won=sorted(won | green), tried=sorted(tried | red), lost=sorted(lost),
                  pending=sorted(gains - credit), blocked=blocked)
    return sorted(credit)


def track_trial(root, progress, experiment, failures):
    course = progress["course"]
    course.pop("trials", None)
    if not experiment:
        return
    method = method_of(experiment)
    if failures:
        failed_method(course, method)
        return
    phases = [p for p, (scope, _) in course.get("vetoes", {}).items() if scope == progress["scope"]]
    if phases:
        stamp = proof_stamp(root)
        course["trials"] = {phase: [stamp, method] for phase in phases}


def redirect_trial(course, experiment, advice, failures):
    direction = PIVOTS[course.get("pivots", 0) % len(PIVOTS)]
    proposals = [experiment, *(line.partition(": ")[2] for line in advice.splitlines())]
    seen, fresh = set(course.get("ineffective", [])), []
    for proposal in proposals:
        method = method_of(proposal)
        if method and method not in seen:
            fresh.append(proposal)
            seen.add(method)
    target = ", ".join(failures[:6]) or "the rejected review or open objection"
    return f"For {target}: {direction} Record the predicted result, actual observation and condition for abandoning this route.\n" + "\n".join(fresh)[:2400]


def remember(root, progress, why, res, feedback, trial):
    course = progress["course"]
    if "_integrity" in res:
        progress["integrity"] = res["_integrity"][1]
    waiting = progress.get("waiting") or any(ok is None for ok, _ in res.values())
    gains = observe(root, course, res, attempt=why == "build" and not waiting) if progress["scope"] and res else []
    lost = course.get("lost", [])
    experiment = record_line(root, "Experiment|实验|试验")
    experiment = experiment if experiment != trial else ""
    failures = [n for n, (ok, _) in res.items() if ok is False]
    repaired = progress.pop("repaired", False) and not (waiting or failures or lost)
    if repaired:
        gains.append(why + " objection")
    if why == "build":
        track_trial(root, progress, experiment if not waiting and not gains else "", failures)
    if why == "stalled" and not waiting:
        if not feedback and progress["scope"]:
            course["pivot"] = redirect_trial(course, experiment, runtime.STATE.get("advice") or "", failures)
            progress["stall"], course["blocked"] = 0, {}
        else:
            progress["stall"] = max(STALL, progress["stall"])
        course["pivots"] = course.get("pivots", 0) + 1
    elif (why == "build" or repaired) and gains and not lost:
        progress["stall"] = 0
        course.pop("pivot", None)
        if not failures and not course.get("open"):
            course.pop("ineffective", None)
    elif not waiting and (why in ("build", "dispute") or feedback or not progress["scope"] or why != "start" and not progress["stamp"]):
        progress["stall"] += 1
    stuck = [n for n, age in course.get("blocked", {}).items() if age >= STALL]
    if stuck:
        progress["stall"] = max(STALL, progress["stall"])
        feedback = "Still failing across attempts: " + ", ".join(stuck) + ". " + feedback
    hold = progress.pop("prerequisite", None)
    if not waiting:
        old = course.pop("hold", {})
        if hold and why == "stalled" and not gains and not progress.get("integrity"):
            delay = old.get("delay", 0) if old.get("key") == hold["key"] else 0
            course["hold"] = {**hold, "delay": min(1800, delay * 2 or 60)}
            progress["stall"] = STALL
            feedback = "Unmet prerequisite: " + hold["detail"] + ". " + feedback
    if why in ("build", "stalled", "dispute") or feedback or failures or repaired:
        facts = [why, gains and "newly fixed: " + ", ".join(gains[:6]), lost and "regressed: " + ", ".join(lost[:6]),
                 failures and "failed: " + ", ".join(failures[:6]), feedback[:260], experiment and "reported: " + experiment]
        row = "; ".join(filter(None, facts))[:850]
        course["trail"] = [*course.get("trail", [])[-9:], row]
    if lost:
        feedback = "Restore previously passing checks: " + ", ".join(lost) + ". " + feedback
    return feedback.strip()


def resume_round(root):
    saved = runtime.STATE["checkpoint"] if isinstance(runtime.STATE.get("checkpoint"), dict) else {}
    goal = hashlib.sha256(read(root / ".jig" / "goal.md").encode()).hexdigest()
    if (saved.get("course") or {}).get("goal") != goal:
        saved = {"course": {"goal": goal}}
    progress = progress_for(saved.get("scope", ""), saved)
    course = progress["course"]
    if not approved_plan(root, progress):
        course.pop("render", None)
        progress["scope"] = ""
        return progress, {}
    if course.get("render") and runtime.sessions_left > 0 and not progress.get("integrity"):
        render(root, progress)
    res = check_round(root)
    if saved.get("integrity") and res:
        res.setdefault("_integrity", (False, saved["integrity"]))
        progress["integrity"] = res["_integrity"][1]
    if res:
        observe(root, course, res)
    if saved.get("next") == "repair":
        progress["next"] = "repair"
    if not slice_passed(res):
        return progress, res
    finals = required_reviews(root)
    step, streak = saved.get("next"), saved.get("accepted", 0)
    if step == "build":
        progress["next"] = "build"
    elif step == "accept" and type(streak) is int and 0 < streak <= finals:
        kept = read(goal_queue(root).with_suffix(".verdict"))
        if saved.get("stamp") == proof_stamp(root) and hashlib.sha256(kept.encode()).hexdigest() == saved.get("verdict"):
            write(root / ".jig" / "verdict.md", kept)
        if current_result(root, runtime.STATE, final=False):
            progress.update(next=step, accepted=streak, stamp=saved["stamp"], verdict=saved["verdict"],
                            witnesses=saved.get("witnesses", []), witness_id=saved.get("witness_id"))
    elif step in ("slice", "accept") and not streak and saved.get("stamp") == proof_stamp(root):
        if step == "slice" or plan_complete(root):
            progress.update(next=step, stamp=saved["stamp"])
    return progress, res


def build_round(root, previous, before):
    save_baseline(root, previous)
    do_render = render_enabled(previous["course"].get("brief", {}))
    if do_render:
        (root / REQUEST).unlink(missing_ok=True)
    finished, info = build(root, before)
    keep(root)
    if not approved_plan(root, previous) or pending_goal(root):
        return progress_for("", previous), {}, "The goal, brief or checks changed. Reconcile before running new checks."
    progress = progress_for(previous["scope"], previous)
    error = ""
    if do_render and finished and not (root / ".jig" / "dispute.md").exists():
        error = render(root, progress, after_maker=True)
        if not approved_plan(root, progress) or pending_goal(root):
            return progress_for("", progress), {}, "Render stopped: the approved plan changed. Reconcile first."
    res = check_round(root)
    score = passed(res)
    if slice_passed(before) and score < len(res) and before.get("_deliverables") == res.get("_deliverables"):
        progress["next"] = "build"
    feedback = error if finished else "The maker did not finish. Inspect the partial work before relying on it."
    say(root, f"build: {score}/{len(res)} checks pass ({score - passed(before):+d}) [{info}]")
    return progress, res, feedback


def proposal_issue(root, previous, doc, versions, revision, planning, why):
    course = previous["course"]
    changed = replacements(course, doc, versions)
    used = approved_revision(course, revision)
    if changed and (used or not verdict_met(f"- [x] R1: {arrowed(revision)}\nVERDICT: MET", ["revision"])):
        why_not = ("no Revision line found" if not revision else "every Revision line in the notes was already approved"
                   if used else f'the newest Revision line "{revision[:80]}…" says too little')
        return (f"Approved obligations or checks changed ({why_not}): " + ", ".join(changed)[:900]
                + ". jig cannot approve them until you either restore them, or add ONE new line to .jig/notes.md, "
                "exactly in this form: `Revision: <what was wrong with the old check or obligation, and the user clause it serves> "
                "=> <what replaced it and why it is at least as strict>`. Repeating an earlier line does not count.")
    if not planning and (changed or scope_id(root, doc) != previous["scope"]):
        return "The brief or prior checks changed. Reconcile these against the original request: " + ", ".join(changed)
    if doc.get("trial") and set(doc["trial"]["checks"]) - {f.name for f in check_files(root).values()}:
        return "Name only existing, independently reviewed, repeatable local checks in trial.checks, or omit the optional trial."
    if planning and needs_inventory(doc):
        originals = runner_originals(root, course)
        if issue := reference_issue(doc.get("preserve_files", []), originals):
            return issue
        if "source" in verification(doc).values():
            late = [name for name in doc.get("source_files", []) if name not in originals]
            if late:
                return ("Not goal-start sources: " + ", ".join(late) + ". Use originals or a permitted primary URL. "
                        "Plan later inputs as prerequisites, not generated copies in source_files.")
    for name in doc.get("source_files", []):
        if not readable_text(root, name, source=True):
            return f"source_files: {name} is not an available nonempty UTF-8 text input. Verify its path or plan a format-specific check. Do not invent a source."
    return plan_gap(root, doc) if planning or why in ("slice", "accept") else ""


def revisit_repairs(progress, phase, outputs):
    course = progress["course"]
    recurring = [r for r in course.get("repairs", []) if r["scope"] == progress["scope"]
                 and any(outputs.get(n) == old for n, old in r["before"].items())]
    opened = course.get("open", {})
    pending = list(opened.get(phase, []))
    for repair in recurring:
        if repair["phase"] == phase:
            pending.extend(gap for gap in repair["gaps"] if gap not in pending)
    if pending:
        course["open"] = {**opened, phase: pending}
    return bool(recurring)


def verified_repair(previous, progress, phase, outputs, recurring):
    course = progress["course"]
    vetoes = course.get("vetoes", {}).copy()
    if phase not in vetoes:
        return
    scope, before = vetoes.pop(phase)
    course["vetoes"] = vetoes
    gaps = [r for r in previous["course"].get("open", {}).get(phase, []) if r["status"] == "GAP"]
    changed = {n: old for n, old in before.items() if outputs.get(n) != old}
    if scope != progress["scope"] or not gaps or not changed:
        return
    repair = {"scope": scope, "phase": phase, "before": changed, "gaps": gaps}
    course["repairs"] = [*course.get("repairs", [])[-9:], repair]
    if not recurring and not course.get("open"):
        progress["repaired"] = True


def check_proposal(root, progress, scope, versions):
    if not check_files(root):
        return {}, ""
    course = progress["course"]
    prior = course.get("open", {}).get("plan")
    submitted = panel_version(root)
    fingerprint = witness_id([scope, versions, submitted])
    rejected = course.pop("rejected_plan", {})
    if prior and rejected.get("version") == fingerprint:
        delay = min(1800, 2 * rejected.get("delay", 0) or 60)
        course["rejected_plan"] = {"version": fingerprint, "delay": delay}
        progress["retry_plan"] = delay
        return {}, ("Plan unchanged since rejection. Address the recorded objection with a specific correction or contrary "
                    "evidence in the Plan. Do not add unrelated checks or resubmit the same proposal.")

    def unchanged():
        return (not pending_goal(root) and submitted == panel_version(root) and versions == check_versions(root)
                and scope == scope_id(root, delivery_brief(root)[0]))

    status, feedback, _ = consult_panel(root, "plan", progress, {}, 0, submitted[0], recover=True)
    if status != "CLEAR":
        if status not in ("GAP", "REVIEW") or not unchanged():
            return {}, feedback
        course["rejected_plan"] = {"version": fingerprint, "delay": 0}
        course["plan_rejections"] = course.get("plan_rejections", 0) + 1
        if course["plan_rejections"] < STALL:
            return {}, feedback
        issues = course.get("open", {}).copy()
        carried = issues.pop("plan", [])
        issues["accept"] = [*issues.get("accept", []), *carried]
        course["open"] = issues
        course.pop("rejected_plan")
        say(root, f"plan revised {STALL} times: building now; {len(carried)} objection(s) must be cleared before acceptance")
        prior = None
    course.pop("plan_rejections", None)
    if unchanged():
        res = check_round(root)
        if "_integrity" in res:
            progress["integrity"] = res["_integrity"][1]
        if unchanged():
            return res, ""
        feedback = "The proposal or work changed during checks. Inspect the change and isolate writing checks on temporary copies."
        progress.setdefault("integrity", feedback)
    else:
        feedback = "The proposal or evidence changed at approval. Inspect the new version."
    if prior:
        course["open"] = {**course.get("open", {}), "plan": prior}
    return {}, feedback


def review_round(root, previous, res, why):
    advance = {"audit": "slice", "slice": "accept", "accept": "accept"}
    planning = not res
    before = proof_stamp(root) if why in advance else ""
    accepted = previous["accepted"]
    if before and previous["stamp"] and (previous["stamp"] != before or accepted and not current_result(root, {"checkpoint": previous}, final=False)):
        why, accepted = "audit", 0
    show(root, accepted=accepted, reviewing=why == "accept")
    names = delivery_brief(root)[0].get("deliverables", [])
    seen, after = {}, {}
    work = proof_stamp(root, review_outputs=names, files=seen)
    prior_block = record_line(root, "Blocker|阻塞") if why == "stalled" else ""
    progress, feedback = progress_for("", previous), ""
    runtime.KEPT.pop("observations", None)
    try:
        finished, info = review(root, why, accepted, res)
    finally:
        try:
            changed = work != proof_stamp(root, review_outputs=names, files=after)
            if changed and approved_plan(root, previous):
                progress["scope"] = previous["scope"]
        except OSError:
            changed = True
        if changed:
            what = f" ({changed_files(seen, after)})" if after else ""
            feedback = (f"The project changed or became unreadable during the {why} review{what}. No approval. "
                        "Inspect the current files independently. Leave repairs to the maker; run tests that write on a temporary copy.")
            progress["integrity"] = feedback
            res = {"_integrity": (False, feedback)} if progress["scope"] else {}
            show(root, accepted=0, checkpoint=progress, checks=res, feedback=feedback, reviewing=False)
            if why == "accept":
                (root / ".jig" / "verdict.md").unlink(missing_ok=True)
    keep(root)
    if changed:
        say(root, f"review ({why}): {len(res)} checks, 0 pass, {feedback} [{info}]")
        return progress, res, feedback
    if finished and why == "dispute":
        (root / ".jig" / "dispute.md").unlink(missing_ok=True)
    doc, error = delivery_brief(root)
    versions, revision = check_versions(root), fresh_revision(root, previous["course"])
    error = error or proposal_issue(root, previous, doc, versions, revision, planning, why)
    scope = "" if error or (planning and not finished) else scope_id(root, doc)
    if planning and scope:
        res, error = check_proposal(root, progress, scope, versions)
    else:
        res = check_round(root) if scope else {}
    progress["scope"] = scope
    if error == NO_ORIGIN:
        progress["waiting"] = True
    if why == "dispute" and finished:
        progress.pop("integrity", None)
    elif progress.get("integrity") and res:
        res.setdefault("_integrity", (False, progress["integrity"]))
    score = passed(res)
    outputs = dict.fromkeys(doc.get("deliverables", []))
    stamp = proof_stamp(root, observed=outputs) if before and slice_passed(res) else ""
    feedback = review_gap(root, why, finished, doc, error, res, stamp != before)
    if why == "stalled" and finished and doc:
        detail = record_line(root, "Blocker|阻塞")
        match = re.fullmatch(r"(input|permission|tool|feasibility)\s+R([1-9]\d{0,7})\s+.+?=>.+", arrowed(detail))
        if match and re.search(r"verdict\.md|\.jig/(?:log\.md|state\.json)", detail):
            feedback = ("Delete the Blocker line: jig's own records are not an outside prerequisite. Only an acceptance review "
                        "rewrites .jig/verdict.md, and it runs once the checks pass and objections are resolved. " + feedback).strip()
        elif (match and int(match[2]) <= len(doc["requirements"]) and (detail != prior_block or previous["course"].get("hold"))
                and verdict_met(f"- [x] R1: {arrowed(detail)}\nVERDICT: MET", ["prerequisite"])):
            progress["prerequisite"] = {"detail": detail, "key": match[1] + " R" + match[2]}
    observations = {}
    if why == "accept" and stamp and not feedback:
        digest, matched = runtime.KEPT.pop("observations", ("", {}))
        if digest == hashlib.sha256(read(root / ".jig" / "verdict.md").encode()).hexdigest():
            observations.update(matched)
        if scenes(doc) and res.get("_views", (False,))[0] is True:
            observations["_views"] = {"tool": "importer", "digest": witness_id(res["_views"][1])}
        movie_observations(doc, res, outputs, observations)
        feedback = observation_issue(doc, observations)
        if feedback:
            progress.update(next="accept", stamp=stamp)
    if planning:
        if feedback:
            progress["scope"] = ""
        else:
            if not render_enabled(doc):
                progress["course"].pop("render_error", None)
            progress["course"].update(brief=doc, revision=revision, aligned=scope, revisions=[
                hashlib.sha256(r.encode()).hexdigest() for r in record_lines(root, "Revision|修订")[-50:]])
            progress["course"].setdefault("anchor", doc)
            if doc.get("first_slice") and not any(delivered(root, name) for name in doc["deliverables"]):
                progress["next"] = "build"
    elif stamp and not feedback and not (root / ".jig" / "dispute.md").exists():
        phase = why
        recurring = revisit_repairs(progress, phase, outputs)
        submitted = panel_version(root, stamp)
        status, feedback, reports = consult_panel(root, phase, progress, res, accepted, submitted[0], recover=True)
        if status == "CLEAR" and (submitted != panel_version(root) or versions != check_versions(root) or scope != scope_id(root, delivery_brief(root)[0])):
            status, feedback = "STALE", "The proposal or evidence changed at approval. Inspect the new version."
        if status == "STALE":
            progress["scope"], res, score = "", {}, 0
        elif status == "GAP":
            progress["next"] = "repair"
            course = progress["course"]
            course["vetoes"] = {**course.get("vetoes", {}), phase: [scope, outputs]}
        elif status == "CLEAR":
            verified_repair(previous, progress, phase, outputs, recurring)
            progress.update(next=advance[why], stamp=stamp)
            if why == "accept" and score == len(res):
                proof = submitted[2]
                witness = {"stamp": stamp, "verdict": proof, "reports": reports, "lens": accepted, "observations": observations}
                panels = [*previous.get("witnesses", [])[:accepted], witness]
                progress.update(accepted=accepted + 1, verdict=proof, witnesses=panels, witness_id=witness_id(panels))
                try:
                    private(goal_queue(root).with_suffix(".verdict"), read(root / ".jig" / "verdict.md"))
                except OSError:
                    pass
    elif finished and why == "accept" and stamp == before and not error:
        verdict = read(root / ".jig" / "verdict.md")
        gaps = unmet_rows(verdict, doc["requirements"])
        repairs = [f"{rid}: {text}" for rid, text in gaps.items() if text.startswith("REPAIR:")
                   and verdict_met(f"- [x] R1: {text[7:].strip()}\nVERDICT: MET", [rid])]
        if repairs:
            progress["next"] = "repair"
            feedback = "Repair the observed defect and preserve existing successes: " + "; ".join(repairs)[:2000]
        elif (gaps or verdict.rpartition("\n")[2].strip(" *`#").upper() == "VERDICT: MET") and score == len(res) and plan_complete(root):
            progress.update(next="accept", stamp=stamp)
            if gaps:
                feedback = "Recheck these unproven claims directly before signing off: " + "; ".join(f"{rid}: {s}" for rid, s in gaps.items())[:2000]
    elif finished and why == "slice" and stamp == before and not error and not plan_complete(root):
        progress["next"] = "repair"
    elif finished and why == "slice" and slice_passed(res) and score < len(res):
        progress["next"] = "build"
    elif why == "stalled" and previous["next"] == "repair":
        progress["next"] = "repair"
    finals = required_reviews(root)
    note = ""
    if why == "accept":
        streak = progress["accepted"]
        note = f", verdict {'met' if streak else 'not met'} ({streak}/{finals})"
    if not progress["accepted"]:
        verdict = root / ".jig" / "verdict.md"
        if read(verdict).rstrip().rpartition("\n")[2].strip(" *`#").upper() == "VERDICT: MET":
            verdict.unlink(missing_ok=True)
    if feedback:
        note += ", " + feedback
    say(root, f"review ({why}): {len(res)} checks, {score} pass{note} [{info}]")
    return progress, res, feedback


def loop(root):
    finals = required_reviews(root)
    progress, res = resume_round(root)
    show(root, accepted=progress["accepted"], finals=finals, checkpoint=progress, reviewing=False, advice="")
    if progress["accepted"] >= finals:
        if current_result(root, runtime.STATE):
            return True, res
        progress = progress_for(progress["scope"], progress)
        show(root, accepted=0, checkpoint=progress)
    while runtime.sessions_left > 0 and not pending_goal(root):
        keep(root)
        if not res and needs_inventory(delivery_brief(root)[0]):
            runner_originals(root, progress["course"])
            if pending_goal(root):
                return False, res
        why = next_role(res, root / ".jig" / "dispute.md", progress["stall"], progress["next"])
        trial = record_line(root, "Experiment|实验|试验")
        reconcile = not res and progress["course"].get("open", {}).get("plan")
        compare = (why == "build" and not progress["stall"] and not trial_spec(root, progress, res)
                   and (progress["next"] == "repair" or sum(not ok for n, (ok, _) in res.items() if not n.startswith("_")) > 1))
        if compare or (why == "stalled" and not reconcile and not progress["course"].get("hold")):
            status, advice, _ = consult_panel(root, "pivot" if why == "stalled" else "options", progress, res)
            if pending_goal(root):
                return False, res
            if status == "STALE":
                progress, res = progress_for("", progress), {}
                show(root, checkpoint=progress, feedback=advice, accepted=0)
                continue
            if status == "WAIT":
                show(root, advice="", feedback=(runtime.STATE.get("feedback") or "") + "\n" + advice + " Compare alternative tests yourself.")
            else:
                show(root, advice=advice)
        if why == "build" and not approved_plan(root, progress):
            progress, res = progress_for("", progress), {}
            show(root, checkpoint=progress, feedback="The approved brief or checks changed. Reconcile them before making the work.", accepted=0, advice="")
            continue
        runtime.sessions_left -= 1
        if why == "build":
            progress, res, feedback = build_round(root, progress, res)
        else:
            progress, res, feedback = review_round(root, progress, res, why)
        if pending_goal(root):
            return False, res
        feedback = remember(root, progress, why, res, feedback, trial)
        plan_delay = progress.pop("retry_plan", 0)
        show(root, checks=res, accepted=progress["accepted"], feedback=feedback, checkpoint=progress, reviewing=False, advice="")
        if progress["accepted"] == finals:
            return True, res
        hold = progress["course"].get("hold")
        if (hold or plan_delay) and runtime.sessions_left > 0:
            delay = hold["delay"] if hold else plan_delay
            reason = f"prerequisite ({hold['key']})" if hold else "plan revision"
            notice = f"waiting for {reason}; retrying in {delay}s"
            say(root, notice)
            show(root, doing=notice, since=time.time(), sid=None)
            retry_delay(root, delay)
            if res and not approved_plan(root, progress):
                progress, res = progress_for("", progress), {}
    return False, res
