"""Dashboard data, caches, transcript history, workspace paths and ZIP exports."""

import base64
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path
from urllib.parse import quote

from . import config, gateway, holds_jig, runtime
from .evidence import counted_verdict, current_result, evidence_of, observation_issue, plan_of, required_reviews, witness_id
from .gateway import spending_refusal
from .project import (
    PRESERVED, check_files, delivered, delivery_brief, kind_of, original_files, passed, reference_issue,
    requested_kind, scenes, scope_id, verification, videos, walk_project,
)
from .runtime import (
    GoalLog, Tail, Usage, event_time, file_version, goal_log, goal_met, load, owner_of, parse, pending_goal,
    read, recorded_reviews, run, running, totals, transcripts,
)

WEB = {"act": threading.Lock(), "read": threading.Lock(), "login": threading.Lock(), "root": None, "sessions": None, "tries": {}}
CACHE_LOCK = threading.Lock()
TOOL_KEYS = ("command", "file_path", "notebook_path", "pattern", "url", "query", "description", "prompt")
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def workspace_root() -> Path:
    configured = config.current()["workspace"]
    return Path(configured or Path.home() / "jig-missions").expanduser().resolve()


def is_privileged(email: str | None) -> bool:
    return email in ("local", gateway.admin_email())


def cached(group, key, value=None, *, limit=32):
    with CACHE_LOCK:
        items = WEB.setdefault(group, {})
        if value is None:
            value = items.pop(key, None)
        if value is not None:
            items[key] = value
            if limit and len(items) > limit:
                old = items.pop(next(iter(items)))
                if group == "tx":
                    old.usage.close()
        return value


class Transcript(Tail):
    """What an agent transcript says so far, read a little further each time it grows."""
    complete = True

    def reset(self):
        if hasattr(self, "usage"):
            self.usage.close()
        self.usage, self.open, self.events, self.shell = Usage(), {}, [], []
        self.said, self.first, self.last, self.context, self.models = "", None, None, 0, set()

    def consume(self, line):
        d = parse(line)
        if isinstance(d, dict) and d.get("type") in ("user", "assistant") and isinstance(d.get("message"), dict):
            self.add(d)

    def add(self, d):
        msg, t = d.get("message") or {}, d.get("timestamp")
        self.first, self.last = self.first or t, t or self.last
        if d["type"] == "assistant" and isinstance(msg.get("model"), str) and not msg["model"].startswith("<") and len(self.models) < 64:
            self.models.add(msg["model"][:256])
        usage = msg.get("usage")
        if d["type"] == "assistant" and msg.get("id") and isinstance(usage, dict):
            parts = [usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")]
            if all(isinstance(n, int) and 0 <= n < 1 << 60 for n in parts):
                self.usage.add(msg["id"], sum(parts))
                self.context = sum(parts[:3])
        content = msg.get("content")
        for c in [{"type": "text", "text": content}] if isinstance(content, str) else content if isinstance(content, list) else []:
            kind = c.get("type") if isinstance(c, dict) else None
            if kind == "text" and d["type"] == "assistant" and isinstance(c.get("text"), str) and c["text"].strip():
                if d.get("isApiErrorMessage") or (c["text"].lstrip().lower().startswith("api error:") and spending_refusal(c["text"])):
                    continue
                self.said = c["text"].strip()[:1500]
                self.events.append({"t": t, "kind": "said", "text": self.said[:400]})
            elif kind == "tool_use" and isinstance(c.get("id"), str):
                name, inp = str(c.get("name", "tool"))[:128], c.get("input") if isinstance(c.get("input"), dict) else {}
                self.open[c["id"]] = name
                if len(self.open) > 512:
                    oldest = next((k for k, v in self.open.items() if v not in ("Agent", "Task")), next(iter(self.open)))
                    del self.open[oldest]
                detail = next((str(inp[k]) for k in TOOL_KEYS if inp.get(k)), None)
                self.events.append({"t": t, "kind": "tool", "name": name, "text": (detail or json.dumps(inp))[:300]})
                if name in ("Bash", "PowerShell"):
                    self.shell.append({"t": t, "id": c.get("id"), "cmd": str(inp.get("command", ""))[:2000], "out": None, "error": False})
                    del self.shell[:-8]
            elif kind == "tool_result" and isinstance(c.get("tool_use_id"), str):
                self.open.pop(c.get("tool_use_id"), None)
                shell = next((s for s in self.shell if s["id"] == c.get("tool_use_id")), None)
                if shell is None and not c.get("is_error"):
                    continue
                out = c.get("content")
                out = out if isinstance(out, str) else "\n".join(str(x.get("text", "")) for x in out if isinstance(x, dict)) if isinstance(out, list) else ""
                if shell is not None:
                    shell.update(out=out[-6000:], error=bool(c.get("is_error")))
                if c.get("is_error"):
                    self.events.append({"t": t, "kind": "error", "text": out.strip()[:300]})
            del self.events[:-60]


def web_transcript(path):
    item = cached("tx", path, limit=64) or cached("tx", path, Transcript(path), limit=64)
    return item.update()


def web_agent(path, main):
    meta = path.with_suffix(".meta.json")
    try:
        version = file_version(path, path.stat())
        metadata = file_version(meta, meta.stat()) if meta.exists() else ()
    except OSError:
        version = metadata = None
    hit = cached("agents", path, limit=1024)
    if hit and version and metadata is not None and hit[:2] == (version, metadata):
        _, _, uid, summary, models = hit
    else:
        info = load(meta, {})
        uid = info.get("toolUseId")
        active = isinstance(uid, str) and uid in main.open
        a = web_transcript(path) if active else Transcript(path).update()
        models = sorted(a.models)
        summary = {"desc": str(info.get("description") or path.stem)[:500], "type": str(info.get("agentType") or "")[:128],
                   "first": a.first, "last": a.last, "step": a.events[-1] if a.events else None, "requests": a.usage.requests,
                   "tokens": a.usage.tokens, "model": ", ".join(models)}
        if not active:
            a.usage.close()
        cached("agents", path, (a.version, metadata, uid, summary, models), limit=1024)
    return {**summary, "running": isinstance(uid, str) and uid in main.open}, models


def web_session(sid):
    try:
        sid = str(uuid.UUID(sid))
    except (ValueError, TypeError, AttributeError):
        return None
    files = transcripts(sid)
    if not files or files[0].name != f"{sid}.jsonl":
        return None
    main = web_transcript(files[0])
    agents, active, last, models = [], 0, main.last or "", main.models.copy()
    calls, tokens = main.usage.requests, main.usage.tokens
    for f in files[1:]:
        agent, used = web_agent(f, main)
        calls += agent["requests"]
        tokens += agent["tokens"]
        active += agent["running"]
        last = max(last, agent["last"] or "")
        models.update(used)
        agents.append(agent)
        agents.sort(key=lambda a: (a["running"], a["first"] or ""), reverse=True)
        del agents[10:]
    return {"events": list(main.events), "said": main.said, "shell": [s.copy() for s in main.shell], "context": main.context,
            "agents": agents, "spawned": len(files) - 1, "active": active, "last": last, "models": sorted(models), "requests": calls, "tokens": tokens}


def web_git(root, since):
    hit = cached("git", root)
    if hit and time.time() - hit[0] < 10 and hit[1] == since:
        return hit[2]
    info = {"times": [], "recent": [], "added": 0, "removed": 0, "files": 0, "changed": {}}
    if (root / ".git").exists():

        def commit(line):
            h, t, subject = (line.rstrip().split("\t", 2) + ["", ""])[:3]
            if t.isdigit() and int(t) >= (since or 0):
                info["times"].append(int(t))
                if len(info["recent"]) < 8:
                    info["recent"].append((h, int(t), subject[:500]))

        def diff(line, working=False):
            if line.count("\t") < 2:
                return
            a, d, path = line.rstrip("\r\n").split("\t", 2)
            if not (a.isdigit() or a == "-") or not (d.isdigit() or d == "-"):
                return
            added, removed = int(a) if a.isdigit() else 0, int(d) if d.isdigit() else 0
            if not working:
                info["files"] += 1
                info["added"] += added
                info["removed"] += removed
            elif len(info["changed"]) < 300:
                info["changed"][path] = [added, removed]

        git = ["git", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false"]
        run([*git, "log", "-n", "3000", "--format=%h%x09%ct%x09%s"], root, 10, on_line=commit)
        rc, rev = run([*git, "rev-list", "-n", "1", f"--before=@{int(since or 0) - 1}", "HEAD"], root, 10)
        base = rev.strip() if rc == 0 and re.fullmatch(r"[a-f0-9]{40,64}", rev.strip()) else EMPTY_TREE
        run([*git, "diff", "--no-ext-diff", "--no-textconv", base, "--numstat"], root, 10, on_line=diff)
        run([*git, "diff", "--no-ext-diff", "--no-textconv", "HEAD", "--numstat"], root, 10, on_line=lambda line: diff(line, True))
    cached("git", root, (time.time(), since, info))
    return info


def web_index(root):
    hit = cached("tree", root, limit=12)
    if hit and time.time() - hit[0] < 5:
        return hit[1]
    files, versions, truncated = {}, {}, False
    for rel, f in walk_project(root):
        if len(files) >= 5000:
            truncated = True
            break
        try:
            st = os.stat(f)
            version = file_version(f, st)
            files[rel] = st.st_size
            versions[rel] = hashlib.sha256(str(version).encode()).hexdigest()[:24] if version else str(time.time_ns())
        except OSError:
            continue
    index = dict(files=files, versions=versions, truncated=truncated)
    cached("tree", root, (time.time(), index), limit=12)
    return index


def web_tree(root):
    return web_index(root)["files"]


PROSE = {".md", ".markdown", ".txt", ".rst", ".tex", ".adoc", ".org", ".fountain"}
CJK = "\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff"


def web_words(root):
    hit = cached("words", root)
    if hit and time.time() - hit[0] < 10:
        return hit[1]
    words = files = 0
    runs = re.compile(fr"([{CJK}]+)|[^\W{CJK}]+")
    word = re.compile(fr"[^\W{CJK}]")
    for rel, f in walk_project(root):
        if rel.startswith(".jig/") or rel.lower().startswith("readme.") or os.path.splitext(rel)[1].lower() not in PROSE:
            continue
        try:
            with open(f, encoding="utf-8", errors="replace") as text:
                remaining, midword = 20_000_000, False
                while remaining and (chunk := text.read(min(remaining, 65536))):
                    if midword and word.match(chunk):
                        words -= 1
                    words += sum(m.end() - m.start() if m.lastindex else 1 for m in runs.finditer(chunk))
                    midword = bool(word.match(chunk[-1]))
                    remaining -= len(chunk)
            files += 1
        except OSError:
            continue
    cached("words", root, (time.time(), (words, files)))
    return words, files


IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml",
          ".ico": "image/x-icon", ".bmp": "image/bmp"}
MOVIES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska", ".avi": "video/x-msvideo"}
PAGE_BYTES = 400_000


def web_file(root, rel, offset=0):
    size = web_tree(root).get(rel)
    if size is None:
        return {"ok": False, "error": "no such file"}
    suffix = os.path.splitext(rel)[1].lower()
    if suffix in MOVIES:
        return {"ok": True, "path": rel, "size": size, "video": True, "mime": MOVIES[suffix]}
    mime = IMAGES.get(suffix)
    try:
        if (root / rel).resolve() != root.resolve() / rel:
            return {"ok": False, "error": "no such file"}
        with open(root / rel, "rb") as f:
            if mime and size <= 5_000_000:
                return {"ok": True, "path": rel, "size": size, "mime": mime, "image": base64.b64encode(f.read(5_000_001)).decode()}
            f.seek(max(0, offset))
            data = f.read(PAGE_BYTES + 4)
    except OSError as e:
        return {"ok": False, "error": e.strerror or str(e)}
    if b"\0" in data[:8000]:
        return {"ok": True, "path": rel, "size": size, "binary": True}
    end = min(len(data), PAGE_BYTES)
    while 0 < end < len(data) and data[end] & 0xC0 == 0x80:
        end -= 1
    return {"ok": True, "path": rel, "size": size, "offset": offset, "text": data[:end].decode("utf-8", "replace"),
            "next": offset + end if end < len(data) else None}


def web_verification(doc, state, counted):
    methods, matched = verification(doc), {}
    checkpoint = state.get("checkpoint") or {}
    panels = checkpoint.get("witnesses") or []
    if (counted and methods and isinstance(panels, list) and 0 < len(panels) == checkpoint.get("accepted") == state.get("accepted")
            and isinstance(panels[-1], dict) and panels[-1].get("verdict") == checkpoint.get("verdict")
            and panels[-1].get("stamp") == checkpoint.get("stamp") and witness_id(panels) == checkpoint.get("witness_id")):
        receipts = panels[-1].get("observations")
        if not observation_issue(doc, receipts):
            matched = {rid: receipts[rid]["tool"] for rid in methods}
    assets = dict.fromkeys(scenes(doc))
    ok, data = (state.get("checks") or {}).get("_views", (False, ""))
    if assets and ok is True and state.get("checking") is None and isinstance(data, str):
        last = parse(data)
        for name in assets:
            item = last.get(name) if isinstance(last, dict) else None
            if not isinstance(item, dict):
                continue
            size, count, views = item.get("extent"), item.get("elements"), item.get("views")
            if (isinstance(size, list) and len(size) == 3 and all(type(x) in (int, float) and 0 <= x <= 1e100 for x in size)
                    and type(count) is int and count > 0 and isinstance(views, list) and len(views) == 3):
                assets[name] = {"extent": size, "elements": count, "views": len(views)}
    movies = dict.fromkeys(videos(doc))
    ok, data = (state.get("checks") or {}).get("_video", (False, ""))
    if movies and ok is True and state.get("checking") is None and isinstance(data, str):
        last = parse(data)
        for name in movies:
            item = last.get(name) if isinstance(last, dict) else None
            fields = ("width", "height", "frames", "fps", "seconds")
            if (isinstance(item, dict) and type(item.get("audio")) is bool
                    and all(type(item.get(k)) in (int, float) and 0 < item[k] < 1e12 for k in fields)):
                movies[name] = {k: item[k] for k in (*fields, "audio")}
    return {"methods": methods, "matched": matched, "scenes": assets, "videos": movies}


def web_report(root, omitted=()):
    st, log = web_now(root), goal_log(root)
    m, checks = web_summary(root, log, st), st.get("checks") or {}
    status = {"met": f"Accepted after the whole-project audit and {m['finals']} consecutive review{'s' if m['finals'] != 1 else ''}" if m["finals"] else "Accepted (legacy record)",
              "running": "Still running: this is the project as it stands", "stopped": "Stopped before the goal was met"}.get(m["status"], m["status"])
    expired = m["stale"] or (m["status"] == "met" and (omitted or not current_result(root, st)))
    if expired:
        status = "Verification expired. Resume to verify the current files."
        checks = {}
    doc, _ = delivery_brief(root)
    score = f"Last check run: {passed(checks)}/{len(checks)} passed · " if checks else ""
    lines = [f"# {root.name}", "", f"{status} · {time.strftime('%Y-%m-%d %H:%M')}", "",
             f"{score}{totals(log)['sessions']} sessions for this wish.", ""]
    if omitted:
        lines += ["**Incomplete archive — files unavailable while packing:**", "", *[f"- `{p}`" for p in omitted], ""]
    if doc:
        lines += ["## Deliverables", "", doc["outcome"], ""]
        for name in doc["deliverables"]:
            available = delivered(root, name) and name not in omitted
            lines.append(f"- [`{name}`]({quote(name)})" if available else f"- Missing: `{name}`")
    lines += ["", "## Original wish", "", record(root / ".jig" / "goal.md"), ""]
    if doc:
        lines += ["## Requirements", "", *[f"- R{i}: {s}" for i, s in enumerate(doc["requirements"], 1)], ""]
        if doc["assumptions"]:
            lines += ["## Assumptions", "", *[f"- {s}" for s in doc["assumptions"]], ""]
    verdict = "" if expired or st.get("reviewing") else record(root / ".jig" / "verdict.md")
    counted = m["accepted"] and counted_verdict(doc, st.get("checkpoint") or {}, verdict)
    proof = web_verification(doc, {} if expired else st, counted)
    if proof["methods"] or proof["scenes"] or proof["videos"]:
        lines += ["## Direct verification", ""]
        for rid, method in proof["methods"].items():
            tool = proof["matched"].get(rid)
            result = f"matched via {tool} in the last counted review" if tool else "no counted observation shown"
            lines.append(f"- {rid} · {method}: {result}")
        for name, sample in proof["scenes"].items():
            result = "re-import and three views required"
            if sample:
                size = " × ".join(map(str, sample["extent"]))
                result = f"last import: {size} scene units, {sample['elements']} elements, {sample['views']} views"
            lines.append(f"- 3D `{name}` · {result}")
        for name, sample in proof["videos"].items():
            result = "decode and frame review required"
            if sample:
                sound = "with audio" if sample["audio"] else "without audio"
                result = (f"last decode: {sample['seconds']} s · {sample['width']} × {sample['height']} · "
                          f"{sample['frames']} frames at {sample['fps']} fps · {sound}")
            lines.append(f"- Movie `{name}` · {result}")
        lines.append("")
    if verdict:
        title = "Last acceptance review" if counted or m["status"] == "met" else "Last review (not counted)"
        lines += ["## " + title, "", verdict, ""]
    lines += ["## Checks", "", "From this folder: `python /path/to/jig.pyz --check` (Python 3.10+; judged `.md` checks also require a configured harness).", ""]
    if doc.get("preserve_files"):
        lines += ["In a detached copy, `_preserved` compares files with the goal-start hashes in `.jig/preserved.json` when available. "
                  "This checks consistency with the supplied record, not the authenticity of the archive.", ""]
    labels = {True: "pass", False: "FAIL", None: "no verdict"}
    lines += [f"- {labels[ok]}  `{name}`" for name, (ok, _) in sorted(checks.items())] or ["No current check results."]
    return "\n".join(lines)


def web_zip(root):
    out = tempfile.TemporaryFile()
    try:
        pack_project(root, out)
        out.seek(0)
        return out
    except BaseException:
        out.close()
        raise


def pack_project(root, out):
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        omitted = []
        for rel, f in walk_project(root, history=True):
            try:
                z.write(f, f"{root.name}/{rel}", compress_type=zipfile.ZIP_STORED if Path(rel).suffix.lower() in MOVIES else zipfile.ZIP_DEFLATED)
            except (OSError, ValueError):
                omitted.append(rel)
        doc, _ = delivery_brief(root)
        if names := doc.get("preserve_files"):
            course = (web_now(root).get("checkpoint") or {}).get("course") or {}
            before = original_files(root, course)
            if course.get("aligned") == scope_id(root, doc) and not reference_issue(names, before):
                packed = {"scope": course["aligned"], "sha256": {n: before[n] for n in names}}
                z.writestr(f"{root.name}/.jig/{PRESERVED}", json.dumps(packed, ensure_ascii=False))
        name = "JIG-REPORT.md"
        while f"{root.name}/{name}" in z.NameToInfo:
            name = "JIG-" + name
        z.writestr(f"{root.name}/{name}", web_report(root, omitted))


def record(path):
    return "" if path.is_symlink() or path.parent.is_symlink() else read(path)


def web_now(root):
    path, hit = root / ".jig" / "state.json", cached("state", root, limit=None)
    try:
        st = path.stat()
        version = file_version(path, st)
        if version and hit and hit[0] == version:
            return hit[1]
        now = parse(read(path))
        if isinstance(now, dict):
            if st.st_size <= 1 << 20:
                cached("state", root, (version, now), limit=None)
            return now
    except FileNotFoundError:
        return {}
    except OSError:
        pass
    return hit[1] if hit else {}


def web_proof(root):
    cache = cached("proof", root, limit=None)
    return cache if cache is not None else cached("proof", root, {}, limit=None)


def web_status(root, log, st=None):
    j = root / ".jig"
    if running(root):
        return "running"
    if goal_met(log) and not pending_goal(root):
        if current_result(root, web_now(root) if st is None else st, web_proof(root)):
            return "met"
    return "stopped" if (j / "goal.md").exists() else "new"


def web_missions(email, owners=None):
    """Missions visible to `email`: local/admin see every mission on this machine; team users see their own."""
    owners = load(runtime.OWNERS, {}) if owners is None else owners
    roots = [Path(p) for p in dict.fromkeys([*read(runtime.MISSIONS).splitlines(), *owners]) if p.strip()]
    roots += [WEB["root"]] * bool(WEB["root"] and WEB["root"] not in roots)
    privileged = is_privileged(email)
    return [r for r in roots if (privileged or (owners.get(str(r)) or {}).get("owner") == email) and os.path.exists(r / ".jig" / "goal.md")]


def web_summary(root, log=None, st=None, who=None):
    if st is None:
        st = web_now(root)
    if log is None:
        log = goal_log(root)
    if who is None:
        who = owner_of(root)
    checks, plan = st.get("checks") or {}, plan_of(record(root / ".jig" / "notes.md"))
    status = web_status(root, log, st)
    stale = status == "stopped" and goal_met(log) and not pending_goal(root)
    if status == "stopped" and st.get("accepted") and st.get("checkpoint") and not stale:
        stale = not current_result(root, st, web_proof(root), final=False)
    checking = st.get("checking") if status == "running" else None
    results = [] if stale else [ok for _, ok in checking] if checking is not None else [v[0] for v in checks.values() if v]
    latest = event_time(log[-1]) if log else None
    if status == "running" and st.get("since"):
        latest = max(latest or 0, st["since"])
    checkpoint = st.get("checkpoint") or {}
    course = checkpoint.get("course") or {}
    objections = course.get("open", {}).get("plan", [])
    planning = not stale and status != "met" and (bool(objections) or not checkpoint.get("scope") and bool(course))
    recorded = recorded_reviews(log) if status == "met" else 0
    accepted = recorded or st.get("accepted") or 0
    finals = recorded or st.get("finals") or (accepted if status == "met" else required_reviews(root))
    return {"root": str(root), "name": root.name, "status": status, "doing": st.get("doing"), "since": st.get("since"),
            "planning": planning, "objections": len(objections), "proposed": len(check_files(root)) if planning else 0,
            "pass": results.count(True), "total": len(results), "pending": results.count(None), "owner": who.get("owner"),
            "plan": [sum(d for d, _ in plan), len(plan)], "model": who.get("model"), "accepted": 0 if stale else accepted,
            "finals": finals, "kind": kind_of(root), "last": latest, "stale": stale,
            "goal": " ".join(record(root / ".jig" / "goal.md").split())[:200]}


def web_snapshot(root, who=None):
    log = cached("logs", root, limit=None)
    if log is None:
        log = cached("logs", root, GoalLog(root / ".jig" / "log.md"), limit=None)
    now = web_now(root)
    log.update()
    return web_summary(root, log, now, who), log, now


def web_mission(root, snapshot=None, who=None):
    j = root / ".jig"
    summary, log, now = snapshot or web_snapshot(root)
    since = event_time(log.first if isinstance(log, GoalLog) else log[0]) if log else None
    live = summary["status"] == "running"
    doc, _ = delivery_brief(root)
    verdict = record(j / "verdict.md")
    reviewing = live and (now.get("reviewing") or (now.get("doing") or "").startswith("reviewer (accept)"))
    checkpoint = now.get("checkpoint")
    counted = bool(summary["accepted"] and not reviewing and isinstance(checkpoint, dict) and counted_verdict(doc, checkpoint, verdict))
    if summary["stale"]:
        now = {**now, "checks": {}, "accepted": 0, "feedback": ""}
    proof = web_verification(doc, now, counted)
    checks = now.get("checks") or {}
    summaries = {n: (True, "") for n in ("_views", "_video") if checks.get(n, (False,))[0] is True}
    if summaries:
        now = {**now, "checks": {**checks, **summaries}}
    if isinstance(checkpoint, dict):
        now = {**now, "advice": "", "checkpoint": {k: v for k, v in checkpoint.items() if k not in ("course", "witnesses")}}
    lines = log[-3000:]
    return {**summary, "goal": record(j / "goal.md"), "notes": record(j / "notes.md"), "dispute": record(j / "dispute.md")[:2000],
            "brief": doc, "proof": proof, "mode": requested_kind(root), "revision": pending_goal(root),
            "outputs": {name: delivered(root, name) for name in doc.get("deliverables", [])},
            "verdict": "" if reviewing or summary["stale"] else verdict, "evidence": {} if reviewing or summary["stale"] else evidence_of(verdict), "counted": counted,
            "deletes": "folder" if web_disposable(root, who) else "records", "words": web_words(root) if summary["kind"] == "writing" else None,
            "state": now, "log": lines, "times": [event_time(line) for line in lines], "usage": totals(log),
            "since": since, "git": web_git(root, since), "models": web_models(log, now),
            "session": web_session(now.get("sid")) if live and now.get("sid") else None}


def web_models(log, now):
    if now.get("models"):
        return now["models"]
    for sid in reversed(re.findall(r"--resume ([0-9a-f-]{36})", "\n".join(log[-50:]))):
        files = transcripts(sid)
        if files and files[0].name == f"{sid}.jsonl":
            found = web_transcript(files[0]).models
            if found:
                return sorted(found)
    return []


def web_workspace(email):
    base = workspace_root()
    if email == "local":
        return base
    local_part, _, dom = email.partition("@")
    configured_domain = gateway.domain()
    folder = local_part if configured_domain and dom == configured_domain else email
    return base / re.sub(r"[^a-z0-9._-]", "_", folder)


def web_disposable(root, info=None):
    """Whether deleting the mission deletes its folder: only a folder the dashboard made for it in a user's workspace."""
    if info is None:
        info = owner_of(root)
    if info.get("managed") is not True or not info.get("owner"):
        return False
    try:
        r = Path(os.path.realpath(root))
        expected = Path(os.path.realpath(web_workspace(info["owner"])))
        return r.parent == expected and r != expected and not holds_jig(r)
    except (OSError, ValueError):
        return False
