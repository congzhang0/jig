"""Brief validation, project and check inventories, original file comparisons and handoff fingerprints."""

import hashlib
import json
import os
import re
from pathlib import Path

from . import config
from .prompts import KINDS
from .runtime import file_version, goal_queue, load, parse, read

JUDGE_CHARS = 300_000
NO_ORIGIN = "Goal-start comparison unavailable. Restore the saved inventory from backup, not from the current work."
PRESERVED = "preserved.json"  # detached --check only; never a substitute for the runner's own inventory
ARROW = r"(?:=>|⇒|→|➜|⟹|->)"

BUILD_DIRS = {"build", "dist", "target"}
JUNK = BUILD_DIRS | {"node_modules", "__pycache__", "venv", ".venv", "env", "site-packages", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox",
             ".idea", ".vscode", ".cache"}  # rebuilt from the project, not part of what is handed over
KEEP = (".jig/goal.md", ".jig/kind", ".jig/brief.json", ".jig/notes.md", ".jig/log.md", ".jig/verdict.md")  # also the checks


def walk_project(root, history=False, *, onerror=None, review_outputs=None):
    """(path in the project, file) for what is handed to the user: the project without caches and virtual environments, the checks
    that prove it, the goal and notes, and with history, the git repository."""
    # Named outputs come first, even if inside e.g. dist/ or beyond the file browser's normal limit.
    primary, bundles = set(), set()
    # The review guard excludes editable rules, but includes build outputs even before a first brief names them.
    skip = JUNK if review_outputs is None else (JUNK - BUILD_DIRS) | {".jig"}
    for name in (delivery_brief(root)[0].get("deliverables", []) if review_outputs is None else review_outputs):
        path = root / name
        # A delivered dist/index.html is not usable without its sibling scripts, styles and data.
        bundles.update(p for p in path.parents if p.name in BUILD_DIRS)
        if delivered(root, name):
            primary.add(path)
            yield name, str(path)
    for top, dirs, names in os.walk(root, onerror=onerror):
        here = os.path.relpath(top, root).replace(os.sep, "/")
        dirs[:] = sorted(d for d in dirs if (d == "checks" if here == ".jig" else (d not in skip or Path(top, d) in bundles) and (history or d != ".git"))
                         and not os.path.exists(os.path.join(top, d, "pyvenv.cfg")) and not os.path.islink(os.path.join(top, d)))
        for n in sorted(names):
            rel, f = n if here == "." else f"{here}/{n}", os.path.join(top, n)
            if Path(f) in primary or (rel.startswith(".jig/") and rel not in KEEP and not rel.startswith(".jig/checks/")) or os.path.islink(f) or not os.path.isfile(f):
                continue
            yield rel, f


def requested_kind(root):
    mode = read(root / ".jig" / "kind")
    return mode if mode in KINDS or mode == "auto" else "code"  # pre-auto CLI missions had no kind file


def delivery_path(name):
    """A concrete portable project-relative file name, never a control file, glob or directory."""
    return (not any(c in name for c in "\\:*?\0\r\n") and
            all(p.casefold() not in ("", ".", "..", ".git", ".jig") for p in name.split("/")))


def verification(doc):
    if "verify" not in doc and doc.get("kind") == "research":
        return {f"R{i+1}": "source" for i in range(len(doc["requirements"]))}
    return doc.get("verify", {})


def needs_inventory(doc):
    return bool(doc.get("preserve_files") or doc.get("source_files") and "source" in verification(doc).values())


def scenes(doc):
    names = doc.get("deliverables", [])
    formats = {".glb", ".gltf", ".stl", ".blend", ".fbx", ".dae", ".3mf", ".step", ".stp", ".scad", ".usdz", ".usd", ".usda", ".usdc"}
    if doc.get("kind") in ("3d", "mixed", "design"):
        formats.update((".obj", ".ply"))
    matched = [n for n in names if n in doc.get("scenes", []) or Path(n).suffix.lower() in formats]
    return matched or (names[:1] if doc.get("kind") == "3d" else [])


VIDEO_FORMATS = {".mp4": "mov", ".m4v": "mov", ".mov": "mov", ".mkv": "matroska", ".webm": "matroska", ".avi": "avi"}


def videos(doc):
    return [n for n in doc.get("deliverables", []) if Path(n).suffix.lower() in VIDEO_FORMATS]


def video_sheets(doc):
    return {name: f".jig/frames/{i:04}.png" for i, name in enumerate(videos(doc), 1)}


def _legacy_render_key() -> str:
    """Optional alternate brief key declared by an organization overlay for pre-existing missions."""
    key = (config.site_defaults().get("comfy_defaults") or {}).get("legacy_brief_key")
    return key if isinstance(key, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,31}", key) else ""


def render_enabled(doc):
    """Whether the brief authorizes jig's ComfyUI media pipeline."""
    if doc.get("render"):
        return True
    legacy = _legacy_render_key()
    return bool(legacy and doc.get(legacy))


def render_refs(doc):
    """Authorized project-relative reference images for media generation."""
    if "render_refs" in doc:
        return doc.get("render_refs")
    legacy = _legacy_render_key()
    if legacy and f"{legacy}_refs" in doc:
        return doc.get(f"{legacy}_refs", [])
    return []


def video_issue(doc):
    names, specs = videos(doc), doc.get("videos", {})
    legacy = _legacy_render_key()
    flag_key = "render" if "render" in doc else legacy if (legacy and legacy in doc) else None
    gen = doc.get(flag_key, False) if flag_key else False
    if doc["kind"] == "video" and not names:
        return "Video requires a playable deliverable for every episode, not a script or storyboard."
    if not isinstance(specs, dict) or set(specs) != set(names) or len(set(map(Path, names))) != len(names):
        return 'Map every distinct movie path in deliverables to its specification in videos, e.g. "videos":{"film.mp4":{"seconds":10,"width":640,"height":384,"audio":true}}.'
    if type(gen) is not bool or gen and (doc["kind"] not in ("video", "mixed", "design", "writing") or any(not n.lower().endswith(".mp4") for n in names)):
        return "render must be a boolean; the media pipeline renders MP4 movies and PNG stills for video, mixed, design or writing wishes."
    for name, spec in specs.items():
        if not isinstance(spec, dict) or set(spec) != {"width", "height", "seconds", "audio"}:
            return f"videos: specify width, height, seconds and audio for {name}."
        w, h, seconds = spec["width"], spec["height"], spec["seconds"]
        if (type(seconds) not in (int, float) or not 0 < seconds <= 86400 or type(spec["audio"]) is not bool
                or any(type(d) is not int or not 1 <= d <= 16384 for d in (w, h))):
            return f"videos: use positive pixel dimensions, seconds (at most 24h), and boolean audio for {name}."
        if gen and (min(w, h) < 128 or min(w, h) > 720 or max(w, h) > 1280 or w % 16 or h % 16 or round(seconds * 24) < 2):
            return f"Rendered movies need multiples of 16 from 128 up to 1280×720 (or portrait), at least two frames: {name}."
    refs = render_refs(doc)
    if (not isinstance(refs, list) or refs and not gen or any(not isinstance(n, str) or not delivery_path(n)
            or Path(n).suffix.lower() not in (".jpg", ".jpeg", ".png") or any(p.startswith(".") for p in Path(n).parts) for n in refs)):
        return "render_refs: list only authorized project-relative, non-hidden PNG/JPEG inputs for media generation."
    if gen and set(map(Path, names)) & set(map(Path, doc.get("preserve_files", []))):
        return "Never render over an original to preserve. Use new MP4 paths."
    return ""


def input_issue(doc):
    """Only explicitly assigned references, not every path mentioned (possibly forbidden) in a goal."""
    ids = {f"R{i+1}" for i in range(len(doc["requirements"]))}
    rules = verification(doc)
    if (not isinstance(rules, dict) or rules.keys() - ids or any(v not in ("source", "run", "read") for v in rules.values())
            or doc["kind"] == "research" and "source" not in rules.values()):
        return 'verify must map real IDs to source, run or read. Research needs source evidence, e.g. "verify":{"R1":"source"}.'
    assets = doc.get("scenes", [])
    if not isinstance(assets, list) or any(n not in doc["deliverables"] for n in assets):
        return "scenes must list only principal 3D deliverables."
    focus = doc.get("first_slice", [])
    if not isinstance(focus, list) or any(not isinstance(n, str) or n not in ids for n in focus):
        return 'first_slice must name real requirement IDs, e.g. ["R1"].'
    if "trial" in doc:
        trial = doc["trial"]
        checks = trial.get("checks") if isinstance(trial, dict) else None
        if (not isinstance(checks, list) or not 1 <= len(checks) <= 6 or trial.get("file") not in doc["deliverables"]
                or not re.fullmatch(r"[\w -][\w ./-]*", trial["file"]) or any(p.startswith(".") for p in Path(trial["file"]).parts)
                or not all(isinstance(n, str) and re.fullmatch(r"[\w -][\w .-]*\.py", n) and not n.startswith("_") for n in checks)):
            return "Omit trial or specify one ordinary text deliverable and 1–6 local Python check filenames."
    for key in ("source_files", "preserve_files"):
        names = doc.get(key, [])  # leave absent keys absent: older scopes have already been fingerprinted
        if not isinstance(names, list) or not all(isinstance(n, str) and n == n.strip() and delivery_path(n) for n in names):
            return f"{key} must list exact project-relative file paths with /. Use [] if inapplicable."
        paths = set(map(Path, names))
        if len(paths) != len(names) or any(os.path.normcase(d) in JUNK for p in paths for d in p.parts[:-1]):
            return f"Use distinct ordinary project files in {key}, not build, cache or environment paths."
        if key == "source_files" and (paths.intersection(map(Path, doc["deliverables"])) or any(part.startswith(".") for p in paths for part in p.parts)):
            return "Use independent, non-hidden inputs in source_files, not the deliverables themselves."
    return video_issue(doc)


def delivery_brief(root):
    """Validated reviewer interpretation, or the specific correction needed before a builder can run."""
    path = root / ".jig" / "brief.json"
    raw = read(path).removeprefix("\ufeff") if path.exists() else ""
    try:
        doc = json.loads(raw) if raw else {}
    except json.JSONDecodeError as e:  # name the defect: asking only for a "kind" again sends sessions in circles
        near = raw[max(0, e.pos - 40):e.pos + 20]
        return {}, f".jig/brief.json is not valid JSON ({e}; near {near!r}). Rewrite the whole file as one valid JSON object."
    doc = doc if isinstance(doc, dict) else {}
    mode = requested_kind(root)
    if not isinstance(doc.get("kind"), str) or doc["kind"] not in KINDS or mode not in ("auto", doc["kind"]):
        return {}, f"Write .jig/brief.json with kind {mode if mode != 'auto' else 'one of ' + ', '.join(KINDS)}."
    if not isinstance(doc.get("outcome"), str) or not doc["outcome"].strip():
        return {}, "State the user's intended outcome in .jig/brief.json."
    for key in ("deliverables", "requirements", "assumptions"):
        items = doc.get(key, [] if key == "assumptions" else None)
        if not isinstance(items, list) or (not items and key != "assumptions") or not all(isinstance(s, str) and s.strip() for s in items):
            return {}, f"{key} must be a list of nonempty strings in .jig/brief.json."
        doc[key] = [s.strip() for s in items]
        if len(set(doc[key])) != len(items):
            return {}, f"Remove duplicate {key} from .jig/brief.json."
    if not all(map(delivery_path, doc["deliverables"])):
        return {}, "Use exact project-relative deliverable paths with /, no globs, .jig, .git or parent folders."
    if issue := input_issue(doc):
        return {}, issue
    return doc, ""


def kind_of(root):
    mode = requested_kind(root)
    return delivery_brief(root)[0].get("kind", mode) if mode == "auto" else mode


def scope_text(root):
    doc, _ = delivery_brief(root)
    mode = requested_kind(root)
    lines = ["Automatic: infer the kind from the desired result, not keywords or input extensions." if mode == "auto" else f"Required kind: {mode}"]
    if doc:
        lines += [f"Outcome: {doc['outcome']}", "Deliver: " + ", ".join(doc["deliverables"])]
        if doc.get("first_slice"):
            lines.append("First usable slice (not the whole wish): " + ", ".join(doc["first_slice"]))
        if doc.get("trial"):
            lines.append("Local trial candidates (never acceptance): " + json.dumps(doc["trial"], ensure_ascii=False))
        if doc.get("source_files"):
            lines.append("Verify against original inputs: " + ", ".join(doc["source_files"]))
        if doc.get("preserve_files"):
            lines.append("Keep unchanged (_preserved, goal-start SHA-256): " + ", ".join(doc["preserve_files"]))
        if rules := verification(doc):
            lines.append("Acceptance observations (verify): " + json.dumps(rules))
        if assets := scenes(doc):
            lines.append("3D re-import and rendered views: " + ", ".join(assets))
        if movies := video_sheets(doc):
            # media.measure samples 12 frames at fps=12/seconds:round=up: tile k (row-major, 4 per row) shows k*seconds/12, within one frame.
            lines.append("Movies (actual decoded frames for review; sheet tiles are evenly spaced in time, NOT one per second or shot): " + json.dumps(
                {n: {**doc["videos"][n], "sheet": p, "tile_seconds": [round(k * doc["videos"][n]["seconds"] / 12, 2) for k in range(12)]}
                 for n, p in movies.items()}, ensure_ascii=False))
            if render_enabled(doc):
                lines.append("ComfyUI rendering planned. Only these project images may be sent: " + json.dumps(render_refs(doc), ensure_ascii=False))
                lines.append("After rendering, .jig/shots/index.json maps shot IDs to start/end seconds and thumbnail sheets.")
        lines += [f"R{i}: {s}" for i, s in enumerate(doc["requirements"], 1)]
        lines += ["Assumption (not a requirement): " + s for s in doc["assumptions"]]
    return "\n".join(lines)


def delivered(root, name):
    path = root / name
    try:
        return path.resolve() == path and path.is_file() and path.stat().st_size > 0
    except (OSError, RuntimeError):
        return False


def text_view(path, room=JUDGE_CHARS):
    """Keep byte-level evidence even when distinct files have the same decoded display text."""
    with path.open("rb") as src:
        raw = src.read(4 * room + 4)  # at most four bytes per character plus an optional BOM, then one byte to detect overflow
    if len(raw) > 4 * room + 3 or b"\0" in raw:
        return None, {}
    try:
        body, valid = raw.decode("utf-8-sig"), True
    except UnicodeDecodeError:
        body, valid = raw.decode("utf-8-sig", "replace"), False
    crlf = body.count("\r\n")
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > room:
        return None, {}
    lines = text.removesuffix("\n").split("\n") if text else []
    return text, {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "valid_utf8": valid,
                  "utf8_bom": raw.startswith(b"\xef\xbb\xbf"), "crlf": crlf, "lf": body.count("\n") - crlf, "cr": body.count("\r") - crlf,
                  "final_newline": text.endswith("\n"), "lines": len(lines), "blank_lines": sum(not s.strip() for s in lines),
                  "tabs": text.count("\t"), "leading_space_lines": sum(s != s.lstrip() for s in lines),
                  "trailing_space_lines": sum(s != s.rstrip() for s in lines)}


def check_files(root, only=()):
    files = [f for f in sorted((root / ".jig" / "checks").glob("[!_]*")) if f.suffix in (".py", ".md") and f.is_file()
             and (not only or any(word in f.stem for word in only))]
    names = [f.stem for f in files]
    if len(set(names)) != len(files):  # e.g. style.md and style.py are two independent results
        names = [f.name for f in files]
    return dict(zip(names, files))


def passed(res):
    return sum(ok is True for ok, _ in res.values())


def scope_id(root, doc):
    if not doc:
        return ""
    inputs = [read(root / ".jig" / "goal.md"), requested_kind(root), doc]
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def file_digest(path):
    content = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(256 << 10), b""):
            content.update(block)
    return content.digest()


def unreadable(error):
    raise error  # a partial directory listing cannot establish absence


def project_hashes(root):
    """Keep the comparison population stable even when the brief later names a build directory."""
    return {name: file_digest(path).hex() for name, path in walk_project(root, onerror=unreadable)
            if not name.startswith(".jig/") and JUNK.isdisjoint(name.split("/")[:-1])}


def original_files(root, course):
    """A new goal is the only operation allowed to establish the reference bytes."""
    if not course.get("origin"):
        return None
    try:
        data = goal_queue(root).with_suffix(".origin").read_bytes()
    except OSError:
        return None
    if hashlib.sha256(data).hexdigest() == course["origin"]:
        originals = parse(data)
        if isinstance(originals, dict):
            return originals
    return None


def reference_issue(names, before):
    if not isinstance(before, dict):
        return NO_ORIGIN
    unknown = [n for n in names if n not in before]
    if unknown:
        return "Not in the original inventory; verify the paths and scope of preserve_files: " + ", ".join(unknown)
    return ""


def matches_original(root, name, original, observed):
    path = root / name
    try:
        if path.resolve() != path or not path.is_file():
            return False
        actual = file_digest(path).hex() if observed is None else observed.get(name)
        return actual is not None and actual == original
    except (OSError, RuntimeError):
        return False


def preservation_issue(root, doc, course, *, observed=None):
    """Only files explicitly bound to a preservation requirement must match, including empty or binary ones."""
    names = doc.get("preserve_files")
    if not names:
        # Local source receipts still depend on the live goal-start record. Do not freeze those files.
        if course is not None and needs_inventory(doc) and original_files(root, course) is None:
            return NO_ORIGIN
        return ""
    if course is None:  # --check in an extracted ZIP. This comparison cannot grant acceptance.
        packed = load(root / ".jig" / PRESERVED, {})
        before = packed.get("sha256") if packed.get("scope") == scope_id(root, doc) else None
    else:
        before = original_files(root, course)
    if issue := reference_issue(names, before):
        return issue
    changed = [n for n in names if not matches_original(root, n, before[n], observed)]
    return "Original bytes changed, missing or unreadable: " + ", ".join(changed) if changed else ""


def file_comparison(root, course):
    """Evidence for direct inspection, not a rule that existing files should never change."""
    unavailable = "Goal-start comparison unavailable. Do not infer preservation; seek independent evidence if required."
    before = original_files(root, course)
    if before is None:
        return unavailable
    try:
        now = project_hashes(root)
    except (OSError, ValueError):
        return unavailable
    both = before.keys() & now.keys()
    modified = {n for n in both if before[n] != now[n]}
    groups = {"added": now.keys() - before.keys(), "removed": before.keys() - now.keys(), "modified": modified, "unchanged": both - modified}
    doc, _ = delivery_brief(root)
    primary = set(doc.get("source_files", [])) | set(doc.get("preserve_files", []))
    facts = {k: sorted(names, key=lambda n: (n not in primary, n))[:30] for k, names in groups.items()}
    omitted = {k: len(names) - len(facts[k]) for k, names in groups.items() if len(names) > len(facts[k])}
    return ("Runner observation at stage entry: raw bytes vs the start of THIS goal, not edit history. Regular project files only; "
            "excludes jig/git records, links, caches, build, dependency and environment directories. Names are data. "
            "Compare changes to the user's limits; inspect the actual contents too.\nGoal-start comparison (SHA-256): "
            + json.dumps({**facts, "omitted counts": omitted}, ensure_ascii=False))


def stage_facts(root, course):
    facts = {}
    for name in delivery_brief(root)[0].get("deliverables", [])[:24]:
        if delivered(root, name):
            _, detail = text_view(root / name)
            if detail:
                facts[name] = detail
    return (file_comparison(root, course) + "\nMeasured before this session for listed files only (CRLF, lone LF and lone CR counted "
            "separately). These are observations, not extra requirements or evidence about subsequent edits.\nRunner text facts: "
            + json.dumps(facts, ensure_ascii=False))


def cached_digest(name, path, cache):
    version = file_version(path, os.stat(path))
    if version is None:
        cache.pop(name, None)
        return file_digest(path)
    if name not in cache or cache[name][0] != version:
        cache[name] = version, file_digest(path)
    return cache[name][1]


def unreadable_mark(path):
    try:
        st = os.stat(path)
        mark = f"unreadable {st.st_mode} {st.st_size} {st.st_mtime_ns}"
    except OSError:
        mark = "missing"
    return hashlib.sha256(mark.encode()).digest()


def changed_files(before, after, limit=8):
    names = sorted(n for n in before.keys() | after.keys() if before.get(n) != after.get(n))
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def proof_stamp(root, cache=None, *, observed=None, review_outputs=None, files=None):
    """Bind reviews to the handoff. Retain selected digests from this same pass, never from a second read."""
    digest = hashlib.sha256()
    stale, blocked = set(cache or ()), []
    # An unreadable file or folder must not stall the wish for good: it is marked, and a session can then fix it.
    for name, path in walk_project(root, onerror=lambda e: blocked.append(str(e.filename)), review_outputs=review_outputs):
        if name in (".jig/log.md", ".jig/notes.md", ".jig/verdict.md"):
            continue
        stale.discard(name)
        try:
            value = file_digest(path) if cache is None or len(cache) >= 5000 and name not in cache else cached_digest(name, path, cache)
        except OSError:
            value = unreadable_mark(path)
        if observed is not None and name in observed:
            observed[name] = value.hex()
        if files is not None:
            files[name] = value
        digest.update(os.fsencode(name) + b"\0" + value)
    for name in sorted(blocked):
        digest.update(b"unreadable\0" + os.fsencode(name))
    if cache is not None:
        for name in stale:
            cache.pop(name, None)
    return digest.hexdigest()


def check_versions(root):
    """Stable file identities, even when adding a Markdown check changes all the display names."""
    checks = root / ".jig" / "checks"
    return {f.relative_to(checks).as_posix(): file_digest(f).hex()
            for f in checks.rglob("*") if f.is_file() and "__pycache__" not in f.parts}


def check_samples(root, versions):
    """Retain bounded before-images of criteria, not just opaque hashes, when a later reviewer proposes dropping them."""
    files = [n for n in versions if Path(n).suffix in (".py", ".md")]
    size = min(2048, 64000 // max(1, len(files)))
    samples = {}
    for name in files:
        with (root / ".jig" / "checks" / name).open(encoding="utf-8", errors="replace") as src:
            text = src.read(size + 1)
            if len(text) > size:
                tail = text
                for block in iter(lambda: src.read(65536), ""):
                    tail = (tail[-size:] + block)[-max(1, size):]
                text += tail
            else:
                text = text.strip()
        samples[name] = text if len(text) <= size else (text[:size//2] + " … " + text[-max(1, size//2):])[:size]
    return samples


def proposed_changes(root, course, doc):
    versions = check_versions(root)
    samples = check_samples(root, versions)
    changes = {n: {"before": course.get("samples", {}).get(n, "see prior coverage"), "after": samples.get(n, "removed or non-text fixture")}
               for n, old in course.get("suite", {}).items() if versions.get(n) != old}
    return {"first interpretation": course["anchor"], "last approved": course["brief"], "criteria changes (excerpts)": changes,
            "removed or revised": replacements(course, doc, versions), "reason": record_line(root, "Revision|修订")}


def arrowed(text):
    """Models write ⇒ or → for =>: read the first such arrow as the separator the rules ask for."""
    return text if "=>" in text else re.sub(rf"\s*{ARROW}\s*", " => ", text, count=1)


def record_lines(root, label):
    found, lines = [], read(root / ".jig" / "notes.md").splitlines()
    # Models decorate the label: "- **Revision:** a => b", "Revision (dispute R2): a => b", "Revision（计数口径）：a ⇒ b", "Revision 2: a => b".
    pattern = (r"\s*(?:[-*+] |\d+[.)] )?(?:\[[ xX]\] )?[*_`]*(?:" + label + r")[*_`]*(?:\s*#?\d+)?"
               r"(?:\s*(?:\([^()\n]{0,160}\)|（[^（）\n]{0,160}）))?[*_`]*\s*[:：][*_`]*\s*(.+)")
    for i, line in enumerate(lines):
        if not (m := re.fullmatch(pattern, line, re.I)):
            continue
        text, j = m[1], i + 1
        while (not re.search(ARROW, text) and j < len(lines) and len(text) < 4000  # an entry wrapped over indented lines
               and re.match(r"[ \t]+(?![-*+] |\d+[.)] |#)\S", lines[j])):
            text, j = f"{text} {lines[j].strip()}", j + 1
        if re.search(rf"\S\s*{ARROW}\s*\S", text):
            found.append(text[:4000])
    return found


def record_line(root, label):
    lines = record_lines(root, label)
    return lines[-1] if lines else ""


def approved_revision(course, text):
    """Whether this Revision line served already. Approvals are kept as digests; older jig kept the first 600 characters."""
    key = hashlib.sha256(text.encode()).hexdigest()
    return any(a in (text, key) or len(a) == 600 and text.startswith(a)
               for a in (course.get("revision"), *course.get("revisions", [])) if a)


def fresh_revision(root, course):
    """The newest Revision not yet approved, wherever the reviewer put it in the notes."""
    lines = record_lines(root, "Revision|修订")
    if "revisions" not in course:  # approved before jig remembered every line: only the last one is trustworthy
        return lines[-1] if lines else ""
    return next((r for r in reversed(lines) if not approved_revision(course, r)), lines[-1] if lines else "")


def replacements(course, doc, versions):
    """Names and text of earlier obligations a new proposal must account for, including failing checks."""
    old = course.get("brief", {})
    terms = [s for k in ("deliverables", "requirements") for s in old.get(k, []) if s not in doc[k]]
    terms += [f"{key}: {s}" for key in ("source_files", "preserve_files") for s in old.get(key, []) if s not in doc.get(key, [])]
    before, after = verification(old), verification(doc)
    for i, clause in enumerate(old.get("requirements", [])):
        rid = f"R{i+1}"
        if rid in before and (after.get(rid) != before[rid] or i >= len(doc["requirements"]) or doc["requirements"][i] != clause):
            terms.append(f"verify {rid}: {before[rid]}")
    terms += [f"scene: {name}" for name in scenes(old) if name not in scenes(doc)]
    terms += [f"video: {name} {spec}" for name, spec in old.get("videos", {}).items() if doc.get("videos", {}).get(name) != spec]
    if old and (render_enabled(old), render_refs(old)) != (render_enabled(doc), render_refs(doc)):
        terms.append("media rendering or authorized reference inputs")
    tests = [n for n, digest in course.get("suite", {}).items() if versions.get(n) != digest]
    return terms + ["checks/" + n for n in tests]


def readable_text(root, name, *, source=False):
    if not delivered(root, name):
        return False
    try:
        if not source:  # a sample suffices to allocate output inspections; checks still need to prove the format
            with (root / name).open("rb") as f:
                return b"\0" not in f.read(4096)
        if any((root / p / "pyvenv.cfg").is_file() for p in Path(name).parents if p.parts):
            return False
        with (root / name).open(encoding="utf-8-sig") as f:
            content = False
            for block in iter(lambda: f.read(65_536), ""):
                if "\0" in block:
                    return False
                content = content or bool(block.strip())
            return content
    except (OSError, UnicodeError):
        return False


def readable_outputs(root, doc):
    return [name for name in doc.get("deliverables", []) if readable_text(root, name)]


def panel_version(root, stamp=""):
    return (stamp or proof_stamp(root), *(hashlib.sha256(read(root / ".jig" / name).encode()).hexdigest()
                                          for name in ("notes.md", "verdict.md", "dispute.md")))


def approved_plan(root, progress):
    course = progress["course"]
    return (bool(progress["scope"]) and not course.get("open", {}).get("plan")
            and progress["scope"] == course.get("aligned") == scope_id(root, delivery_brief(root)[0])
            and course.get("suite") == check_versions(root))
