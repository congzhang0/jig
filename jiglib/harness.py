"""Pluggable agent harness adapters and event normalization.

A harness adapts a headless CLI agent to jig's verification-gated delivery loop:
- maker sessions (full workspace editing)
- reviewer sessions (file-only planning, or read/run auditing & acceptance)
- read-only independent specialist inspections (verifiable Read receipts)
- text-only judged checks (no tools)
- isolated local trial drafts (single-file edit)

Built-in adapters:
- `auto`     — Auto-detect first available CLI on PATH (`claude` -> `codex` -> `gemini` -> `opencode` -> `command`)
- `claude`   — Claude Code (`claude -p`) [full native capability tier]
- `codex`    — OpenAI Codex CLI (`codex exec --json`)
- `gemini`   — Google Gemini CLI (`gemini -p --output-format stream-json`)
- `opencode` — OpenCode (`opencode run --format json`, provider-agnostic: DeepSeek, OpenRouter, Ollama, etc.)
- `command`  — Generic external command (`JIG_HARNESS_CMD` / `harness_cmd`) for
               GitHub Copilot CLI, DeepSeek CLI, Aider, or custom wrapper scripts.

jig never bundles, patches, or proxies third-party agent binaries or consumer OAuth
credentials; it invokes the user's own officially installed CLI on PATH.
"""

import os
import re
import shlex
import shutil
from pathlib import Path

from . import config
from .runtime import load, parse


def _find_binary(name: str, windows_exts: tuple[str, ...] = (".exe", ".cmd", ".bat")) -> str:
    """Resolve a CLI binary name on PATH, checking npm-style shims on Windows."""
    if os.name != "nt":
        return name
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder:
            continue
        for ext in windows_exts:
            candidate = os.path.join(folder, name + ext)
            if os.path.isfile(candidate):
                return candidate
    return name


class Harness:
    """Contract between jig's verification loop and an underlying CLI agent harness."""

    name: str = ""
    display_name: str = ""
    description: str = ""
    capabilities: dict[str, bool] = {
        "per_path_write_acl": False,
        "read_only_tools": False,
        "session_resume": False,
        "subagents": False,
        "stream_events": False,
        "transcripts": False,
    }

    def binary(self) -> str:
        raise NotImplementedError

    def resolved_binary(self) -> str | None:
        exe = self.binary()
        if not exe:
            return None
        if os.path.isabs(exe) and os.path.isfile(exe):
            return exe
        return shutil.which(exe)

    def detect(self) -> dict:
        path = self.resolved_binary()
        return {
            "name": self.name,
            "display_name": self.display_name,
            "description": self.description,
            "available": bool(path),
            "path": path,
            "capabilities": dict(self.capabilities),
        }

    def maker_cmd(self, settings: Path, *, sid: str, resume: bool, alone: bool,
                  agents_json: str, strict_mcp: bool) -> list[str]:
        raise NotImplementedError

    def reviewer_cmd(self, settings: Path, *, why: str, planning: bool, sid: str, resume: bool,
                     alone: bool, strict_mcp: bool, observe: bool) -> list[str]:
        raise NotImplementedError

    def specialist_cmd(self, settings: Path, env: dict, *, system_prompt: str) -> list[str]:
        raise NotImplementedError

    def judge_cmd(self, settings: Path, *, system_prompt: str) -> list[str]:
        raise NotImplementedError

    def trial_cmd(self, settings: Path, env: dict, *, target: str) -> list[str]:
        raise NotImplementedError

    def session_env(self, base_env: dict, *, role: str = "", sid: str = "",
                    system_prompt: str = "", target: str = "") -> dict:
        """Return session environment variables adapted for this harness."""
        return dict(base_env)

    def format_prompt(self, prompt: str, *, system_prompt: str = "") -> str:
        """Prepend system instructions for CLIs that lack a dedicated --system-prompt flag."""
        return f"{system_prompt.strip()}\n\n{prompt}" if system_prompt.strip() else prompt

    def _selected_model(self, settings: Path | None = None, base_env: dict | None = None) -> str:
        """Resolve per-wish model override from settings/env before falling back to preferred_model."""
        if isinstance(settings, Path):
            saved = load(settings, {})
            if isinstance(saved.get("model"), str) and saved["model"].strip():
                return saved["model"].strip()
        if isinstance(base_env, dict):
            chosen = base_env.get("ANTHROPIC_MODEL")
            if isinstance(chosen, str) and chosen.strip():
                return chosen.strip()
        return config.current()["preferred_model"]

    def normalize_events(self, raw_line: str) -> list[dict]:
        """Translate one stdout line into zero or more jig canonical stream events."""
        from .gateway import model_event
        event = model_event(raw_line)
        # Claude Code prints one array of events for `--output-format json` when the user's settings enable verbose.
        return [e for e in (event if isinstance(event, list) else [event]) if isinstance(e, dict)]

    def parse_result(self, output: str) -> dict:
        """Extract the final canonical result object from buffered stdout."""
        for line in reversed(output.split("\n")):
            for event in reversed(self.normalize_events(line)):
                if event.get("type") == "result":
                    return event
        return {}

    def resume_hint(self, sid: str) -> str:
        return f"{self.name} --resume {sid}"

    def transcripts(self, sid: str) -> list[Path]:
        return []


class ClaudeHarness(Harness):
    """Built-in harness for Claude Code (`claude -p`)."""

    name = "claude"
    display_name = "Claude Code"
    description = "Full native tier: per-path write ACLs, read-only specialists, session resume, subagents and live transcripts."
    capabilities = {
        "per_path_write_acl": True,
        "read_only_tools": True,
        "session_resume": True,
        "subagents": True,
        "stream_events": True,
        "transcripts": True,
    }

    # One event per line whatever the user's own verbose setting, so the final result survives a bounded buffer.
    _STREAM = ("--output-format", "stream-json", "--verbose")

    def binary(self) -> str:
        return _find_binary("claude", (".exe", ".cmd"))

    def format_prompt(self, prompt: str, *, system_prompt: str = "") -> str:
        return prompt

    def _review_tools(self, why: str, planning: bool) -> list[str]:
        records = ["brief.json", "notes.md", "checks/**"]
        if why == "accept":
            records.append("verdict.md")
        allowed = ["Read", "Glob", "Grep", *(f"{tool}(/.jig/{path})" for path in records for tool in ("Edit", "Write"))]
        flags = ["--permission-mode", "dontAsk"]
        if planning:
            flags += ["--tools", "Read,Glob,Grep,Edit,Write", "--strict-mcp-config", "--disable-slash-commands", "--setting-sources", "user"]
        else:
            allowed += ["Bash", "PowerShell", "WebFetch", "WebSearch", "Agent", "Task", "Workflow"]
        return flags + ["--allowedTools", ",".join(allowed)]

    def maker_cmd(self, settings: Path, *, sid: str, resume: bool, alone: bool,
                  agents_json: str, strict_mcp: bool) -> list[str]:
        cmd = [self.binary(), "-p", *self._STREAM,
               "--permission-mode", "bypassPermissions", "--dangerously-skip-permissions"]
        if strict_mcp:
            cmd.append("--strict-mcp-config")
        if not alone:
            cmd += ["--agents", agents_json]
        cmd += ["--effort", "max", "--resume" if resume else "--session-id", sid]
        if alone:
            cmd += ["--disallowedTools", "Agent,Task,Workflow"]
        cmd += ["--settings", str(settings)]
        return cmd

    def reviewer_cmd(self, settings: Path, *, why: str, planning: bool, sid: str, resume: bool,
                     alone: bool, strict_mcp: bool, observe: bool) -> list[str]:
        tools = self._review_tools(why, planning)
        if strict_mcp and "--strict-mcp-config" not in tools:
            tools.append("--strict-mcp-config")
        cmd = [self.binary(), "-p", *self._STREAM, *tools,
               "--effort", "max", "--resume" if resume else "--session-id", sid]
        if alone:
            cmd += ["--disallowedTools", "Agent,Task,Workflow"]
        cmd += ["--settings", str(settings)]
        return cmd

    def specialist_cmd(self, settings: Path, env: dict, *, system_prompt: str) -> list[str]:
        sources = "" if env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY") else "user"
        return [self.binary(), "-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
                "--strict-mcp-config", "--disable-slash-commands", "--setting-sources", sources,
                "--permission-mode", "dontAsk", "--tools", "Read,Glob,Grep",
                "--effort", "max", "--settings", str(settings), "--system-prompt", system_prompt]

    def judge_cmd(self, settings: Path, *, system_prompt: str) -> list[str]:
        return [self.binary(), "-p", *self._STREAM, "--tools", "", "--no-session-persistence",
                "--effort", "max", "--system-prompt", system_prompt, "--settings", str(settings)]

    def trial_cmd(self, settings: Path, env: dict, *, target: str) -> list[str]:
        sources = "" if env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY") else "user"
        return [self.binary(), "-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
                "--strict-mcp-config", "--disable-slash-commands", "--setting-sources", sources,
                "--permission-mode", "dontAsk", "--max-turns", "12", "--tools", "Read,Glob,Grep,Edit,Write",
                "--allowedTools", f"Read,Glob,Grep,Edit(/{target}),Write(/{target})",
                "--settings", str(settings), "--effort", "max"]

    def transcripts(self, sid: str) -> list[Path]:
        base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
        return [*base.glob(f"*/{sid}.jsonl"), *base.glob(f"*/{sid}/subagents/*.jsonl")]


_SHELL_META = re.compile(r"[;&|><`\r\n]|\$\(")
# Viewers whose output is the file itself, each with the flags that take a separate value.
_READ_CMDS = {
    "cat": set(), "nl": {"-b", "-d", "-f", "-h", "-i", "-l", "-n", "-s", "-v", "-w"},
    "head": {"-n", "-c", "--lines", "--bytes"}, "tail": {"-n", "-c", "--lines", "--bytes"},
    "less": set(), "more": {"-n"}, "bat": {"-r", "--line-range", "-l", "--language", "--style", "--color", "--paging"},
    "type": set(), "get-content": {"-totalcount", "-head", "-tail", "-first", "-last", "-encoding"},
}
_READ_CMDS["gc"] = _READ_CMDS["get-content"]
_SED_PRINT = re.compile(r"(?:\d+|\$)(?:,(?:\d+|\$))?p")  # sed can also rewrite its output or write files


def _error_text(value, fallback: str) -> str:
    """The readable message of a CLI error, which may be text or a (nested) object."""
    if isinstance(value, dict):
        nested = value.get("data")
        return str(value.get("message") or (nested.get("message") if isinstance(nested, dict) else "") or value.get("name") or fallback)
    return str(value or fallback)


def _codex_read_path(command: str) -> str | None:
    """Return the single target file if `command` is an unambiguous read-only file viewer call."""
    raw = command.strip()
    if not raw:
        return None
    posix_shell = bool(re.match(r"^(?:/\S*/)?(?:bash|sh|zsh|dash)\s+-(?:c|lc|cl)\s+", raw))
    try:
        tokens = shlex.split(raw, posix=True if posix_shell else os.name != "nt")
    except ValueError:
        return None
    if not posix_shell and os.name == "nt":
        tokens = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ('"', "'") else t for t in tokens]
    # Codex CLI routinely wraps shell calls in `bash -lc "<cmd>"` or `sh -c "<cmd>"`.
    if posix_shell and len(tokens) >= 3:
        inner = tokens[2].strip()
        if not inner or _SHELL_META.search(inner):
            return None
        try:
            tokens = shlex.split(inner, posix=True)
        except ValueError:
            return None
    elif _SHELL_META.search(raw):
        return None
    if not tokens:
        return None
    prog = Path(tokens[0]).name.lower()
    args = tokens[1:]
    if prog == "sed":
        # Only `sed -n '<lines>p' <file>` shows the file unchanged.
        if args[:1] == ["-n"]:
            args = args[1:]
            if args[:1] == ["-e"]:
                args = args[1:]
        elif args[:1] == ["-ne"]:
            args = args[1:]
        else:
            return None
        return args[1] if len(args) == 2 and _SED_PRINT.fullmatch(args[0]) and not args[1].startswith("-") else None
    if prog not in _READ_CMDS:
        return None
    files, i = [], 0
    while i < len(args):
        a = args[i]
        if a == "--":
            files.extend(args[i + 1:])
            break
        if (a.lower() if prog in ("get-content", "gc") else a) in _READ_CMDS[prog]:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        files.append(a)
        i += 1
    return files[0] if len(files) == 1 else None


class CodexHarness(Harness):
    """Built-in harness for OpenAI Codex CLI (`codex exec --json`).

    Write isolation relies on Codex's `--sandbox` modes plus jig's own `checks.protect()`
    and `proof_stamp()` integrity guards.
    """

    name = "codex"
    display_name = "OpenAI Codex CLI"
    description = "Headless `codex exec --json` with workspace-write / read-only sandboxes and JSONL event normalization."
    capabilities = {
        "per_path_write_acl": False,
        "read_only_tools": True,
        "session_resume": False,
        "subagents": False,
        "stream_events": True,
        "transcripts": False,
    }

    def binary(self) -> str:
        return _find_binary("codex")

    def _model_flags(self, settings: Path | None = None) -> list[str]:
        model = self._selected_model(settings)
        return ["--model", model] if model else []

    def maker_cmd(self, settings: Path, *, sid: str, resume: bool, alone: bool,
                  agents_json: str, strict_mcp: bool) -> list[str]:
        return [self.binary(), "exec", "--json", "--sandbox", "workspace-write",
                "--skip-git-repo-check", *self._model_flags(settings), "-"]

    def reviewer_cmd(self, settings: Path, *, why: str, planning: bool, sid: str, resume: bool,
                     alone: bool, strict_mcp: bool, observe: bool) -> list[str]:
        # Reviewers write .jig/brief.json, .jig/notes.md, .jig/checks/, and .jig/verdict.md;
        # proof_stamp() rejects any unintended mutation to project deliverables.
        return [self.binary(), "exec", "--json", "--sandbox", "workspace-write",
                "--skip-git-repo-check", *self._model_flags(settings), "-"]

    def specialist_cmd(self, settings: Path, env: dict, *, system_prompt: str) -> list[str]:
        return [self.binary(), "exec", "--json", "--sandbox", "read-only",
                "--skip-git-repo-check", *self._model_flags(settings), "-"]

    def judge_cmd(self, settings: Path, *, system_prompt: str) -> list[str]:
        return [self.binary(), "exec", "--json", "--sandbox", "read-only",
                "--skip-git-repo-check", *self._model_flags(settings), "-"]

    def trial_cmd(self, settings: Path, env: dict, *, target: str) -> list[str]:
        return [self.binary(), "exec", "--json", "--sandbox", "workspace-write",
                "--skip-git-repo-check", *self._model_flags(settings), "-"]

    def session_env(self, base_env: dict, *, role: str = "", sid: str = "",
                    system_prompt: str = "", target: str = "") -> dict:
        cfg = config.current()
        env = {}
        if cfg["gateway_url"] and "OPENAI_BASE_URL" not in os.environ:
            env["OPENAI_BASE_URL"] = cfg["gateway_url"]
        if cfg["api_key"] and "OPENAI_API_KEY" not in os.environ:
            env["OPENAI_API_KEY"] = cfg["api_key"]
        return env

    def normalize_events(self, raw_line: str) -> list[dict]:
        event = parse(raw_line)
        if not isinstance(event, dict):
            return []
        kind = event.get("type")
        if kind == "item.completed" and isinstance(event.get("item"), dict):
            item = event["item"]
            itype = item.get("type")
            iid = str(item.get("id") or "codex-item")
            if itype == "command_execution":
                command = str(item.get("command") or "")
                output = str(item.get("aggregated_output") or "")
                failed = item.get("status") in ("failed", "declined") or (isinstance(item.get("exit_code"), int) and item["exit_code"] != 0)
                out_events = [
                    {"type": "assistant", "message": {"id": iid, "content": [
                        {"type": "tool_use", "id": iid, "name": "Bash", "input": {"command": command}},
                    ]}},
                    {"type": "user", "message": {"content": [
                        {"type": "tool_result", "tool_use_id": iid, "content": output, "is_error": failed},
                    ]}},
                ]
                # Codex CLI reads files through shell commands; surface unambiguous single-file reads
                # as paired Read receipts (evidence.py still verifies excerpts against disk bytes).
                if not failed and output.strip() and (read_path := _codex_read_path(command)):
                    rid = f"{iid}-read"
                    out_events.extend([
                        {"type": "assistant", "message": {"id": rid, "content": [
                            {"type": "tool_use", "id": rid, "name": "Read", "input": {"file_path": read_path}},
                        ]}},
                        {"type": "user", "message": {"content": [
                            {"type": "tool_result", "tool_use_id": rid, "content": output, "is_error": False},
                        ]}},
                    ])
                return out_events
            if itype == "agent_message" and isinstance(item.get("text"), str):
                return [{"type": "assistant", "message": {"id": iid, "content": [
                    {"type": "text", "text": item["text"]},
                ]}}]
        if kind == "turn.completed":
            usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
            model = config.current()["preferred_model"] or "codex"
            return [{"type": "result", "is_error": False, "result": "", "num_turns": 1, "modelUsage": {
                model: {
                    "inputTokens": int(usage.get("input_tokens") or 0),
                    "cacheReadInputTokens": int(usage.get("cached_input_tokens") or 0),
                    "outputTokens": int(usage.get("output_tokens") or 0),
                },
            }}]
        if kind in ("turn.failed", "error"):
            msg = _error_text(event.get("error") or event.get("message"), "codex error")
            return [{"type": "result", "is_error": True, "result": msg, "terminal_reason": "api_error"}]
        return []

    def parse_result(self, output: str) -> dict:
        messages: list[str] = []
        usage: dict[str, dict[str, int]] = {}
        turns = 0
        error_msg = ""
        for line in output.split("\n"):
            event = parse(line)
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "item.completed" and isinstance(event.get("item"), dict):
                item = event["item"]
                if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                    messages.append(item["text"])
            elif kind == "turn.completed":
                error_msg = ""  # an earlier "Reconnecting..." error was only temporary
                turns += 1
                u = event.get("usage") if isinstance(event.get("usage"), dict) else {}
                model = config.current()["preferred_model"] or "codex"
                bucket = usage.setdefault(model, {"inputTokens": 0, "cacheReadInputTokens": 0, "outputTokens": 0})
                bucket["inputTokens"] += int(u.get("input_tokens") or 0)
                bucket["cacheReadInputTokens"] += int(u.get("cached_input_tokens") or 0)
                bucket["outputTokens"] += int(u.get("output_tokens") or 0)
            elif kind in ("turn.failed", "error"):
                error_msg = _error_text(event.get("error") or event.get("message"), "codex error")
        if error_msg:
            return {"type": "result", "is_error": True, "result": error_msg, "num_turns": turns,
                    "modelUsage": usage, "terminal_reason": "api_error"}
        if turns or messages:
            return {"type": "result", "is_error": False, "result": "\n".join(messages).strip(),
                    "num_turns": turns or 1, "modelUsage": usage}
        return {}

    def resume_hint(self, sid: str) -> str:
        return f"codex exec ({sid})"


class GeminiHarness(Harness):
    """Built-in harness for Google Gemini CLI (`gemini -p --output-format stream-json`)."""

    name = "gemini"
    display_name = "Gemini CLI"
    description = "Headless `gemini -p --output-format stream-json` with normalized Read/Bash/WebFetch receipts."
    capabilities = {
        "per_path_write_acl": False,
        "read_only_tools": False,
        "session_resume": False,
        "subagents": False,
        "stream_events": True,
        "transcripts": False,
    }

    _TOOL_MAP = {
        "read_file": "Read",
        "Read": "Read",
        "run_shell_command": "Bash",
        "shell": "Bash",
        "Bash": "Bash",
        "web_fetch": "WebFetch",
        "WebFetch": "WebFetch",
    }

    def binary(self) -> str:
        return _find_binary("gemini")

    def _model_flags(self, settings: Path | None = None) -> list[str]:
        model = self._selected_model(settings)
        return ["--model", model] if model else []

    def maker_cmd(self, settings: Path, *, sid: str, resume: bool, alone: bool,
                  agents_json: str, strict_mcp: bool) -> list[str]:
        return [self.binary(), "-p", "", "--output-format", "stream-json", "--yolo", *self._model_flags(settings)]

    def reviewer_cmd(self, settings: Path, *, why: str, planning: bool, sid: str, resume: bool,
                     alone: bool, strict_mcp: bool, observe: bool) -> list[str]:
        return [self.binary(), "-p", "", "--output-format", "stream-json", "--yolo", *self._model_flags(settings)]

    def specialist_cmd(self, settings: Path, env: dict, *, system_prompt: str) -> list[str]:
        return [self.binary(), "-p", "", "--output-format", "stream-json", "--yolo", *self._model_flags(settings)]

    def judge_cmd(self, settings: Path, *, system_prompt: str) -> list[str]:
        return [self.binary(), "-p", "", "--output-format", "json", *self._model_flags(settings)]

    def trial_cmd(self, settings: Path, env: dict, *, target: str) -> list[str]:
        return [self.binary(), "-p", "", "--output-format", "stream-json", "--yolo", *self._model_flags(settings)]

    def session_env(self, base_env: dict, *, role: str = "", sid: str = "",
                    system_prompt: str = "", target: str = "") -> dict:
        cfg = config.current()
        env = {}
        if cfg["api_key"] and "GEMINI_API_KEY" not in os.environ:
            env["GEMINI_API_KEY"] = cfg["api_key"]
        return env

    def normalize_events(self, raw_line: str) -> list[dict]:
        event = parse(raw_line)
        if not isinstance(event, dict):
            return []
        kind = event.get("type")
        if kind == "tool_use":
            tool = event.get("tool") if isinstance(event.get("tool"), dict) else event
            raw_name = str(tool.get("name") or tool.get("tool_name") or "")
            mapped = self._TOOL_MAP.get(raw_name, raw_name)
            args = tool.get("arguments") or tool.get("parameters") or tool.get("input") or {}
            if not isinstance(args, dict):
                args = {}
            if mapped == "Read" and "file_path" not in args:
                path = args.get("path") or args.get("filePath") or args.get("absolute_path") or args.get("file")
                if isinstance(path, str):
                    args = {**args, "file_path": path}
            elif mapped == "Bash" and "command" not in args:
                cmd = args.get("cmd")
                if isinstance(cmd, str):
                    args = {**args, "command": cmd}
            tid = str(event.get("tool_id") or tool.get("id") or f"gemini-{raw_name}")
            return [{"type": "assistant", "message": {"id": tid, "content": [
                {"type": "tool_use", "id": tid, "name": mapped, "input": args},
            ]}}]
        if kind == "tool_result":
            tool = event.get("tool") if isinstance(event.get("tool"), dict) else event
            raw_name = str(tool.get("name") or tool.get("tool_name") or "")
            tid = str(event.get("tool_id") or tool.get("id") or f"gemini-{raw_name}")
            out = tool.get("output") if "output" in tool else event.get("output", "")
            is_err = bool(event.get("is_error") or event.get("status") == "error")
            return [{"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": tid, "content": str(out), "is_error": is_err},
            ]}}]
        if kind == "result":
            stats = event.get("stats") if isinstance(event.get("stats"), dict) else {}
            mstats = stats.get("model") if isinstance(stats.get("model"), dict) else {}
            in_tok = int(mstats.get("inputTokens") or stats.get("input_tokens") or stats.get("inputTokens") or 0)
            out_tok = int(mstats.get("outputTokens") or stats.get("output_tokens") or stats.get("outputTokens") or 0)
            cache_tok = int(stats.get("cached") or stats.get("cache_read_tokens") or 0)
            model = str(event.get("model") or config.current()["preferred_model"] or "gemini")
            err = event.get("error")
            failed = bool(err) or event.get("status") == "error" or (isinstance(event.get("exit_code"), int) and event["exit_code"] != 0)
            text = _error_text(err, "gemini error") if err else str(event.get("response") or event.get("text") or "")
            return [{"type": "result", "is_error": failed, "result": text,
                     "num_turns": int(mstats.get("turns") or stats.get("turns") or 1),
                     "modelUsage": {model: {"inputTokens": in_tok, "cacheReadInputTokens": cache_tok, "outputTokens": out_tok}}}]
        if kind == "message" and event.get("role") == "assistant" and isinstance(event.get("content"), str):
            block = {"type": "text", "text": event["content"]}
            if event.get("delta"):
                block["delta"] = True
            return [{"type": "assistant", "message": {"id": "gemini-msg", "content": [block]}}]
        if kind == "error":
            if event.get("severity") == "warning":
                return []
            msg = _error_text(event.get("error") or event.get("message"), "gemini error")
            return [{"type": "result", "is_error": True, "result": msg, "terminal_reason": "api_error"}]
        return []

    def parse_result(self, output: str) -> dict:
        chunks: list[str] = []
        final: dict = {}
        for line in output.split("\n"):
            event = parse(line)
            if not isinstance(event, dict):
                continue
            if event.get("type") == "message" and event.get("role") == "assistant" and isinstance(event.get("content"), str):
                chunks.append(event["content"])
            elif "response" in event and "type" not in event:
                # Single JSON object from `--output-format json`.
                stats = event.get("stats") if isinstance(event.get("stats"), dict) else {}
                mstats = stats.get("model") if isinstance(stats.get("model"), dict) else {}
                in_tok = int(mstats.get("inputTokens") or stats.get("input_tokens") or stats.get("inputTokens") or 0)
                out_tok = int(mstats.get("outputTokens") or stats.get("output_tokens") or stats.get("outputTokens") or 0)
                cache_tok = int(stats.get("cached") or stats.get("cache_read_tokens") or 0)
                model = config.current()["preferred_model"] or "gemini"
                err = event.get("error")
                return {"type": "result", "is_error": bool(err), "result": _error_text(err, "gemini error") if err else str(event.get("response") or ""),
                        "num_turns": int(mstats.get("turns") or stats.get("turns") or 1),
                        "modelUsage": {model: {"inputTokens": in_tok, "cacheReadInputTokens": cache_tok, "outputTokens": out_tok}}}
            else:
                for norm in self.normalize_events(line):
                    if norm.get("type") == "result":
                        final = norm
        if final:
            if not final.get("result") and chunks:
                final = {**final, "result": "".join(chunks).strip()}
            return final
        if chunks:
            return {"type": "result", "is_error": False, "result": "".join(chunks).strip(), "num_turns": 1}
        return {}

    def resume_hint(self, sid: str) -> str:
        return f"gemini ({sid})"


class OpenCodeHarness(Harness):
    """Built-in harness for OpenCode (`opencode run --format json`).

    Provider-agnostic open-source CLI supporting DeepSeek, OpenRouter, Ollama,
    Anthropic, OpenAI, and Google endpoints.
    """

    name = "opencode"
    display_name = "OpenCode"
    description = "Open-source provider-agnostic CLI (`opencode run --format json`) for DeepSeek, OpenRouter, Ollama & more."
    capabilities = {
        "per_path_write_acl": False,
        "read_only_tools": False,
        "session_resume": False,
        "subagents": False,
        "stream_events": True,
        "transcripts": False,
    }

    _TOOL_MAP = {
        "read": "Read",
        "read_file": "Read",
        "Read": "Read",
        "bash": "Bash",
        "shell": "Bash",
        "Bash": "Bash",
        "webfetch": "WebFetch",
        "web_fetch": "WebFetch",
        "WebFetch": "WebFetch",
    }

    def binary(self) -> str:
        return _find_binary("opencode")

    def _model_flags(self, settings: Path | None = None) -> list[str]:
        model = self._selected_model(settings)
        return ["--model", model] if model else []

    def maker_cmd(self, settings: Path, *, sid: str, resume: bool, alone: bool,
                  agents_json: str, strict_mcp: bool) -> list[str]:
        return [self.binary(), "run", "--format", "json", *self._model_flags(settings)]

    def reviewer_cmd(self, settings: Path, *, why: str, planning: bool, sid: str, resume: bool,
                     alone: bool, strict_mcp: bool, observe: bool) -> list[str]:
        return [self.binary(), "run", "--format", "json", *self._model_flags(settings)]

    def specialist_cmd(self, settings: Path, env: dict, *, system_prompt: str) -> list[str]:
        return [self.binary(), "run", "--format", "json", *self._model_flags(settings)]

    def judge_cmd(self, settings: Path, *, system_prompt: str) -> list[str]:
        return [self.binary(), "run", "--format", "json", *self._model_flags(settings)]

    def trial_cmd(self, settings: Path, env: dict, *, target: str) -> list[str]:
        return [self.binary(), "run", "--format", "json", *self._model_flags(settings)]

    def session_env(self, base_env: dict, *, role: str = "", sid: str = "",
                    system_prompt: str = "", target: str = "") -> dict:
        cfg = config.current()
        env = {}
        if cfg["gateway_url"] and "OPENAI_BASE_URL" not in os.environ:
            env["OPENAI_BASE_URL"] = cfg["gateway_url"]
        if cfg["api_key"] and "OPENAI_API_KEY" not in os.environ:
            env["OPENAI_API_KEY"] = cfg["api_key"]
        return env

    def normalize_events(self, raw_line: str) -> list[dict]:
        event = parse(raw_line)
        if not isinstance(event, dict):
            return []
        kind = event.get("type")
        if kind == "tool_use" and isinstance(event.get("part"), dict):
            part = event["part"]
            raw_name = str(part.get("tool") or "")
            mapped = self._TOOL_MAP.get(raw_name, raw_name)
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            args = state.get("input") if isinstance(state.get("input"), dict) else {}
            if mapped == "Read" and "file_path" not in args:
                path = args.get("filePath") or args.get("path") or args.get("file") or args.get("absolute_path")
                if isinstance(path, str):
                    args = {**args, "file_path": path}
            elif mapped == "Bash" and "command" not in args:
                cmd = args.get("cmd")
                if isinstance(cmd, str):
                    args = {**args, "command": cmd}
            tid = str(part.get("callID") or part.get("id") or f"opencode-{raw_name}")
            events = [{"type": "assistant", "message": {"id": tid, "content": [
                {"type": "tool_use", "id": tid, "name": mapped, "input": args},
            ]}}]
            status = state.get("status")
            if status in ("completed", "error") or "output" in state:
                events.append({"type": "user", "message": {"content": [
                    {"type": "tool_result", "tool_use_id": tid, "content": str(state.get("output") or ""), "is_error": status == "error"},
                ]}})
            return events
        if kind == "text" and isinstance(event.get("part"), dict) and isinstance(event["part"].get("text"), str):
            return [{"type": "assistant", "message": {"id": str(event.get("sessionID") or "opencode-msg"), "content": [
                {"type": "text", "text": event["part"]["text"]},
            ]}}]
        if kind == "step_finish" and isinstance(event.get("part"), dict):
            part = event["part"]
            toks = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
            cache = toks.get("cache") if isinstance(toks.get("cache"), dict) else {}
            model = str(part.get("model") or config.current()["preferred_model"] or "opencode")
            usage = {model: {
                "inputTokens": int(toks.get("input") or 0),
                "outputTokens": int(toks.get("output") or 0) + int(toks.get("reasoning") or 0),
                "cacheReadInputTokens": int(cache.get("read") or 0),
                "cacheCreationInputTokens": int(cache.get("write") or 0),
            }}
            return [{"type": "result", "is_error": False, "result": "", "num_turns": 1, "modelUsage": usage}]
        if kind == "result":
            return [{"type": "result", "is_error": bool(event.get("is_error")),
                     "result": str(event.get("result") or ""), "num_turns": int(event.get("num_turns") or 1),
                     "modelUsage": event.get("modelUsage") if isinstance(event.get("modelUsage"), dict) else {}}]
        if kind == "error":
            msg = _error_text(event.get("error") or event.get("message"), "opencode error")
            return [{"type": "result", "is_error": True, "result": msg, "terminal_reason": "api_error"}]
        return []

    def parse_result(self, output: str) -> dict:
        chunks: list[str] = []
        usage: dict[str, dict[str, int]] = {}
        turns = 0
        final: dict = {}
        for line in output.split("\n"):
            event = parse(line)
            if not isinstance(event, dict):
                continue
            if event.get("type") == "text" and isinstance(event.get("part"), dict) and isinstance(event["part"].get("text"), str):
                chunks.append(event["part"]["text"])
            else:
                for norm in self.normalize_events(line):
                    if norm.get("type") == "result":
                        if norm.get("is_error"):
                            return norm
                        turns += int(norm.get("num_turns") or 1)
                        for m, vals in (norm.get("modelUsage") or {}).items():
                            if isinstance(vals, dict):
                                bucket = usage.setdefault(m, {"inputTokens": 0, "outputTokens": 0, "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0})
                                for k in bucket:
                                    bucket[k] += int(vals.get(k) or 0)
                        final = norm
        if final:
            text = str(final.get("result") or "").strip() or "\n".join(chunks).strip()
            return {"type": "result", "is_error": False, "result": text, "num_turns": turns or 1, "modelUsage": usage}
        if chunks:
            return {"type": "result", "is_error": False, "result": "\n".join(chunks).strip(), "num_turns": 1}
        return {}

    def resume_hint(self, sid: str) -> str:
        return f"opencode run ({sid})"


def _split_command(raw: str, *, windows: bool | None = None) -> list[str]:
    """Split a shell command string safely across POSIX and Windows (stripping outer quotes on Windows)."""
    if not raw:
        return []
    is_win = (os.name == "nt") if windows is None else windows
    try:
        parts = shlex.split(raw, posix=not is_win)
    except ValueError:
        return []
    if is_win:
        parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'") else p for p in parts]
    return parts


class CommandHarness(Harness):
    """Generic external command harness configured via `harness_cmd` or `JIG_HARNESS_CMD`.

    Allows integrating any headless CLI agent (GitHub Copilot CLI, DeepSeek CLI, OpenCode,
    Aider, or a small local wrapper script) without modifying jig's Python source.
    The command receives the prompt on stdin and jig metadata in `JIG_ROLE`, `JIG_MODEL`,
    `JIG_HARNESS_SID`, `JIG_SYSTEM_PROMPT`, and `JIG_TRIAL_TARGET`.
    Stdout may emit jig canonical JSONL events or plain text ending in DONE / PASS / FAIL.
    """

    name = "command"
    display_name = "Custom command"
    description = "Run any external CLI via `harness_cmd` / `JIG_HARNESS_CMD` (Copilot CLI, DeepSeek, OpenCode, custom wrapper)."
    capabilities = {
        "per_path_write_acl": False,
        "read_only_tools": False,
        "session_resume": False,
        "subagents": False,
        "stream_events": True,
        "transcripts": False,
    }

    def _argv(self) -> list[str]:
        return _split_command(config.current()["harness_cmd"])

    def binary(self) -> str:
        argv = self._argv()
        return argv[0] if argv else ""

    def _cmd(self) -> list[str]:
        argv = self._argv()
        if not argv:
            raise ValueError("command harness requires harness_cmd in ~/.jig/config.json or JIG_HARNESS_CMD")
        return argv

    def maker_cmd(self, settings: Path, *, sid: str, resume: bool, alone: bool,
                  agents_json: str, strict_mcp: bool) -> list[str]:
        return self._cmd()

    def reviewer_cmd(self, settings: Path, *, why: str, planning: bool, sid: str, resume: bool,
                     alone: bool, strict_mcp: bool, observe: bool) -> list[str]:
        return self._cmd()

    def specialist_cmd(self, settings: Path, env: dict, *, system_prompt: str) -> list[str]:
        return self._cmd()

    def judge_cmd(self, settings: Path, *, system_prompt: str) -> list[str]:
        return self._cmd()

    def trial_cmd(self, settings: Path, env: dict, *, target: str) -> list[str]:
        return self._cmd()

    def session_env(self, base_env: dict, *, role: str = "", sid: str = "",
                    system_prompt: str = "", target: str = "") -> dict:
        env = {"JIG_ROLE": role, "JIG_HARNESS_SID": sid}
        model = self._selected_model(base_env=base_env)
        if model:
            env["JIG_MODEL"] = model
        if system_prompt:
            env["JIG_SYSTEM_PROMPT"] = system_prompt
        if target:
            env["JIG_TRIAL_TARGET"] = target
        return env

    def parse_result(self, output: str) -> dict:
        structured = super().parse_result(output)
        if structured:
            return structured
        text = output.strip()
        return {"type": "result", "is_error": False, "result": text, "num_turns": 1} if text else {}

    def resume_hint(self, sid: str) -> str:
        return f"command ({sid})"


REGISTRY: dict[str, Harness] = {
    "claude": ClaudeHarness(),
    "codex": CodexHarness(),
    "gemini": GeminiHarness(),
    "opencode": OpenCodeHarness(),
    "command": CommandHarness(),
}

AUTO_ORDER: tuple[str, ...] = ("claude", "codex", "gemini", "opencode", "command")


def resolve_auto() -> Harness:
    """Pick the first installed harness in capability order, falling back to claude."""
    for name in AUTO_ORDER:
        adapter = REGISTRY.get(name)
        if adapter and adapter.resolved_binary():
            return adapter
    return REGISTRY["claude"]


def register(adapter: Harness) -> None:
    if not isinstance(adapter, Harness) or not adapter.name:
        raise ValueError("adapter must be a Harness instance with a non-empty name")
    REGISTRY[adapter.name.lower()] = adapter


def available() -> tuple[str, ...]:
    return tuple(REGISTRY)


def get(name: str | None = None) -> Harness:
    chosen = (name or config.current()["harness"] or "auto").strip().lower()
    if chosen == "auto":
        return resolve_auto()
    if chosen not in REGISTRY:
        raise ValueError(f"unknown harness '{chosen}' (available: auto, {', '.join(REGISTRY)})")
    return REGISTRY[chosen]


def current() -> Harness:
    return get()


def list_info() -> list[dict]:
    return [adapter.detect() for adapter in REGISTRY.values()]
