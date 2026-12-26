"""Validate plans, verdicts and approvals against fresh tool observations and inspection receipts."""

import base64
import hashlib
import json
import os
import re
from collections import deque
from pathlib import Path

from . import harness, runtime
from .project import (
    check_files, delivered, delivery_brief, matches_original, original_files,
    preservation_issue, proof_stamp, readable_outputs, scenes, scope_id, verification, video_sheets, videos,
)
from .prompts import KINDS
from .runtime import Usage, parse, read

FINALS = 3  # default consecutive acceptance reviews required before a wish is fulfilled
MIN_REVIEWS, MAX_REVIEWS = 1, 5


def required_reviews(root) -> int:
    """Consecutive acceptance reviews configured for this wish (.jig/reviews), defaulting to FINALS."""
    raw = read(root / ".jig" / "reviews").strip()
    return int(raw) if raw.isdigit() and MIN_REVIEWS <= int(raw) <= MAX_REVIEWS else FINALS


def plan_rows(notes):
    """One parser for the gate, the prompt excerpt and the specialists' line numbers. Sub-headings stay inside the Plan."""
    level = 0  # heading depth of the open Plan section
    for number, line in enumerate(notes.splitlines(), 1):
        if heading := re.match(r"(#{1,6})\s", line):
            if not level or len(heading[1]) <= level:
                level = len(heading[1]) if re.match(r"#{1,6}\s+(?:(?:the\s+)?plan\b|(?:任务|执行|工作)?计划)", line, re.I) else 0
        elif level and (m := re.fullmatch(r"\s*[-*]\s+\[([ xX])\](.*)", line)):
            yield number, m


def plan_of(notes):
    """The `## Plan` checklist the sessions keep at the top of the notes: [(done, text)]."""
    items = []
    for _, m in plan_rows(notes):
        text = re.sub(r"\*\*|__|`", "", m[2]).strip()
        items.append((m[1] != " " and bool(text), text))
    return items


def evidence_of(text):
    """Return the identified rows, not a verdict inferred from check marks anywhere in the file."""
    rows = {}
    for line in text.splitlines():
        m = re.fullmatch(r"[-*]\s+\[([ xX])\]\s+(R[1-9]\d*)\s*[:：]\s*(\S.*)", line.strip())
        if m:
            rows[m[2]] = (m[1] != " ", m[3].strip())
    return rows


def verdict_issue(text, requirements):
    """Explain exactly which evidence the next review needs, rather than just rejecting a verdict."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 2 or lines.pop().strip(" *`#").upper() != "VERDICT: MET":
        return "Inspect the outstanding gaps in .jig/verdict.md. Only after proving all requirements end with VERDICT: MET."
    if not requirements:  # older missions used free-form requirement: evidence lines
        return "" if all(re.fullmatch(r"[-*]\s+\[[xX]\]\s+[^:：]+[:：]\s*\S.*", line) for line in lines) else "Missing evidence."
    rows = evidence_of(text)
    missing = [f"R{i+1}" for i in range(len(requirements)) if f"R{i+1}" not in rows]
    if missing:
        return "Missing evidence for: " + ", ".join(missing) + ". Use - [x] R1: action => observation."
    if len(lines) != len(requirements):
        return (f"Use exactly one row per brief ID ({len(requirements)} rows) and no other lines before the final VERDICT line; "
                f"found {len(lines)}. Move commentary into the rows or into .jig/notes.md.")
    empty = {"ok", "pass", "passed", "yes", "done", "checked", "verified", "true", "correct", "n/a", "tbd", "todo",
             "all checks passed", "all tests passed", "looks good", "everything is correct", "no issues", "as expected",
             "通过", "完成", "正确", "已完成", "已通过", "已验证", "满足", "符合", "全部通过", "全部符合要求", "符合要求", "一切正常", "没有问题"}
    seen = set()
    form = "Write it as `- [x] {0}: <what you did> => <what you observed>`."
    for rid, (ok, proof) in rows.items():
        key = " ".join(proof.casefold().split())
        action, arrow, result = key.partition("=>")
        if not ok:
            return f"{rid} is unchecked `[ ]` while the verdict says MET. Prove it and mark it [x], or end with VERDICT: NOT MET."
        if not arrow:
            return f"{rid} lacks the literal ` => ` separator between action and observation. " + form.format(rid)
        if key in seen:
            return f"{rid} repeats another row word for word; give {rid} its own action and observation. " + form.format(rid)
        if any(not any(c.isalnum() for c in s) or s.strip(" .…-*`。!！✓✔") in empty for s in (action, result)):
            return f"{rid} gives an assurance instead of a concrete action and observation. " + form.format(rid)
        seen.add(key)
    return ""


def verdict_met(text, requirements=()):
    return not verdict_issue(text, requirements)


def unmet_rows(text, requirements):
    """A negative verdict can request work only for real, unambiguous obligations."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    rows = evidence_of(text)
    if (len(lines) != len(requirements) + 1 or lines[-1].strip(" *`#").upper() != "VERDICT: NOT MET"
            or rows.keys() != {f"R{i+1}" for i in range(len(requirements))}):
        return {}
    return {rid: detail for rid, (ok, detail) in rows.items() if not ok}


def solo(goal):
    """Only an explicit user restriction, never a reviewer note, can opt out of delegation."""
    return bool(re.search(r"\b(?:no|without|do not|don't|never)\s+(?:(?:use|using|spawn|spawning|any|parallel)\s+)*(?:sub[- ]?agents?|delegation|delegate|agents?)\b"
                          r"|(?:禁止|不要|不得|不允许|不使用|禁用)\s*(?:使用|调用|启用|启动|创建|并行|委派)*\s*(?:子代理|子智能体|sub[- ]?agents?)", goal, re.I))


def read_content(value):
    """An agent can return a string or a list of content blocks. An empty wrapper is not an observation."""
    if isinstance(value, list):
        return any(isinstance(b, dict) and (b.get("type") == "text" and isinstance(b.get("text"), str) and b["text"].strip()
                                            or b.get("type") == "image" and isinstance(b.get("source"), dict) and b["source"].get("data"))
                   for b in value)
    return isinstance(value, str) and bool(value.strip())


def read_receipt(event, root, target, opened):
    """Pair an actual assistant Read with its successful tool result. Never retain the file body or private reasoning."""
    content = event["message"].get("content")
    for item in content if isinstance(content, list) else []:
        if not isinstance(item, dict):
            continue
        key = item.get("id" if event["type"] == "assistant" else "tool_use_id")
        if not isinstance(key, str) or not key:
            continue
        if event["type"] == "assistant" and item.get("type") == "tool_use" and item.get("name") == "Read":
            args = item.get("input")
            path = args.get("file_path") if isinstance(args, dict) else None
            if isinstance(path, str) and os.path.normcase(os.path.abspath(root / path)) == os.path.normcase(str(root / target)):
                opened.add(key)
        if event["type"] != "user" or item.get("type") != "tool_result" or key not in opened:
            continue
        opened.remove(key)
        if not item.get("is_error") and read_content(item.get("content")):
            return True
    return False


def excerpt_in(text, quote, start=0, more=False):
    """A literal substring must not turn 123 of 1000 into 23 of 100. Do not require spaces around CJK text."""
    if quote not in text:
        return False
    left = r"(?<![\d+−-])(?<!\d[.,eE])" if quote[:1].isdecimal() else ""
    right = r"(?![\d%％‰]|[.,]\d|[eE][+−-]?\d)" if quote[-1:].isdecimal() else ""
    hit = re.compile(left + re.escape(quote) + right).search(text, start)
    return bool(hit and (not more or hit.end() <= len(text) - 3))


def contains_excerpt(path, quotes):
    """Read may also return line numbers, tool notices or a file name. Require actual text in the file."""
    try:
        with path.open(encoding="utf-8-sig", errors="replace") as f:
            carry, start = "", 0
            for chunk in iter(lambda: f.read(65536), ""):
                body = re.sub(r"\s+", " ", carry + chunk)
                if any(excerpt_in(body, q, start, more=True) for q in quotes):
                    return True
                # Longest quote plus two characters of lookbehind and three of lookahead.
                if len(body) > 205:
                    start = 2
                carry = body[-205:]
            return any(excerpt_in(carry, q, start) for q in quotes)
    except OSError:
        return False


def citations(line, files, urls):
    """Associate each quoted passage with the preceding locator, not any path anywhere on the row."""
    def locator(span):
        refs = [(m.start(), m[0] if m[0] in urls else m[0].rstrip(".,;:)]")) for m in re.finditer(r'https?://[^\s"`<>“”「」；，。]+', span)]
        for name in files:
            if name in span:
                refs.extend((m.start(), name) for m in re.finditer(r"(?<![a-zA-Z0-9_./-])" + re.escape(name) + r"(?![a-zA-Z0-9_./?&=%#-])", span))
        return max(refs, default=(-1, ""))[1]

    for pattern in (r'[“「"]([^“”「」"]+)[”」"]', r'`([^`]+)`'):
        marks = [m for m in re.finditer(pattern, line) if m[1] not in files and not re.fullmatch(r"https?://\S+", m[1])]
        if marks:
            break
    pos, name = 0, ""
    for m in marks:
        span = line[pos:m.start()]
        name = locator(span) or ("" if re.search("[;；]", span) else name)
        if not name and len(marks) == 1:  # older verdicts sometimes put a single source last
            name = locator(line[m.end():])
        yield name, " ".join(m[1].split())
        pos = m.end()


def fetched_text(event, url, body):
    """Newer clients expose HTTP metadata separately. Never quote a wrapper, error or different page."""
    failure = r"(?i)^\s*(?:error\b|failed to fetch|redirect(?:ed)? (?:to|detected)|access denied|HTTP\S* [345]\d\d)"
    if re.match(failure, body):
        return ""
    if "tool_use_result" not in event:
        return body  # legacy stream with only a successful tool_result
    info = event["tool_use_result"]
    if (not isinstance(info, dict) or info.get("error") or info.get("is_error") or info.get("isError") or info.get("url") != url
            or not isinstance(info.get("code"), int) or not 200 <= info["code"] < 300):
        return ""
    text = info.get("result")
    if not isinstance(text, str) or not text.strip() or text.strip() not in body or re.match(failure, text):
        return ""
    return text


def _merge_result(prev: dict, event: dict, joined_text: str) -> dict:
    """Merge multi-step non-error result events (e.g. Codex turn.completed / OpenCode step_finish)."""
    if event.get("is_error") or not prev or prev.get("is_error"):
        if not event.get("is_error") and not str(event.get("result") or "").strip() and joined_text:
            return {**event, "result": joined_text}
        return event
    usage = {m: dict(v) for m, v in (prev.get("modelUsage") or {}).items() if isinstance(v, dict)}
    for m, vals in (event.get("modelUsage") or {}).items():
        if not isinstance(vals, dict):
            continue
        bucket = usage.setdefault(m, {})
        for k, n in vals.items():
            if isinstance(n, int):
                bucket[k] = bucket.get(k, 0) + n
    text = str(event.get("result") or "").strip() or joined_text or str(prev.get("result") or "").strip()
    turns = int(prev.get("num_turns") or 0) + int(event.get("num_turns") or 1)
    return {**prev, **event, "result": text, "num_turns": turns, "modelUsage": usage}


def _append_text(buf: list[tuple[str, bool]], text: str, delta: bool) -> None:
    if not text or (not delta and not text.strip()):
        return
    buf.append((text, delta))
    del buf[:-256]


def _join_text(buf: list[tuple[str, bool]]) -> str:
    out: list[str] = []
    for text, delta in buf:
        if out and not delta:
            out.append("\n")
        out.append(text)
    return "".join(out).strip()


class Observations:
    """One acceptance session ID. Keep a bounded window for literal matching, persist only receipts."""

    def __init__(self, root, doc):
        self.root, self.doc = root, doc
        self.pending, self.samples, self.result = {}, deque(), {}
        self.sheets, self.opened = set(video_sheets(doc).values()), {}
        self.size = 0
        self.text: list[tuple[str, bool]] = []
        self.raw: list[str] = []
        self.raw_size = 0
        self.unmatched = {}  # verify ID -> the first quoted passage no tool result supports (None: nothing quoted)

    def consume(self, line):
        events = harness.current().normalize_events(line)
        if not events and line.strip() and self.raw_size < 65_536:
            self.raw.append(line)
            self.raw_size += len(line)
        for event in events:
            self._consume_event(event)

    def final_result(self, rc: int | None = 0) -> dict:
        if self.result:
            return self.result
        if rc == 0:
            if joined := _join_text(self.text):
                return {"type": "result", "is_error": False, "result": joined, "num_turns": 1}
            if self.raw:
                return harness.current().parse_result("\n".join(self.raw))
        return {}

    def _consume_event(self, event):
        if not isinstance(event, dict) or event.get("parent_tool_use_id"):
            return
        if event.get("type") == "result":
            self.result = _merge_result(self.result, event, _join_text(self.text))
            return
        message = event.get("message")
        parts = message.get("content") if isinstance(message, dict) else None
        for part in parts if isinstance(parts, list) else []:
            if not isinstance(part, dict):
                continue
            if event.get("type") == "assistant" and part.get("type") == "text" and isinstance(part.get("text"), str):
                _append_text(self.text, part["text"], bool(part.get("delta")))
            elif event.get("type") == "assistant" and part.get("type") == "tool_use":
                self.open(part)
            elif event.get("type") == "user" and part.get("type") == "tool_result":
                key, body = part.get("tool_use_id"), part.get("content")
                call = self.pending.pop(key, None) if isinstance(key, str) else None
                if not call or part.get("is_error"):
                    continue
                if call[0] == "Read" and call[1] in self.sheets:
                    # Compare the returned pixels' file bytes to the runner's NEXT independent decode.
                    for block in body if isinstance(body, list) else []:
                        src = block.get("source") if isinstance(block, dict) and block.get("type") == "image" else None
                        if isinstance(src, dict) and src.get("type") == "base64" and isinstance(src.get("data"), str):
                            try:
                                data = base64.b64decode(src["data"], validate=True)
                            except ValueError:
                                continue
                            if data.startswith(b"\x89PNG\r\n\x1a\n"):
                                self.opened[call[1]] = hashlib.sha256(data).hexdigest()
                    continue
                if not read_content(body):
                    continue
                if isinstance(body, list):
                    body = "\n".join(b["text"] for b in body if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
                if call[0] == "WebFetch":
                    body = fetched_text(event, call[1], body)
                    if not body:
                        continue
                sample = " ".join(body[:100_000].split())
                self.samples.append((*call, sample, len(body) > 100_000))
                self.size += len(sample)
                while self.size > 1_000_000 or len(self.samples) > 512:
                    self.size -= len(self.samples.popleft()[2])

    def open(self, part):
        key, tool, args = part.get("id"), part.get("name"), part.get("input")
        if not isinstance(key, str) or not key or not isinstance(args, dict):
            return
        if tool == "Read":
            path = args.get("file_path")
            if not isinstance(path, str):
                return
            target = Path(os.path.abspath(self.root / path))
            if not target.is_relative_to(self.root):
                return
            name = target.relative_to(self.root).as_posix()
            if name not in self.sheets and name not in self.doc.get("source_files", []) and name not in self.doc["deliverables"]:
                return
        elif tool == "WebFetch":
            name = args.get("url")
            if not isinstance(name, str) or not re.fullmatch(r"https?://[^\s/@]+(?:/\S*)?", name) or len(name) > 2048:
                return
        elif tool in ("Bash", "PowerShell"):
            command = args.get("command")
            if not isinstance(command, str) or not command.strip() or re.match(r"(?i)^\s*(?:echo|printf|write-output)\b", command):
                return
            name = witness_id(command)  # bind execution and output without retaining a potentially sensitive command
        else:
            return
        if len(self.pending) >= 512:
            self.pending.pop(next(iter(self.pending)))
        self.pending[key] = (tool, name)

    def match(self, verdict):
        rows, found = evidence_of(verdict), {}
        self.unmatched = {}
        if self.sheets and self.opened.keys() == self.sheets:
            found["_frames"] = {"tool": "Read", "digest": witness_id(self.opened)}
        originals = original_files(self.root, (runtime.STATE.get("checkpoint") or {}).get("course", {})) or {}
        sources = set(self.doc.get("source_files", []))
        files = sources.union(self.doc["deliverables"])
        urls = {sample[1] for sample in self.samples if sample[0] == "WebFetch"}
        intact = {}

        def receipt(method, locator, passage):
            if not 4 <= len(passage) <= 200 or not any(c.isalnum() for c in passage):
                return None
            # A sheet shows no sound or timing: for a movie, a measurement of the delivery is as direct as a Read.
            accepted = {method, "run"} if method == "read" and self.sheets else {method}
            for tool, name, sample, clipped in reversed(self.samples):
                if tool in ("Read", "WebFetch") and locator != name:
                    continue
                kind = "source" if tool == "WebFetch" else "run"
                if tool == "Read":
                    kind = "source" if name in sources else "read"
                if kind not in accepted or not excerpt_in(sample, passage, more=clipped):
                    continue
                if tool == "Read":
                    if name not in intact:
                        intact[name] = matches_original(self.root, name, originals.get(name), None) if name in sources else delivered(self.root, name)
                    if not intact[name] or not contains_excerpt(self.root / name, [passage]):
                        return None  # another Read of this file cannot make a wrapper part of the file
                return tool, witness_id([name, sample, passage])
            return None

        for rid, method in verification(self.doc).items():
            line = rows.get(rid, (False, ""))[1]
            # A movie has no text to quote: its decoded sheet, actually opened this session and cited here, is the observation.
            seen = {s: self.opened[s] for s in self.sheets if s in line and s in self.opened}
            if method == "read" and seen:
                found[rid] = {"tool": "Read", "digest": witness_id([rid, seen])}
                continue
            matched = []
            for locator, passage in citations(line, files, urls):
                proof = receipt(method, locator, passage)
                if not proof:
                    self.unmatched[rid] = passage
                    break
                matched.append(proof)
            else:
                if matched:
                    found[rid] = {"tool": matched[0][0], "digest": witness_id(matched)}
                else:
                    self.unmatched[rid] = None
        return found


def inspection_text(root, target, text):
    """A successful Read already establishes the action. Without a delimiter require a checkable observation from that file."""
    line = " ".join(text.split())[:900]
    if "=>" in line:
        return line
    # Some clients localize or omit the separator, even on a correct two-line answer. Never synthesize the observation.
    if len(line) < 12:
        return ""
    with (root / target).open(encoding="utf-8-sig", errors="replace") as f:
        sample = f.read(65_536)
    quotes = re.findall(r'[“「"`]([^”」"`]{3,120})[”」"`]', line)
    numbers = r"(?<![\d.])-?\d{2,}(?:\.\d+)?(?!\d)"
    if any(q.strip() and q in sample for q in quotes) or set(re.findall(numbers, line)).intersection(re.findall(numbers, sample)):
        return f"Read {target} => {line}"
    return ""


def required_reads(root, phase, name, *additional):
    files = []
    if phase == "plan":
        files.append(".jig/notes.md")
        if name == "coverage":
            checks = [f.relative_to(root).as_posix() for f in check_files(root).values() if f.stat().st_size]
            files.extend(checks[:1])
    if phase == "accept" and name == "evidence":
        files.append(".jig/verdict.md")
    return list(dict.fromkeys([*files, *additional]))


def inspection_receipt(root, target, required, answer):
    if not all(delivered(root, p) for p in (target, *required)):
        return None
    text, _, status = str(answer or "").strip().rpartition("\n")
    status = status.strip(" *`.!。！").upper()
    finding = inspection_text(root, target, text)
    if status in ("CLEAR", "GAP", "REVIEW") and verdict_met(f"- [x] R1: {finding}\nVERDICT: MET", [target]):
        return {"file": target, "also": list(required), "status": status, "finding": finding}
    return None


class Inspection:
    """One process only. Retain unmatched Read IDs and the decision, never the tool bodies."""

    def __init__(self, root, target, required):
        self.root, self.ids, self.result = root, Usage(), {}
        self.pending = {name: set() for name in (target, *required)}
        self.text: list[tuple[str, bool]] = []
        self.raw: list[str] = []
        self.raw_size = 0

    def consume(self, line):
        events = harness.current().normalize_events(line)
        if not events and line.strip() and self.raw_size < 65_536:
            self.raw.append(line)
            self.raw_size += len(line)
        for event in events:
            if not isinstance(event, dict) or event.get("parent_tool_use_id"):
                continue
            if event.get("type") == "result":
                self.result = _merge_result(self.result, event, _join_text(self.text))
            elif event.get("type") in ("assistant", "user") and isinstance(event.get("message"), dict):
                if event["type"] == "assistant":
                    self.ids.add(event["message"].get("id"))
                    parts = event["message"].get("content")
                    for part in parts if isinstance(parts, list) else []:
                        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                            _append_text(self.text, part["text"], bool(part.get("delta")))
                for p, opened in list(self.pending.items()):
                    if read_receipt(event, self.root, p, opened):
                        del self.pending[p]

    def final_result(self, rc: int | None = 0) -> dict:
        if self.result:
            return self.result
        if rc == 0:
            if joined := _join_text(self.text):
                return {"type": "result", "is_error": False, "result": joined, "num_turns": 1}
            if self.raw:
                return harness.current().parse_result("\n".join(self.raw))
        return {}


def plan_complete(root):
    items = plan_of(read(root / ".jig" / "notes.md"))
    return bool(items) and all(done for done, _ in items)


def plan_gap(root, doc):
    """Many requirements can share a check or a direct inspection, but none may disappear from the plan."""
    items = plan_of(read(root / ".jig" / "notes.md"))
    if not items:
        return "Write a ## Plan in .jig/notes.md with named - [ ] or - [x] items covering every requirement ID."
    missing = set(range(1, len(doc["requirements"]) + 1))
    for _, item in items:
        for a, b in re.findall(r"(?<![a-z0-9])R([1-9]\d{0,7})(?:\s*[-–—~至]\s*R?([1-9]\d{0,7}))?(?!\d)", item, re.I):
            missing.difference_update(range(int(a), min(int(b or a), len(doc["requirements"])) + 1))
    return "Map these requirements to Plan items and checks or inspections: " + ", ".join(f"R{i}" for i in sorted(missing)) if missing else ""


def counted_verdict(doc, checkpoint, text):
    return bool(doc and checkpoint.get("verdict") == hashlib.sha256(text.encode()).hexdigest()
                and verdict_met(text, doc["requirements"]))


def witness_id(panels):
    """Bind prior verdict hashes and their receipts to the streak, not just its last verdict."""
    return hashlib.sha256(json.dumps(panels, sort_keys=True).encode()).hexdigest()


def movie_observations(doc, res, outputs, receipts):
    """Only credit pictures from these actual handoff bytes, not a stale or maker-supplied preview."""
    movies = video_sheets(doc)
    if not movies:
        return
    ok, raw = res.get("_video", (False, ""))
    measured = parse(raw) if ok is True else None
    if not isinstance(measured, dict) or measured.keys() != movies.keys():
        return
    if any(measured[n].get("sha256") != outputs.get(n) for n in movies):
        return
    expected = witness_id({sheet: measured[n]["sheet"] for n, sheet in movies.items()})
    if receipts.get("_frames", {}).get("digest") != expected:
        receipts.pop("_frames", None)
    receipts["_video"] = {"tool": "ffmpeg", "digest": witness_id(measured)}


def observation_issue(doc, receipts):
    tools = {"read": ("Read",), "source": ("Read", "WebFetch"), "run": ("Bash", "PowerShell"), "views": ("importer",), "decode": ("ffmpeg",)}
    required = dict(verification(doc))
    measured = {rid for rid, method in required.items() if method == "read"} if videos(doc) else set()  # as Observations.match accepts
    if scenes(doc):
        required["_views"] = "views"
    if videos(doc):
        required.update(_video="decode", _frames="read")
    for name, method in required.items():
        item = receipts.get(name) if isinstance(receipts, dict) else None
        allowed = tools[method] + (tools["run"] if name in measured else ())
        if (not isinstance(item, dict) or item.get("tool") not in allowed
                or not isinstance(item.get("digest"), str) or not re.fullmatch("[0-9a-f]{64}", item["digest"])):
            return f"Missing matched {method} evidence for {name}. Re-open the actual input or result this round; a description is not proof."
    return ""


def corroborated(root, reports, jobs):
    if not isinstance(reports, dict) or jobs.keys() - reports.keys() or not all(isinstance(r, dict) for r in reports.values()):
        return False
    for name, report in reports.items():
        if name in jobs and (report.get("file") != jobs[name][0] or report.get("also") != required_reads(root, "accept", name, *jobs[name][2:])):
            return False
        if not report.get("file") or not verdict_met(f"- [x] R1: {report.get('finding', '')}\nVERDICT: MET", [name]):
            return False
        if report.get("status") == "CLEAR":
            continue
        ref = reports.get("referee-" + name, {})
        if (report.get("status") not in ("GAP", "REVIEW") or ref.get("status") != "CLEAR" or ref.get("file") != report["file"]
                or ref.get("also") != report.get("also") or ref.get("finding") == report.get("finding")):
            return False
    return True


def witnessed(root, checkpoint):
    """Every counted acceptance of a new mission needs its own corroboration on that same delivery."""
    if "course" not in checkpoint:  # already accepted by an earlier jig
        return "witnesses" not in checkpoint and not videos(delivery_brief(root)[0])
    course = checkpoint["course"]
    if (not isinstance(course, dict) or course.get("open") or course.get("lost") or course.get("render") or course.get("render_error")
            or course.get("aligned") != checkpoint["scope"]):
        return False
    alone = solo(read(root / ".jig" / "goal.md"))
    panels = checkpoint.get("witnesses", [])
    finals = required_reviews(root)
    if not isinstance(panels, list) or not panels or len(panels) != checkpoint.get("accepted") or len(panels) > finals:
        return False
    doc, error = delivery_brief(root)
    if error or checkpoint.get("witness_id") != witness_id(panels):
        return False
    files = readable_outputs(root, doc)
    for index, panel in enumerate(panels):
        if not isinstance(panel, dict) or panel.get("stamp") != checkpoint["stamp"] or panel.get("lens") != index or not panel.get("verdict"):
            return False
        if observation_issue(doc, panel.get("observations")):
            return False
        if videos(doc) and any(panel["observations"][key] != panels[0]["observations"][key] for key in ("_video", "_frames")):
            return False
        if alone:
            continue  # no additional critics, but still require first-hand observations from every reviewer
        jobs = inspection_jobs(root, "accept", doc, index, files)
        if not corroborated(root, panel.get("reports"), jobs):
            return False
    return panels[-1]["verdict"] == checkpoint.get("verdict")


def current_result(root, state, cache=None, *, final=True):
    """A completion in the log describes a particular delivery, not every future state of the folder."""
    checkpoint = state.get("checkpoint")
    if checkpoint is None:  # pre-brief missions have no fingerprint; preserve their historical result
        return final and not (root / ".jig" / "brief.json").exists()
    if not isinstance(checkpoint, dict) or not checkpoint.get("stamp") or checkpoint.get("integrity"):
        return False
    finals = required_reviews(root)
    if final and (checkpoint.get("accepted") != finals or state.get("accepted") != finals):
        return False
    try:
        doc, _ = delivery_brief(root)
        originals = dict.fromkeys(doc.get("preserve_files", []))
        return (bool(doc) and checkpoint.get("scope") == scope_id(root, doc) and plan_complete(root)
                and ("course" not in checkpoint or not plan_gap(root, doc)) and witnessed(root, checkpoint)
                and counted_verdict(doc, checkpoint, read(root / ".jig" / "verdict.md"))
                and all(delivered(root, name) for name in doc["deliverables"])
                and checkpoint["stamp"] == proof_stamp(root, cache, observed=originals)
                and not preservation_issue(root, doc, checkpoint.get("course", {}), observed=originals))
    except OSError:  # an unreadable handoff cannot be certified
        return False


def inspection_jobs(root, phase, doc, lens, files=None):
    kind = KINDS[doc["kind"]]
    if files is None:
        files = readable_outputs(root, doc)
    # The Read tool cannot open every binary format. Inspect the test of that medium, never claim it was rendered.
    targets = files or [f.relative_to(root).as_posix() for f in check_files(root).values() if f.stat().st_size] or [".jig/brief.json"]
    roles = {"domain": f"Independently check the {kind['work']} against raw inputs. Domain test: {kind['inspect']}.",
             "counterexample": "Look for a specific case the checks miss, a regression, or a contradiction between files.",
             "handoff": "Follow the user's workflow. Look for a promised outcome, format, exclusion or dependency the user would find broken."}
    if phase == "accept":
        roles["evidence"] = ("Challenge the specific claims in .jig/verdict.md. Compare the quoted passage in context with the actual conclusion, "
                             "including dates, units, qualifications and counterevidence. A matched quote, command or render does NOT prove the claim. "
                             "Flag invented, contradicted or unsupported conclusions.")
    count = len(doc["requirements"])
    # Bound overlapping perspectives, not coverage: even the last of many principal files gets a Read.
    extra = max(min(6, (count - 1) // 5), len(files) - len(roles))
    groups = min(extra, count)
    for i in range(extra):
        focus = f"R{1 + i * count // groups} through R{(i+1) * count // groups}" if i < groups else "this file, its sources and related requirements"
        roles[f"specialist-{i+1}"] = f"Inspect {focus} as a subject expert. Find the highest-impact gap."
    scope = "" if phase == "audit" else "Inspect the complete delivery, including files beyond your assigned sample. "
    if phase == "accept":
        scope += "Perspective: " + kind["lenses"][lens] + " "
    jobs = {name: (targets[(i + lens) % len(targets)], scope + task + " Use only read-only evidence; leave execution and rendering to the main reviewer.")
            for i, (name, task) in enumerate(roles.items())}
    sources = doc.get("source_files", [])
    jobs["domain"] += tuple(sources)
    if phase != "audit" and doc.get("first_slice"):
        later = [f"R{i+1}" for i in range(count) if f"R{i+1}" not in doc["first_slice"]]
        if later:
            jobs["completion"] = (".jig/brief.json", "Verify every obligation beyond the first slice is delivered, not deferred, simulated or merely planned: "
                                  + ", ".join(later) + ". Check the actual handoffs between slices.", ".jig/notes.md")
    if phase != "audit" and scenes(doc):
        probes = []
        for f in check_files(root).values():
            if f.suffix == ".py":
                with f.open("rb") as src:
                    if b"JIG_VIEWS" in src.read(65536):
                        probes.append(f.relative_to(root).as_posix())
        jobs["geometry"] = (".jig/brief.json", "Trace the actual importer and rendering checks. Challenge proxy meshes, hard-coded measurements, "
                            "wrong units, missing dependencies, clipping, textures or motion. Do not claim to have seen pixels from their hashes.", *probes)
    if phase != "audit" and videos(doc):
        jobs["continuity"] = (".jig/brief.json", "Cross-check the number of finished episodes, duration, soundtrack, rights, visual and story "
                              "continuity against the wish and specific first-hand evidence. Do not infer picture or sound quality from metadata.",
                              ".jig/notes.md", *([".jig/verdict.md"] if phase == "accept" else []))
        sheets = list(video_sheets(doc).values())
        start = lens % len(sheets)
        sample = (sheets[start:] + sheets[:start])[:4]  # each acceptance round looks at different episodes first
        jobs["picture"] = (sample[0], "Look at the actual decoded frames (12 samples per movie, row-major, 4 per row, evenly spaced in time: "
                           "tile k shows about k/12 of the duration, see tile_seconds in the scope; two neighbouring tiles can show the same "
                           "moment of a slow change, which is not a defect) and the shot sheets listed in "
                           ".jig/shots/index.json if present. Find defects a viewer would notice: a character's face, costume or voice cue "
                           "changing between shots, distorted bodies or hands, garbled or misspelled on-screen text, blank or broken frames, "
                           "wrong setting, style or aspect for the brief. Name the movie, sample or shot and what you see. If you cannot see "
                           "the image content, say so and answer REVIEW; never guess.", *sample[1:])
    if phase == "accept":
        if "source" in verification(doc).values():
            jobs["evidence"] += tuple(sources)
        for i, source in enumerate(sources):
            jobs[f"source-{i+1}"] = (source, scope + "Start with this source. Derive a specific expected result independently, then compare "
                                    "with the delivery. Quote the decisive data or passage and report expected vs observed. Do not trust the checks' answer.",
                                    targets[(i + lens) % len(targets)])
    return jobs
