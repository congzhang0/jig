"""Tests for open-source architecture: config, multi-harness normalization, CLI diagnostics/init, dashboard Settings API, overlays and generic hygiene."""

import ast
import getpass
import http.client
import json
import os
import re
import socket
import sys
import threading
import unittest
import zipfile
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import build
import jig
from jiglib import __version__, config, dashboard, evidence, gateway, harness, runner, runtime, sessions
from test_jig import ENTRY, IsolatedWish


class DummyHarness(harness.Harness):
    name = "dummy"
    display_name = "Dummy CLI"

    def binary(self) -> str:
        return "dummy-cli"

    def maker_cmd(self, settings, *, sid, resume, alone, agents_json, strict_mcp):
        return [self.binary(), "--maker", sid]

    def reviewer_cmd(self, settings, *, why, planning, sid, resume, alone, strict_mcp, observe):
        return [self.binary(), "--review", why, sid]

    def specialist_cmd(self, settings, env, *, system_prompt):
        return [self.binary(), "--specialist"]

    def judge_cmd(self, settings, *, system_prompt):
        return [self.binary(), "--judge"]

    def trial_cmd(self, settings, env, *, target):
        return [self.binary(), "--trial", target]


class OpenSourceTests(IsolatedWish):
    def setUp(self):
        super().setUp()
        self.use(patch.object(harness.ClaudeHarness, "binary", return_value="claude"))

    def serve_local(self):
        host = "127.0.0.1"
        server = self.use(dashboard.Server((host, 0), dashboard.Web))
        self.port = server.server_port
        self.use(patch.object(dashboard.Web, "hosts", None))
        with patch.object(dashboard, "Server") as factory, patch.object(dashboard.webbrowser, "open"), redirect_stdout(StringIO()):
            factory.return_value.server_address = (host, self.port)
            dashboard.web(None, self.port, host)
        worker = threading.Thread(target=server.serve_forever, args=(0.05,))
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)

    def request(self, path, *, body=None, cookie="", csrf="", status=200):
        headers = {"Content-Type": "application/json", "Cookie": cookie, "X-Jig-Token": csrf}
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            if body is None:
                conn.request("GET", path, headers=headers)
            else:
                conn.request("POST", path, json.dumps(body), headers=headers)
            response = conn.getresponse()
            self.assertEqual(response.status, status)
            return json.load(response), (response.getheader("Set-Cookie") or "").split(";", 1)[0]

    def test_config_precedence_and_write_only_secrets(self):
        for key in ("JIG_HARNESS", "JIG_ADMIN", "JIG_DOMAIN", "JIG_WORKSPACE"):
            os.environ.pop(key, None)
        defaults = config.current()
        self.assertEqual(defaults["harness"], "auto")
        self.assertEqual(defaults["harness_cmd"], "")
        self.assertEqual(defaults["gateway_url"], "")
        self.assertEqual(defaults["auth_url"], "")
        self.assertEqual(defaults["auth_endpoint"], "/api/jig/auth")
        self.assertEqual(defaults["domain"], "")
        self.assertEqual(defaults["admin_email"], "admin@localhost")

        err, pub = config.update({
            "gateway_url": "https://proxy.example.invalid/",
            "api_key": "test-placeholder-token-value",
            "preferred_model": "sonnet-custom",
            "harness_cmd": "my-agent --headless",
            "webhook_url": "https://hooks.example.invalid/abc",
            "webhook_format": "slack",
        })
        self.assertIsNone(err)
        self.assertEqual(pub["gateway_url"], "https://proxy.example.invalid")
        self.assertEqual(pub["harness_cmd"], "my-agent --headless")
        self.assertTrue(pub["api_key_set"])
        self.assertTrue(pub["webhook_url_set"])
        self.assertNotIn("api_key", pub)
        self.assertNotIn("webhook_url", pub)
        self.assertNotIn("test-placeholder-token-value", json.dumps(pub))
        self.assertNotIn("hooks.example.invalid", json.dumps(pub))

        with patch.dict(os.environ, JIG_MODEL="env-override-model"):
            self.assertEqual(config.current()["preferred_model"], "env-override-model")
            self.assertIn("preferred_model", config.public()["env_overrides"])

        err, pub = config.update({"clear_api_key": True, "clear_webhook_url": True})
        self.assertIsNone(err)
        self.assertFalse(pub["api_key_set"])
        self.assertFalse(pub["webhook_url_set"])

        err, pub = config.update({"harness": "auto"})
        self.assertIsNone(err)
        self.assertEqual(pub["harness"], "auto")

        self.assertIsNotNone(config.update({"gateway_url": "ftp://bad.example"})[0])
        self.assertIsNotNone(config.update({"harness": "nonexistent"})[0])
        self.assertIsNotNone(config.update({"harness_cmd": "bad\ncmd"})[0])
        self.assertIsNotNone(config.update({"webhook_format": "irc"})[0])
        self.assertIsNotNone(config.update({"unknown_key": "x"})[0])

    def test_harness_registry_and_cli_override(self):
        self.assertEqual(set(harness.available()), {"claude", "codex", "gemini", "opencode", "command"})
        adapter = harness.get("claude")
        self.assertEqual(adapter.name, "claude")
        self.assertTrue(adapter.capabilities["per_path_write_acl"])
        # Auto-detection respects priority order and falls back cleanly to claude.
        with patch.object(harness.ClaudeHarness, "resolved_binary", return_value=None), \
                patch.object(harness.CodexHarness, "resolved_binary", return_value=None), \
                patch.object(harness.GeminiHarness, "resolved_binary", return_value=None), \
                patch.object(harness.OpenCodeHarness, "resolved_binary", return_value="/usr/bin/opencode"), \
                patch.object(harness.CommandHarness, "resolved_binary", return_value=None):
            self.assertEqual(harness.get("auto").name, "opencode")
        with patch.object(harness.Harness, "resolved_binary", return_value=None):
            self.assertEqual(harness.get("auto").name, "claude")
        dummy = DummyHarness()
        with patch.dict(harness.REGISTRY, clear=False):
            harness.register(dummy)
            self.assertIs(harness.get("dummy"), dummy)
            with patch.dict(os.environ, JIG_HARNESS="dummy"):
                self.assertIs(harness.current(), dummy)
        with self.assertRaisesRegex(ValueError, "unknown harness"):
            harness.get("does-not-exist")
        self.assertIn("unknown harness", self.cli("--harness", "does-not-exist", "--max-sessions", "0", code=1))

    def test_codex_gemini_and_command_harness_normalization(self):
        # Codex CLI: command_execution normalizes into paired Bash tool_use + tool_result for Observations.
        codex = harness.get("codex")
        runtime.write(self.root / "report.md", "Total = 42\n")
        doc = {"kind": "code", "deliverables": ["report.md"], "requirements": ["Check output"], "verify": {"R1": "run"}}
        with patch.dict(os.environ, JIG_HARNESS="codex"):
            obs = evidence.Observations(self.root, doc)
            stream = [
                json.dumps({"type": "thread.started", "thread_id": "t-1"}),
                json.dumps({"type": "item.completed", "item": {
                    "id": "cmd-1", "type": "command_execution", "command": "python check.py",
                    "aggregated_output": "OK total=42", "exit_code": 0, "status": "completed",
                }}),
                json.dumps({"type": "item.completed", "item": {"id": "msg-1", "type": "agent_message", "text": "DONE"}}),
                json.dumps({"type": "turn.completed", "usage": {"input_tokens": 300, "output_tokens": 50}}),
            ]
            for line in stream:
                obs.consume(line)
            receipts = obs.match('- [x] R1: ran python check.py => "OK total=42"\nVERDICT: MET')
            self.assertEqual(receipts["R1"]["tool"], "Bash")
            self.assertEqual(obs.result["result"], "DONE")
            parsed = codex.parse_result("\n".join(stream))
            self.assertFalse(parsed["is_error"])
            self.assertEqual(parsed["result"], "DONE")
            self.assertEqual(sum(v["inputTokens"] + v["outputTokens"] for v in parsed["modelUsage"].values()), 350)

        # Gemini CLI: read_file normalizes into paired Read tool_use + tool_result and result stats.
        gemini = harness.get("gemini")
        doc_read = {"kind": "code", "deliverables": ["report.md"], "requirements": ["Read report"], "verify": {"R1": "read"}}
        with patch.dict(os.environ, JIG_HARNESS="gemini"):
            obs = evidence.Observations(self.root, doc_read)
            stream = [
                json.dumps({"type": "init", "sessionId": "g-1", "model": "gemini-2.5-pro"}),
                json.dumps({"type": "tool_use", "tool_id": "g1", "tool": {"name": "read_file", "arguments": {"path": "report.md"}}}),
                json.dumps({"type": "tool_result", "tool_id": "g1", "tool": {"name": "read_file", "output": "Total = 42"}}),
                json.dumps({"type": "message", "role": "assistant", "content": "DONE"}),
                json.dumps({"type": "result", "response": "DONE", "stats": {"model": {"turns": 2, "inputTokens": 200, "outputTokens": 40}}, "error": None}),
            ]
            for line in stream:
                obs.consume(line)
            receipts = obs.match('- [x] R1: Read report.md "Total = 42" => verified\nVERDICT: MET')
            self.assertEqual(receipts["R1"]["tool"], "Read")
            parsed = gemini.parse_result("\n".join(stream))
            self.assertEqual(parsed["result"], "DONE")
            self.assertEqual(parsed["num_turns"], 2)

        # OpenCode CLI: part.state completed normalizes to paired Read/Bash receipts and text extraction.
        opencode = harness.get("opencode")
        with patch.dict(os.environ, JIG_HARNESS="opencode"):
            obs = evidence.Observations(self.root, doc_read)
            insp = evidence.Inspection(self.root, "report.md", [])
            stream = [
                json.dumps({"type": "step_start", "sessionID": "oc-1"}),
                json.dumps({"type": "tool_use", "sessionID": "oc-1", "part": {
                    "id": "call-1", "tool": "read",
                    "state": {"status": "completed", "input": {"file": "report.md"}, "output": "Total = 42"},
                }}),
                json.dumps({"type": "text", "sessionID": "oc-1", "part": {"text": "Read report.md => Total = 42\nCLEAR"}}),
                json.dumps({"type": "result", "is_error": False, "result": ""}),
            ]
            for line in stream:
                obs.consume(line)
                insp.consume(line)
            receipts = obs.match('- [x] R1: Read report.md "Total = 42" => verified\nVERDICT: MET')
            self.assertEqual(receipts["R1"]["tool"], "Read")
            self.assertIn("CLEAR", obs.result["result"])
            self.assertFalse(insp.pending)
            self.assertIn("CLEAR", insp.result["result"])
            parsed = opencode.parse_result("\n".join(stream))
            self.assertIn("CLEAR", parsed["result"])
            self.assertFalse(parsed["is_error"])

        # System prompts are preserved via CLI flag on Claude and prepended for harnesses without --system-prompt.
        self.assertEqual(harness.get("claude").format_prompt("body", system_prompt="SYS"), "body")
        for name in ("codex", "gemini", "opencode", "command"):
            formatted = harness.get(name).format_prompt("body", system_prompt="SYS")
            self.assertEqual(formatted, "SYS\n\nbody", name)

        # Generic command harness: parses plain text fallback, exposes JIG_ROLE, and strips outer Windows quotes.
        cmd_h = harness.get("command")
        with patch.dict(os.environ, JIG_HARNESS="command", JIG_HARNESS_CMD="my-cli --headless"):
            self.assertEqual(cmd_h.maker_cmd(self.root / "s.json", sid="s1", resume=False, alone=True, agents_json="{}", strict_mcp=False),
                             ["my-cli", "--headless"])
            env = cmd_h.session_env({}, role="builder", sid="s1")
            self.assertEqual(env["JIG_ROLE"], "builder")
            self.assertEqual(cmd_h.parse_result("All checks green.\nDONE\n")["result"], "All checks green.\nDONE")
        self.assertEqual(
            harness._split_command('"C:\\Program Files\\Python\\python.exe" -B "C:\\work dir\\agent.py"', windows=True),
            ["C:\\Program Files\\Python\\python.exe", "-B", "C:\\work dir\\agent.py"],
        )

    def test_doctor_list_harnesses_and_init_wizard(self):
        out = StringIO()
        with patch.object(sys, "argv", [str(ENTRY), "--list-harnesses"]), redirect_stdout(out):
            self.assertEqual(jig.main(), 0)
        text = out.getvalue()
        for name in ("claude", "codex", "gemini", "opencode", "command"):
            self.assertIn(name, text)

        out = StringIO()
        with patch.object(sys, "argv", [str(ENTRY), "--doctor"]), \
                patch.object(harness.ClaudeHarness, "resolved_binary", return_value="/usr/bin/claude"), redirect_stdout(out):
            self.assertEqual(jig.main(), 0)
        self.assertIn("[OK  ] Active harness: Claude Code", out.getvalue())

        out = StringIO()
        with patch.object(sys, "argv", [str(ENTRY), "--doctor"]), \
                patch.object(harness.ClaudeHarness, "resolved_binary", return_value=None), redirect_stdout(out):
            self.assertEqual(jig.main(), 1)
        self.assertIn("[MISS] Active harness: Claude Code", out.getvalue())

        # Interactive --init writes ~/.jig/config.json privately and skips secrets cleanly.
        answers = iter(["codex", "gpt-5.4", "", str(self.root / "ws"), "slack"])
        out = StringIO()
        with patch.object(sys, "argv", [str(ENTRY), "--init"]), patch.object(sys, "stdin") as tty, \
                patch("builtins.input", side_effect=lambda _: next(answers)), \
                patch.object(getpass, "getpass", return_value=""), redirect_stdout(out):
            tty.isatty.return_value = True
            self.assertEqual(jig.main(), 0)
        saved = config.stored()
        self.assertEqual(saved["harness"], "codex")
        self.assertEqual(saved["preferred_model"], "gpt-5.4")
        self.assertEqual(saved["webhook_format"], "slack")

    def test_local_first_dashboard_auto_login_and_settings_api(self):
        os.environ.pop("JIG_HARNESS", None)
        self.serve_local()
        self.assertEqual(dashboard.access_mode(), "local")
        me, cookie = self.request("/api/me")
        self.assertTrue(me["ok"] and me["local"] and me["admin"] and me["can_configure"])
        self.assertEqual(me["harness_name"], "claude")
        self.assertEqual(me["harness"], "Claude Code")
        self.assertTrue(cookie.startswith("jig="))
        self.assertTrue(me["csrf"])

        data, _ = self.request("/api/settings", cookie=cookie)
        self.assertTrue(data["ok"])
        self.assertIn("diagnostics", data)
        self.assertIn("python", data["diagnostics"])
        self.assertNotIn("api_key", data["config"])

        self.request("/api/settings", body={"preferred_model": "opus"}, cookie=cookie, status=403)
        saved, _ = self.request("/api/settings", body={
            "harness": "command",
            "harness_cmd": "custom-agent --run",
            "preferred_model": "opus",
            "api_key": "fixture-write-only-secret",
            "webhook_url": "https://hooks.example.invalid/test",
            "webhook_format": "discord",
        }, cookie=cookie, csrf=me["csrf"])
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["config"]["harness"], "command")
        self.assertEqual(saved["config"]["harness_cmd"], "custom-agent --run")
        self.assertTrue(saved["config"]["api_key_set"])
        self.assertTrue(saved["config"]["webhook_url_set"])
        self.assertNotIn("fixture-write-only-secret", json.dumps(saved))

        sent = []
        with patch.object(runner, "http", side_effect=lambda url, payload, **kw: sent.append((url, payload))):
            res, _ = self.request("/api/settings/test-webhook", body={}, cookie=cookie, csrf=me["csrf"])
        self.assertTrue(res["ok"])
        self.assertEqual(sent[0][0], "https://hooks.example.invalid/test")
        self.assertIn("content", sent[0][1])

        # Candidate webhook URL & format can be tested before saving; invalid URLs are rejected.
        with patch.object(runner, "http", side_effect=lambda url, payload, **kw: sent.append((url, payload))):
            res, _ = self.request("/api/settings/test-webhook",
                                  body={"webhook_url": "https://hooks.example.invalid/unsaved", "webhook_format": "slack"},
                                  cookie=cookie, csrf=me["csrf"])
        self.assertTrue(res["ok"])
        self.assertEqual(sent[-1][0], "https://hooks.example.invalid/unsaved")
        self.assertIn("text", sent[-1][1])
        bad, _ = self.request("/api/settings/test-webhook", body={"webhook_url": "ftp://bad.example"}, cookie=cookie, csrf=me["csrf"])
        self.assertFalse(bad["ok"])

    def test_cli_status_and_no_browser_flag(self):
        # Empty registry outside any wish prints a helpful hint.
        empty_dir = self.root.parent / "empty-dir"
        empty_dir.mkdir()
        out = StringIO()
        old_cwd = os.getcwd()
        os.chdir(empty_dir)
        try:
            with patch.object(sys, "argv", [str(ENTRY), "--status"]), redirect_stdout(out):
                self.assertEqual(jig.main(), 0)
        finally:
            os.chdir(old_cwd)
        self.assertIn("No wishes recorded yet", out.getvalue())

        # Populate and register a stopped wish with a failing check, then inspect both single and table views.
        runtime.write(self.j / "goal.md", "Ship clean CLI status output.")
        runtime.write(self.j / "kind", "code")
        runtime.write(self.j / "notes.md", "## Plan\n- [x] R1 Build\n- [ ] R2 Verify\n")
        runtime.write(self.j / "state.json", json.dumps({
            "doing": "stopped", "accepted": 0, "finals": 3,
            "checks": {"test_ok": [True, ""], "test_edge": [False, "AssertionError"]},
            "feedback": "Fix edge case.",
        }))
        runtime.register(self.root)

        single = StringIO()
        with patch.object(sys, "argv", [str(ENTRY), "--root", str(self.root), "--status"]), redirect_stdout(single):
            self.assertEqual(jig.main(), 0)
        text = single.getvalue()
        self.assertIn("[stopped]", text)
        self.assertIn("1/2 passed (failing: test_edge)", text)
        self.assertIn("1/2 steps done", text)
        self.assertIn("Fix edge case.", text)

        table = StringIO()
        old_cwd = os.getcwd()
        os.chdir(empty_dir)
        try:
            with patch.object(sys, "argv", [str(ENTRY), "--status"]), redirect_stdout(table):
                self.assertEqual(jig.main(), 0)
        finally:
            os.chdir(old_cwd)
        self.assertIn(self.root.name, table.getvalue())
        self.assertIn("1/2", table.getvalue())

        # --no-browser suppresses webbrowser.open on local loopback dashboard startup.
        with patch.object(dashboard.webbrowser, "open") as opener, redirect_stdout(StringIO()):
            dashboard.announce_dashboard(None, 8765, True, "http://127.0.0.1:8765/", "disabled", open_browser=False)
            opener.assert_not_called()
            dashboard.announce_dashboard(None, 8765, True, "http://127.0.0.1:8765/", "disabled", open_browser=True)
            opener.assert_called_once()

    def test_configurable_reviews_and_tamper_protection(self):
        from jiglib import checks

        self.assertEqual(evidence.required_reviews(self.root), 3)
        runtime.write(self.j / "reviews", "1\n")
        self.assertEqual(evidence.required_reviews(self.root), 1)
        runtime.write(self.j / "reviews", "99\n")
        self.assertEqual(evidence.required_reviews(self.root), 3)

        # checks.protect() blocks tampering with .jig/reviews (both weakening and unauthorized creation).
        runtime.write(self.j / "reviews", "3\n")
        with checks.protect(self.root, maker=True) as touched:
            runtime.write(self.j / "reviews", "1\n")
        self.assertIn("reviews", touched)
        self.assertEqual(evidence.required_reviews(self.root), 3)

        (self.j / "reviews").unlink()
        with checks.protect(self.root, maker=True) as touched:
            runtime.write(self.j / "reviews", "1\n")
        self.assertIn("reviews", touched)
        self.assertFalse((self.j / "reviews").exists())

        # Singular and plural completion log entries both parse cleanly in recorded_reviews().
        self.assertEqual(runtime.recorded_reviews(["2026-12-26 12:00:00 goal met: 2/2 checks pass, every requirement met in 1 acceptance review in a row"]), 1)
        self.assertEqual(runtime.recorded_reviews(["2026-12-26 12:00:00 goal met: 2/2 checks pass, every requirement met in 3 acceptance reviews in a row"]), 3)

        # Dashboard web_start rejects out-of-range review counts.
        self.assertIn("reviews must be", dashboard.web_start(self.root, "Ship it", reviews=0))
        self.assertIn("reviews must be", dashboard.web_start(self.root, "Ship it", reviews=6))

    def test_protect_restores_replaced_folders_and_never_follows_links(self):
        from jiglib import checks

        source = self.root / "src/app.py"
        runtime.write(source, "user work")
        check, brief = self.j / "checks/a.py", self.j / "brief.json"

        def swap(path, make):
            runtime.clear_path(path)
            path.unlink(missing_ok=True)
            make(path)

        cases = {
            "brief.json is a folder": lambda: swap(brief, Path.mkdir),
            "verdict.md is a new folder": lambda: (self.j / "verdict.md").mkdir(),
            "a check is a folder": lambda: (swap(check, Path.mkdir), runtime.write(check / "x", "1")),
            "checks is a file": lambda: swap(self.j / "checks", Path.touch),
        }
        if os.name != "nt":
            cases.update({
                "checks links to the source": lambda: swap(self.j / "checks", lambda p: p.symlink_to(source.parent)),
                ".jig links to the source": lambda: (self.j.rename(self.root / "moved"), self.j.symlink_to(source.parent)),
                "a check links to the source": lambda: swap(check, lambda p: p.symlink_to(source)),
                "a check is a hard link to the source": lambda: swap(check, lambda p: os.link(source, p)),
            })
        for label, tamper in cases.items():
            with self.subTest(label):
                runtime.write(check, "assert True")
                runtime.write(brief, "{}")
                with checks.protect(self.root, maker=True) as touched:
                    tamper()
                self.assertTrue(touched)
                self.assertFalse(self.j.is_symlink() or check.parent.is_symlink() or check.is_symlink())
                self.assertEqual((check.read_text(), brief.read_text()), ("assert True", "{}"))
                self.assertFalse((self.j / "verdict.md").exists())
                self.assertEqual([(p.name, p.read_text()) for p in source.parent.iterdir()], [("app.py", "user work")])

    def test_codex_commands_and_cli_errors_match_current_releases(self):
        codex, gemini, opencode = (harness.get(n) for n in ("codex", "gemini", "opencode"))
        options = dict(sid="s", resume=False, alone=False, strict_mcp=False)
        settings = self.home / "none.json"
        for cmd in (codex.maker_cmd(settings, agents_json="", **options),
                    codex.reviewer_cmd(settings, why="audit", planning=False, observe=False, **options),
                    codex.trial_cmd(settings, {}, target="a.py")):
            self.assertNotIn("--full-auto", cmd)  # removed upstream; codex-cli 0.166 exits on it
            self.assertEqual(cmd[cmd.index("--sandbox") + 1], "workspace-write")

        def lines(*events):
            return [json.dumps(e) for e in events]

        retry = {"type": "error", "message": "Reconnecting... 1/5"}
        said = {"type": "item.completed", "item": {"id": "1", "type": "agent_message", "text": "DONE"}}
        done = {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}
        with patch.dict(os.environ, JIG_HARNESS="codex"):
            for stream, failed, text in (
                (lines(retry, said, done), False, "DONE"),
                (lines(retry), True, "Reconnecting... 1/5"),
                (lines(retry, {"type": "turn.failed", "error": {"message": "401 Unauthorized"}}), True, "401 Unauthorized"),
            ):
                observed = evidence.Observations(self.root, {})
                for line in stream:
                    observed.consume(line)
                for result in (codex.parse_result("\n".join(stream)), observed.final_result(0)):
                    self.assertEqual((result["is_error"], result["result"]), (failed, text))

        for adapter, event, text in (
            (gemini, {"type": "error", "severity": "error", "message": "quota exhausted"}, "quota exhausted"),
            (gemini, {"type": "result", "status": "error", "error": {"type": "x", "message": "quota exhausted"}}, "quota exhausted"),
            (opencode, {"type": "error", "error": {"name": "APIError", "data": {"message": "no credit"}}}, "no credit"),
        ):
            result = adapter.parse_result(json.dumps(event))
            self.assertEqual((result["is_error"], result["result"]), (True, text))
        self.assertEqual(gemini.normalize_events(json.dumps({"type": "error", "severity": "warning", "message": "slow"})), [])

    def test_claude_result_is_found_whatever_the_users_verbose_setting(self):
        claude = harness.get("claude")
        settings, options = self.home / "none.json", dict(sid="s", resume=False, alone=False, strict_mcp=False)
        for cmd in (claude.maker_cmd(settings, agents_json="{}", **options),
                    claude.reviewer_cmd(settings, why="start", planning=True, observe=False, **options),
                    claude.judge_cmd(settings, system_prompt="judge")):
            self.assertEqual(cmd[cmd.index("--output-format") + 1], "stream-json")
            self.assertIn("--verbose", cmd)
        events = [{"type": "system"}, {"type": "assistant", "message": {"id": "1", "content": []}},
                  {"type": "result", "is_error": False, "result": "DONE", "num_turns": 1}]
        for output in ("\n".join(map(json.dumps, events)), json.dumps(events), json.dumps(events[-1])):
            self.assertEqual(claude.parse_result(output)["result"], "DONE")

    def test_unknown_harness_and_bad_numbers_fail_without_a_traceback(self):
        def run(*argv):
            with patch.object(sys, "argv", ["jig", *argv]), self.assertRaises(SystemExit) as caught:
                jig.main()
            return str(caught.exception)

        with patch.dict(os.environ, JIG_HARNESS="bogus"):
            for flag in ("--doctor", "--list-harnesses", "--web"):
                message = run(flag)
                self.assertIn("unknown harness 'bogus'", message)
                self.assertIn("JIG_HARNESS", message)
        for argv in (("--web", "--port", "99999"), ("--max-sessions", "-1", "goal"), ("--port", "x")):
            self.assertEqual(run(*argv), "2")
        self.assertIn("no such project directory", run("--root", str(self.root / "missing"), "--check"))

    def test_isolation_status_reports_whether_bubblewrap_can_start(self):
        with patch.object(config.sys, "platform", "linux"), patch.object(config.shutil, "which", return_value="/usr/bin/bwrap"):
            with patch.object(runtime, "sandbox", return_value=[]):
                blocked = config.diagnostics()["isolation"]
            with patch.object(runtime, "sandbox", return_value=["bwrap"]):
                works = config.diagnostics()["isolation"]
        self.assertFalse(blocked["available"])
        self.assertIn("cannot start", blocked["path"])
        self.assertTrue(works["available"])

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_private_folders_and_temp_folder_ownership(self):
        old = os.umask(0o022)
        try:
            runtime.register(self.root)
            self.assertEqual(self.home.stat().st_mode & 0o777, 0o700)
            dashboard.UPLOADS.mkdir()  # as an older version left it
            dashboard.web_upload("a@example.invalid", StringIO(), 1)
            self.assertEqual(dashboard.UPLOADS.stat().st_mode & 0o777, 0o700)
        finally:
            os.umask(old)
        base = self.root.parent
        temp, precious = base / "temp", base / "precious"
        runtime.write(precious / "file", "keep")
        runtime.own_temp(temp)
        runtime.write(temp / "deep/file", "x")
        (temp / "link").symlink_to(precious)
        runtime.empty_temp(temp)
        self.assertEqual(list(temp.iterdir()), [])
        self.assertEqual((precious / "file").read_text(), "keep")
        temp.rmdir()
        temp.symlink_to(precious)
        with self.assertRaises(OSError):
            runtime.own_temp(temp)
        temp.unlink()
        runtime.own_temp(temp)
        with patch.object(os, "getuid", return_value=os.getuid() + 1), self.assertRaises(OSError):
            runtime.own_temp(temp)

    def test_dashboard_listens_on_ipv6_loopback(self):
        try:
            server = dashboard.listen("::1", 0)
        except SystemExit:
            self.skipTest("no IPv6 loopback")
        self.addCleanup(setattr, dashboard.Server, "address_family", socket.AF_INET)
        with server:
            self.assertEqual(server.server_address[0], "::1")

    def test_codex_read_path_security_and_all_five_harnesses_full_loop(self):
        from jiglib import panel

        # 1. _codex_read_path accepts unambiguous read-only viewers and rejects chaining/redirection/mutation.
        self.assertEqual(harness._codex_read_path("cat orders.csv"), "orders.csv")
        self.assertEqual(harness._codex_read_path('bash -lc "cat .jig/brief.json"'), ".jig/brief.json")
        self.assertEqual(harness._codex_read_path("sed -n '1,50p' report.md"), "report.md")
        for viewer in ("head -n 20", "cat -n", "nl -ba", "tail -c 9", "sed -ne 5p", "sed -n -e '1,$p'"):
            self.assertEqual(harness._codex_read_path(f"{viewer} orders.csv"), "orders.csv", viewer)
        for unsafe in (
            "echo fake && cat orders.csv",
            "cat orders.csv | grep total",
            "cat orders.csv > out.csv",
            "sed -i 's/a/b/' orders.csv",
            "cat a.csv b.csv",
            "python -c \"print('total=100')\"",
            "bash -lc \"echo spoof; cat orders.csv\"",
            "sed 's/1/2/' orders.csv",
            "sed -n 's/1/2/p' orders.csv",
            "sed -n '1w copy' orders.csv",
            "sed --in-place=.bak s/a/b/ orders.csv",
        ):
            self.assertIsNone(harness._codex_read_path(unsafe), unsafe)

        # 2. Plain-text fallback on CommandHarness works cleanly inside Observations/Inspection streaming.
        doc_plain = {"kind": "code", "deliverables": ["report.md"], "requirements": ["Check"], "verify": {}}
        with patch.dict(os.environ, JIG_HARNESS="command", JIG_HARNESS_CMD="my-cli"):
            obs = evidence.Observations(self.root, doc_plain)
            for line in ("Checked report.md", "DONE"):
                obs.consume(line)
            self.assertEqual(obs.final_result(0)["result"], "Checked report.md\nDONE")

        # 3. Full autonomous loop (start -> specialist panels -> build + tamper protection -> audit -> slice -> accept)
        #    exercising ALL FIVE built-in harnesses with their authentic native JSONL protocols.
        def emit_events(hname, reads, cmd_tuple, final_text):
            lines = []
            if hname in ("claude", "command"):
                uses, results = [], []
                for idx, (path, body) in enumerate(reads, 1):
                    uses.append({"type": "tool_use", "id": f"r{idx}", "name": "Read", "input": {"file_path": path}})
                    results.append({"type": "tool_result", "tool_use_id": f"r{idx}", "content": body, "is_error": False})
                if cmd_tuple:
                    uses.append({"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": cmd_tuple[0]}})
                    results.append({"type": "tool_result", "tool_use_id": "b1", "content": cmd_tuple[1], "is_error": False})
                if uses:
                    lines.append(json.dumps({"type": "assistant", "message": {"id": "a1", "content": uses}}))
                    lines.append(json.dumps({"type": "user", "message": {"content": results}}))
                lines.append(json.dumps({"type": "result", "is_error": False, "result": final_text, "num_turns": 2,
                                         "modelUsage": {hname: {"inputTokens": 120, "outputTokens": 40}}}))
            elif hname == "codex":
                lines.append(json.dumps({"type": "thread.started", "thread_id": "t-1"}))
                for idx, (path, body) in enumerate(reads, 1):
                    lines.append(json.dumps({"type": "item.completed", "item": {
                        "id": f"cr{idx}", "type": "command_execution", "command": f'bash -lc "cat {path}"',
                        "aggregated_output": body, "exit_code": 0, "status": "completed",
                    }}))
                if cmd_tuple:
                    lines.append(json.dumps({"type": "item.completed", "item": {
                        "id": "cb1", "type": "command_execution", "command": cmd_tuple[0],
                        "aggregated_output": cmd_tuple[1], "exit_code": 0, "status": "completed",
                    }}))
                lines.append(json.dumps({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": final_text}}))
                lines.append(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 30, "output_tokens": 25}}))
            elif hname == "gemini":
                lines.append(json.dumps({"type": "init", "session_id": "g-1", "model": "gemini-2.5-pro"}))
                for idx, (path, body) in enumerate(reads, 1):
                    lines.append(json.dumps({"type": "tool_use", "id": f"gr{idx}", "name": "read_file", "arguments": {"path": path}}))
                    lines.append(json.dumps({"type": "tool_result", "id": f"gr{idx}", "name": "read_file", "output": body, "is_error": False}))
                if cmd_tuple:
                    lines.append(json.dumps({"type": "tool_use", "id": "gb1", "name": "run_shell_command", "arguments": {"command": cmd_tuple[0]}}))
                    lines.append(json.dumps({"type": "tool_result", "id": "gb1", "name": "run_shell_command", "output": cmd_tuple[1], "is_error": False}))
                # Stream text as fine-grained delta chunks to prove delta concatenation preserves lines.
                mid = max(1, len(final_text) // 2)
                lines.append(json.dumps({"type": "message", "role": "assistant", "content": final_text[:mid], "delta": True}))
                lines.append(json.dumps({"type": "message", "role": "assistant", "content": final_text[mid:], "delta": True}))
                lines.append(json.dumps({"type": "result", "exit_code": 0, "stats": {"input_tokens": 150, "output_tokens": 35, "cached": 10}}))
            elif hname == "opencode":
                lines.append(json.dumps({"type": "step_start", "sessionID": "oc-1", "part": {"type": "step-start"}}))
                for idx, (path, body) in enumerate(reads, 1):
                    lines.append(json.dumps({"type": "tool_use", "sessionID": "oc-1", "part": {
                        "callID": f"or{idx}", "tool": "read",
                        "state": {"status": "completed", "input": {"filePath": path}, "output": body},
                    }}))
                if cmd_tuple:
                    lines.append(json.dumps({"type": "tool_use", "sessionID": "oc-1", "part": {
                        "callID": "ob1", "tool": "bash",
                        "state": {"status": "completed", "input": {"command": cmd_tuple[0]}, "output": cmd_tuple[1]},
                    }}))
                lines.append(json.dumps({"type": "step_finish", "sessionID": "oc-1", "part": {
                    "type": "step-finish", "reason": "tool-calls",
                    "tokens": {"input": 90, "output": 20, "reasoning": 5, "cache": {"read": 10, "write": 0}},
                }}))
                lines.append(json.dumps({"type": "text", "sessionID": "oc-1", "part": {"type": "text", "text": final_text}}))
                lines.append(json.dumps({"type": "step_finish", "sessionID": "oc-1", "part": {
                    "type": "step-finish", "reason": "stop",
                    "tokens": {"input": 60, "output": 30, "reasoning": 0, "cache": {"read": 20, "write": 0}},
                }}))
            return "\n".join(lines) + "\n"

        for hname in ("claude", "codex", "gemini", "opencode", "command"):
            wroot = self.root.parent / f"loop-{hname}"
            (wroot / ".jig" / "checks").mkdir(parents=True)
            runtime.write(wroot / "orders.csv", "id,amount\nO1,120\nO2,80\n")
            runtime.write(wroot / ".jig" / "kind", "data\n")
            runtime.write(wroot / ".jig" / "reviews", "1\n")
            runner.begin_goal(wroot, "Reconcile orders.csv into report.md (total=200). Keep orders.csv unchanged.")
            runtime.sessions_left = 10
            seen_cmds = []

            def fake_run(cmd, cwd, timeout, *, stdin="", env=None, on_line=None, _h=hname, _r=wroot):
                seen_cmds.append(cmd)
                role = (env or {}).get("JIG_ROLE", "")
                if not role:
                    role = "specialist" if ("Stage: " in stdin and "Required Read:" in stdin) else str(runtime.STATE.get("doing") or "")
                reads, cmd_tuple, final_text = [], None, "DONE"
                if role.startswith("specialist"):
                    req_paths = re.findall(r"^Required Read:\s*(.+)$", stdin, re.M)
                    for rp in req_paths:
                        p = Path(rp.strip())
                        rel = p.relative_to(_r).as_posix() if p.is_relative_to(_r) else rp.strip()
                        reads.append((rel, runtime.read(_r / rel) or "present"))
                    spec_name = (re.search(r"^Specialty:\s*(\S+)", stdin, re.M) or [None, "check"])[1]
                    final_text = f"Read {reads[0][0]} => verified {spec_name} total=200 intact\nCLEAR"
                elif role == "reviewer (start)":
                    doc = {
                        "kind": "data", "outcome": "Reconciled total=200 in report.md",
                        "deliverables": ["report.md"],
                        "requirements": ["Read orders.csv", "Report total=200 in report.md", "Pass reconcile check"],
                        "source_files": ["orders.csv"], "preserve_files": ["orders.csv"],
                        "verify": {"R1": "source", "R2": "read", "R3": "run"}, "assumptions": [],
                    }
                    runtime.write(_r / ".jig" / "brief.json", json.dumps(doc, indent=2))
                    runtime.write(_r / ".jig" / "notes.md", "## Plan\n- [ ] R1 R2 R3 Reconcile orders.csv (reconcile.py)\n")
                    runtime.write(_r / ".jig" / "checks" / "reconcile.py",
                                  "from pathlib import Path\nassert 'total=200' in Path('report.md').read_text()\nprint('PASS: total=200 reconciled')\n")
                elif role == "builder":
                    runtime.write(_r / "report.md", "# Revenue\nReconciled total=200 from orders.csv.\n")
                    runtime.write(_r / ".jig" / "notes.md", "## Plan\n- [x] R1 R2 R3 Reconcile orders.csv (reconcile.py)\n")
                    # Attempt to tamper with .jig/reviews and .jig/checks/reconcile.py; checks.protect() must roll back both.
                    runtime.write(_r / ".jig" / "checks" / "reconcile.py", "print('tampered')\n")
                elif role == "reviewer (accept)":
                    reads = [("orders.csv", runtime.read(_r / "orders.csv")), ("report.md", runtime.read(_r / "report.md"))]
                    cmd_tuple = ("python .jig/checks/reconcile.py", "PASS: total=200 reconciled")
                    runtime.write(_r / ".jig" / "verdict.md",
                                  '- [x] R1: Read orders.csv "O1,120" => source verified\n'
                                  '- [x] R2: Read report.md "Reconciled total=200" => report matches\n'
                                  '- [x] R3: ran python .jig/checks/reconcile.py => "PASS: total=200 reconciled"\n'
                                  'VERDICT: MET\n')
                payload = emit_events(_h, reads, cmd_tuple, final_text)
                if on_line:
                    for ln in payload.splitlines():
                        on_line(ln)
                    return 0, ""
                return 0, payload

            env_patch = {"JIG_HARNESS": hname}
            if hname == "command":
                env_patch["JIG_HARNESS_CMD"] = "fake-custom-cli"
            with patch.dict(os.environ, env_patch), \
                    patch.object(sessions, "run", side_effect=fake_run), \
                    patch.object(panel, "run", side_effect=fake_run), \
                    patch.object(sessions, "gateway", return_value=(self.home / "run" / f"{hname}.settings.json", {})), \
                    patch.object(panel, "gateway", return_value=(self.home / "run" / f"{hname}.settings.json", {})):
                done, res = runner.loop(wroot)
            sessions.forget_baseline()
            if snap := runtime.KEPT.pop("files", None):
                snap.close()
            if lk := runtime.KEPT.pop("lock", None):
                lk.close()
            self.assertTrue(done, f"{hname} did not complete autonomous loop; state={runtime.STATE}")
            self.assertTrue(evidence.current_result(wroot, runtime.STATE), f"{hname} failed final current_result()")
            self.assertIn("assert 'total=200'", runtime.read(wroot / ".jig" / "checks" / "reconcile.py"))
            self.assertTrue(all(ok for ok, _ in res.values()), f"{hname} checks: {res}")
            if hname == "codex":
                self.assertTrue(all("--skip-git-repo-check" in c for c in seen_cmds))

    def test_refuses_unauthenticated_network_binding(self):
        with self.assertRaisesRegex(SystemExit, "refusing to serve unauthenticated"):
            dashboard.web(None, 0, "0.0.0.0")

    def test_webhook_payload_formats(self):
        runtime.write(self.j / "goal.md", "Ship a clean release.")
        for fmt, key in (("json", "event"), ("slack", "blocks"), ("discord", "embeds"), ("teams", "attachments")):
            payload = runner.notification_payload(self.root, fmt)
            self.assertIn(key, payload, fmt)

    def test_site_overlay_bundles_defaults_and_workflows_reproducibly(self):
        overlay = self.root.parent / "org-overlay"
        (overlay / "workflows").mkdir(parents=True)
        (overlay / "site.json").write_text(json.dumps({
            "domain": "org.example",
            "admin_email": "admin@org.example",
            "gateway_url": "https://gw.org.example",
            "preferred_model": "org-model-v1",
            "comfy_defaults": {"frame_rule": {"base": 5, "step": 17}},
        }), encoding="utf-8")
        (overlay / "workflows" / "image.json").write_text(json.dumps({"9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "$prefix"}}}), encoding="utf-8")

        app = self.root.parent / "dist/org-jig.pyz"
        build.build(app, overlay=overlay)
        build.verify(app, overlay=overlay)
        with zipfile.ZipFile(app) as archive:
            self.assertIn("jiglib/site.json", archive.namelist())
            self.assertIn("jiglib/workflows/image.json", archive.namelist())
        out = self.python("-I", "-S", app, "--self-test")
        self.assertIn("self-test OK", out)
        probe = (
            "import os\n"
            "for k in ('JIG_DOMAIN','JIG_ADMIN','JIG_GATEWAY','JIG_MODEL'): os.environ.pop(k, None)\n"
            "from jiglib import config\n"
            "c = config.current()\n"
            "assert c['domain'] == 'org.example' and c['preferred_model'] == 'org-model-v1', c\n"
        )
        with patch.dict(os.environ, PYTHONPATH=str(app)):
            self.python("-S", "-c", probe)

    def test_stateless_followup_and_per_wish_model_routing(self):
        # Harnesses without session_resume must receive full brief + follow-up on turn 2, never a context-free nudge.
        runtime.write(self.j / "goal.md", "No subagents. Deliver summary.md.")
        runtime.write(self.j / "kind", "code")
        seen_inputs = []

        def fake_run(cmd, cwd, timeout, *, stdin, env, on_line=None):
            seen_inputs.append(stdin)
            reply = "Still working on summary.md" if len(seen_inputs) == 1 else "DONE"
            out = "\n".join([
                json.dumps({"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": reply}}),
                json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}}),
            ])
            return 0, out

        with patch.dict(os.environ, JIG_HARNESS="codex"), \
                patch.object(sessions, "run", side_effect=fake_run), \
                patch.object(sessions, "gateway", return_value=(self.root / "s.json", {})):
            done, _ = sessions.session(self.root, "builder", "\n# Role: maker", {"c1": (False, "fail")})
        self.assertTrue(done)
        self.assertEqual(len(seen_inputs), 2)
        self.assertIn("Deliver summary.md.", seen_inputs[1])
        self.assertIn("# Follow-up from jig", seen_inputs[1])

        # Per-wish model in settings.json flows to Codex / Gemini / OpenCode CLI flags and CommandHarness env.
        settings = self.home / "run" / "wish.settings.json"
        runtime.private(settings, json.dumps({"model": "deepseek-reasoner"}))
        for name in ("codex", "gemini", "opencode"):
            cmd = harness.get(name).maker_cmd(settings, sid="s1", resume=False, alone=True, agents_json="{}", strict_mcp=False)
            self.assertIn("--model", cmd, name)
            self.assertEqual(cmd[cmd.index("--model") + 1], "deepseek-reasoner", name)
        with patch.dict(os.environ, JIG_HARNESS="command", JIG_HARNESS_CMD="my-agent"):
            env = harness.get("command").session_env({"ANTHROPIC_MODEL": "deepseek-reasoner"}, role="builder", sid="s1")
            self.assertEqual(env["JIG_MODEL"], "deepseek-reasoner")

        # Non-Claude harnesses must not inherit Claude's fallback ["opus", "sonnet", "haiku"] model list.
        gateway.OWN.clear()
        with patch.dict(os.environ, JIG_HARNESS="opencode"):
            models, _, _ = gateway.own_setup()
        self.assertEqual(models, [])

    def test_version_and_visual_assets(self):
        repo = ENTRY.parent
        pyproject = (repo / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn(f'version = "{__version__}"', pyproject)
        self.assertIn('dependencies = []', pyproject)
        self.assertIn('jig = "jig:main"', pyproject)
        for asset in ("web/index.html", "web/style.css", "web/app.js", "orders.csv"):
            self.assertIn(f'"{asset}"', pyproject)
        for wf in (".github/workflows/ci.yml", ".github/workflows/release.yml"):
            text = (repo / wf).read_text(encoding="utf-8")
            self.assertIn("ffmpeg", text, wf)
            self.assertIn("bubblewrap", text, wf)
        self.assertIn("<svg", (repo / "docs/assets/banner.svg").read_text(encoding="utf-8"))
        self.assertTrue((repo / "docs/assets/dashboard.png").read_bytes().startswith(b"\x89PNG"))
        self.assertIn(f"v{__version__}", (repo / "docs/assets/banner.svg").read_text(encoding="utf-8"))
        demo = (repo / "docs/assets/demo.gif").read_bytes()
        self.assertTrue(demo.startswith(b"GIF89a"))
        self.assertGreater(len(demo), 5000)
        for rel in ("README.md", "pyproject.toml", "jig.py", "docs/assets/banner.svg"):
            text = (repo / rel).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"coding agents?", text, re.I), f"narrow phrasing left in {rel}")

    def test_docs_links_and_reference_coverage(self):
        repo = ENTRY.parent
        link_re = re.compile(r"!?\[[^\]]*\]\(([^)#\s]+)")
        img_re = re.compile(r'src="([^"]+)"')
        md_files = [p for p in repo.rglob("*.md") if ".git" not in p.parts and "dist" not in p.parts]
        for path in md_files:
            text = path.read_text(encoding="utf-8")
            for rx in (link_re, img_re):
                for m in rx.finditer(text):
                    target = m.group(1)
                    if not target.startswith(("http://", "https://", "mailto:")):
                        self.assertTrue((path.parent / target).resolve().exists(),
                                        f"broken link {target!r} in {path.relative_to(repo)}")
        doc_cfg = (repo / "docs/configuration.md").read_text(encoding="utf-8")
        for key in config.DEFAULTS:
            self.assertIn(key, doc_cfg, f"config key {key!r} missing from docs/configuration.md")
        for names in config.ENV_MAP.values():
            for env_name in names:
                self.assertIn(env_name, doc_cfg, f"env var {env_name!r} missing from docs/configuration.md")
        all_docs = "\n".join(p.read_text(encoding="utf-8") for p in md_files)
        for flag in sorted(set(re.findall(r'add_argument\("(--[a-z-]+)"', (repo / "jig.py").read_text(encoding="utf-8")))):
            self.assertIn(flag, all_docs, f"CLI flag {flag!r} missing from docs")

    def test_open_source_hygiene_and_code_quality(self):
        """Enforce generic open-source hygiene without embedding any third-party denylist strings."""
        repo = ENTRY.parent
        private_ip = re.compile(r"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b")
        home_path = re.compile(r"(?:[A-Za-z]:\\Users\\|/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/)")
        secret_token = re.compile(r"\b(?:sk-ant-[A-Za-z0-9_-]{8,}|sk-proj-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")
        email_re = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
        maintainer_files = {"pyproject.toml", "SECURITY.md", "CODE_OF_CONDUCT.md", "PKG-INFO", "jig_loop.egg-info/PKG-INFO"}

        def allowed_domain(dom: str) -> bool:
            return dom in ("example.com", "example.org", "example.net") or dom.endswith((".example", ".invalid"))

        checked = 0
        for path in repo.rglob("*"):
            top = path.relative_to(repo).parts[0]
            if top.startswith(".") and top not in (".github", ".gitignore"):  # tool caches, not project files
                continue
            if not path.is_file() or "__pycache__" in path.parts or "dist" in path.parts or path.suffix in (".pyz", ".pyc", ".gif", ".png"):
                continue
            rel = path.relative_to(repo).as_posix()
            text = path.read_text(encoding="utf-8", errors="replace")
            checked += 1
            if rel != "tests/test_oss.py":
                self.assertIsNone(private_ip.search(text), f"RFC1918 private IP found in {rel}")
                self.assertIsNone(home_path.search(text), f"absolute user home path found in {rel}")
                self.assertIsNone(secret_token.search(text), f"credential-like token found in {rel}")
                for m in email_re.finditer(text):
                    dom = m.group(1).lower()
                    if rel in maintainer_files and m.group(0).lower() == "whpuzc@gmail.com":
                        continue
                    self.assertTrue(allowed_domain(dom), f"non-example email {m.group(0)!r} found in {rel}")
            if (path.suffix == ".py" and path.parent.name == "jiglib") or rel in ("jig.py", "build.py", "deploy.py"):
                tree = ast.parse(text, rel)
                imported, used = {}, set()
                for node in ast.walk(tree):
                    if isinstance(node, ast.ExceptHandler):
                        self.assertIsNotNone(node.type, f"bare except in {rel}:{node.lineno}")
                    elif isinstance(node, ast.Import):
                        for alias in node.names:
                            imported[alias.asname or alias.name.split(".")[0]] = node.lineno
                    elif isinstance(node, ast.ImportFrom):
                        for alias in node.names:
                            if alias.name != "*":
                                imported[alias.asname or alias.name] = node.lineno
                    elif isinstance(node, ast.Name):
                        used.add(node.id)
                unused = {k: ln for k, ln in imported.items() if k not in used and not k.startswith("_")}
                self.assertFalse(unused, f"unused imports in {rel}: {unused}")
        self.assertGreater(checked, 25)
