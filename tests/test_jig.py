"""Offline regression tests. Never use the operator's home, gateway or projects."""

import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

from jiglib import IDENTITY, JIG, checks, config, dashboard, evidence, gateway, harness, holds_jig, panel, project, runner, runtime, sessions, views


ENTRY = Path(__file__).resolve().parents[1] / "jig.py"


class IsolatedWish(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.use = stack.enter_context
        base = Path(self.use(tempfile.TemporaryDirectory())).resolve()
        self.root = base / "test project"
        self.j = self.root / ".jig"
        (self.j / "checks").mkdir(parents=True)
        self.home = base / ".jig"
        scratch = base / "scratch"
        scratch.mkdir()
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT") if k in os.environ}
        env.update(HOME=str(base), USERPROFILE=str(base), CLAUDE_CONFIG_DIR=str(base / "claude"), PYTHONUTF8="1",
                   JIG_HARNESS="claude", JIG_ADMIN="admin@example.invalid", JIG_DOMAIN="example.invalid",
                   JIG_WORKSPACE=str(base / "wishes"), TMP=str(scratch), TEMP=str(scratch), TMPDIR=str(scratch))
        self.use(patch.dict(os.environ, env, clear=True))
        dashboard.page_template.cache_clear()
        stack.callback(dashboard.page_template.cache_clear)
        self.use(patch.object(runtime, "HOME", self.home))
        self.use(patch.object(runtime, "MISSIONS", self.home / "missions"))
        self.use(patch.object(runtime, "OWNERS", self.home / "owners.json"))
        self.use(patch.object(gateway, "USERS", self.home / "users"))
        self.use(patch.object(dashboard, "UPLOADS", self.home / "uploads"))
        self.use(patch.object(gateway, "http", side_effect=AssertionError("unexpected gateway request")))
        self.use(patch.object(runner, "http", side_effect=AssertionError("unexpected notification")))
        self.use(patch.object(harness.ClaudeHarness, "binary", side_effect=AssertionError("unexpected model call")))
        self.use(patch.dict(runtime.STATE, clear=True))
        self.use(patch.dict(runtime.KEPT, clear=True))
        self.use(patch.dict(gateway.OWN, clear=True))
        self.use(patch.dict(views.WEB, sessions={}, tries={}, root=None, local_only=False, admin_view=False))
        self.use(redirect_stderr(StringIO()))

    def python(self, *args, code=0, cwd=None):
        result = subprocess.run([sys.executable, "-B", *map(str, args)], cwd=cwd or self.root,
                                capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result.stdout + result.stderr

    def cli(self, *args, entry=ENTRY, code=0, root=None):
        return self.python(entry, "--root", root or self.root, *args, code=code)


class JigTests(IsolatedWish):
    def test_one_runtime_and_one_application_entry(self):
        for module in (checks, config, dashboard, evidence, gateway, panel, runner, sessions, views):
            self.assertIs(module.runtime, runtime)
        self.assertIs(sessions.CAPACITY, gateway.CAPACITY)
        self.assertIs(panel.CAPACITY, gateway.CAPACITY)
        self.assertIs(views.WEB, dashboard.WEB)
        self.assertIs(views.CACHE_LOCK, dashboard.CACHE_LOCK)
        self.assertEqual(JIG, ENTRY)
        for path in (ENTRY.parent.parent, ENTRY.parent, ENTRY.parent / "jiglib", ENTRY.parent / "jiglib/web"):
            self.assertTrue(holds_jig(path))
        self.assertFalse(holds_jig(self.root))

    def test_help_with_redirected_output(self):
        import jig

        output = StringIO()
        with patch.object(sys, "argv", ["jig.py", "--help"]), redirect_stdout(output), self.assertRaises(SystemExit) as exit_:
            jig.main()
        self.assertEqual(exit_.exception.code, 0)
        self.assertIn("--max-sessions", output.getvalue())

    def test_cli_new_resume_and_session_guard(self):
        self.assertIn("--max-sessions", self.cli("--help"))
        runtime.write(self.root / "wish.txt", "\ufeff整理报告")
        self.cli("--max-sessions", "0", "--kind", "research", "@wish.txt", code=1)
        self.assertEqual(runtime.read(self.j / "goal.md"), "整理报告")
        self.assertEqual(project.requested_kind(self.root), "research")
        record = runtime.goal_queue(self.root).with_suffix(".origin")
        before = record.read_bytes()
        runtime.write(self.root / "new.txt", "later")
        self.cli("--max-sessions", "0", code=1)
        self.assertEqual(record.read_bytes(), before)
        with patch.dict(os.environ, JIG_SESSION=str(self.root)):
            self.assertIn(ENTRY.as_posix(), self.cli("--max-sessions", "0", code=1))

    def test_legacy_completion_then_interrupted_revision(self):
        runtime.write(self.j / "goal.md", "Original wish")
        runtime.say(self.root, "goal met: historical result")
        self.assertEqual(views.web_summary(self.root)["status"], "met")
        self.assertIn("wish fulfilled", self.cli("--max-sessions", "0"))
        applying = runtime.goal_queue(self.root).with_suffix(".applying")
        runtime.private(applying, "New wish")
        self.assertEqual(views.web_summary(self.root)["status"], "stopped")
        self.cli("--max-sessions", "0", code=1)
        self.assertEqual(runtime.read(self.j / "goal.md"), "New wish")
        self.assertFalse(applying.exists())
        self.assertEqual(views.web_summary(self.root)["accepted"], 0)

    def test_partial_source_installation_explains_what_to_copy(self):
        entry = self.root / "jig.py"
        entry.write_bytes(ENTRY.read_bytes())
        message = self.python("-S", entry, "--help", code=1)
        self.assertIn("jiglib/", message)
        self.assertIn("jig.pyz", message)

    def test_single_file_distribution(self):
        self.python(ENTRY.with_name("build.py"), cwd=self.root.parent)
        app = self.root.parent / "dist/jig.pyz"
        with zipfile.ZipFile(app) as archive:
            self.assertEqual(archive.read("__main__.py"), ENTRY.read_bytes())
            for name in archive.namelist():
                self.assertRegex(name, r"^(__main__\.py|jiglib/\w+\.py|jiglib/web/(index\.html|style\.css|app\.js)"
                                       r"|jiglib/demo/(__init__\.py|revenue\.py|orders\.csv))$")
        self.assertEqual(self.cli("--help", entry=app), self.cli("--help"))
        self.assertIn("holds jig.pyz", self.cli("--max-sessions", "0", "wish", entry=app, root=app.parent, code=1))
        self.cli("--max-sessions", "0", "Write a report", entry=app, code=1)
        record = runtime.goal_queue(self.root).with_suffix(".origin")
        before = record.read_bytes()
        runtime.write(self.j / "checks/probe.py", "from pathlib import Path\nassert Path('.jig/goal.md').is_file()")
        self.assertIn("pass  probe", self.cli("--check", entry=app))
        self.assertIn("no checks", self.cli("--check", "missing", entry=app, code=1))
        self.cli("--max-sessions", "0", code=1)
        self.assertEqual(record.read_bytes(), before)
        with patch.dict(os.environ, JIG_SESSION=str(self.root)):
            self.assertIn(app.as_posix(), self.cli(entry=app, code=1))

    def test_installed_runner_and_dashboard(self):
        archive = self.root.parent / "release files" / "wish.pyz"
        self.python(ENTRY.with_name("build.py"), archive)
        probe = dedent('''
            import hashlib, runpy, sys, webbrowser
            from pathlib import Path
            from unittest.mock import patch
            from jiglib import JIG, holds_jig, runner, sessions
            entry, root = Path(sys.argv.pop(1)), Path.cwd().resolve()
            assert JIG == entry and holds_jig(entry.parent) and not holds_jig(root)
            assert not {"jiglib.dashboard", "jiglib.views"}.intersection(sys.modules)
            brief = sessions.session_brief(root, "goal", "", {"ok": (True, "")}, False)
            assert f'"{entry.as_posix()}" --root "{root.as_posix()}" --check' in brief
            from jiglib import dashboard
            with patch.object(dashboard, "web_launch", return_value=None) as launch:
                dashboard.web_start(root)
                launch.assert_called_once_with(root, [sys.executable, str(entry), "--root", str(root)])
            print(hashlib.sha256(dashboard.page("fixed").encode()).hexdigest())
            with patch.object(webbrowser, "open"), patch.object(dashboard, "Server") as server:
                server.return_value.server_address = ("127.0.0.1", 8765)
                runpy.run_path(str(entry), run_name="__main__")
        ''')
        for entry, path in ((ENTRY, ENTRY.parent), (archive, archive)):
            with self.subTest(entry=entry), patch.dict(os.environ, PYTHONPATH=str(path)):
                output = self.python("-S", "-c", probe, entry, "--web")
                self.assertIn(hashlib.sha256(dashboard.page("fixed").encode()).hexdigest(), output)
                self.assertIn("jig dashboard:", output)

    def test_lock_prevents_second_runner(self):
        with runtime.lock(self.root):
            self.assertTrue(runtime.running(self.root))
            self.assertIn("already running", self.cli("--max-sessions", "0", "duplicate", code=1))
            self.assertFalse((self.j / "goal.md").exists())
        self.assertFalse(runtime.running(self.root))

    def test_check_filter_and_protected_records(self):
        runtime.write(self.j / "notes.md", "unchanged")
        runtime.write(self.j / "checks/ok.py", "assert 1 + 1 == 2")
        runtime.write(self.j / "checks/edit.py", "from pathlib import Path\nPath('.jig/notes.md').write_text('changed')")
        self.assertEqual(self.cli("--check", "ok").strip(), "pass  ok")
        self.assertIn("FAIL  _integrity", self.cli("--check", code=1))
        self.assertEqual(runtime.read(self.j / "notes.md"), "unchanged")
        self.assertIn("no checks", self.cli("--check", "absent", code=1))

    def test_judge_requires_agreement_and_caches_by_content(self):
        rule = self.j / "checks/count.md"
        runtime.write(rule, "files: report.md\nThe report must give the corrected count.")
        runtime.write(self.root / "report.md", "23")
        votes = [(0, json.dumps({"type": "result", "result": vote})) for vote in ("PASS", "FAIL", "PASS", "FAIL", "FAIL")]
        self.use(patch.object(harness.ClaudeHarness, "binary", return_value="offline-model"))
        calls = self.use(patch.object(checks, "run", side_effect=votes))
        self.assertTrue(checks.judge(self.root, rule)[0])
        self.assertEqual(calls.call_count, 3)
        self.assertTrue(checks.judge(self.root, rule)[0])
        self.assertEqual(calls.call_count, 3)
        runtime.write(self.root / "report.md", "92")
        self.assertIs(checks.judge(self.root, rule)[0], False)
        self.assertEqual(calls.call_count, 5)

    def test_handoff_includes_bundle_siblings_not_logs(self):
        runtime.write(self.j / "kind", "auto")
        doc = dict(kind="mixed", outcome="site", deliverables=["dist/index.html"], requirements=["usable site"])
        runtime.write(self.j / "brief.json", json.dumps(doc))
        runtime.write(self.root / "dist/index.html", "home")
        runtime.write(self.root / "dist/style.css", "a{}")
        stamp = project.proof_stamp(self.root)
        runtime.write(self.j / "log.md", "more history")
        self.assertEqual(project.proof_stamp(self.root), stamp)
        runtime.write(self.root / "dist/style.css", "b{}")
        self.assertNotEqual(project.proof_stamp(self.root), stamp)
        runtime.write(self.j / "state.json", "{}")
        with views.web_zip(self.root) as stream, zipfile.ZipFile(stream) as archive:
            self.assertEqual(archive.read(f"{self.root.name}/dist/style.css"), b"b{}")
            self.assertIn(f"{self.root.name}/JIG-REPORT.md", archive.namelist())
            self.assertIn(b"/path/to/jig.pyz --check", archive.read(f"{self.root.name}/JIG-REPORT.md"))
            self.assertNotIn(f"{self.root.name}/.jig/state.json", archive.namelist())

    def test_source_locators_and_whole_numbers(self):
        text = 'audit.txt L7 "23 of 100"; counts.csv L2 "delayed,23"'
        self.assertEqual(list(evidence.citations(text, ["audit.txt", "counts.csv"], set())),
                         [("audit.txt", "23 of 100"), ("counts.csv", "delayed,23")])
        for bad in ("123 of 100", "23 of 1000", "23 of 100%", "−23 of 100"):
            self.assertFalse(evidence.excerpt_in(bad, "23 of 100"))

    def test_scene_requires_three_distinct_views_and_current_bytes(self):
        asset, folder = self.root / "part.obj", self.root / "views"
        runtime.write(asset, "v 0 0 0")
        doc = dict(file=asset.name, sha256=hashlib.sha256(asset.read_bytes()).hexdigest(), extent=[1, 2, 0], elements=1)
        runtime.write(folder / "part.json", json.dumps(doc))

        def measure():
            return checks.scene_measurements(self.root, folder, [asset.name], "inspect.py")

        def draw(i, value):
            (folder / f"part.{i}.rgb").write_bytes(bytes([value, 0, 0, 0, 0, 0]) * 2048)

        draw(1, 40)
        draw(2, 80)
        draw(3, 80)
        self.assertFalse(measure())
        draw(3, 120)
        self.assertIn(asset.name, measure())
        runtime.write(asset, "v 1 2 3")
        self.assertFalse(measure())

    def test_trial_needs_approval_and_respects_no_delegation(self):
        doc = dict(kind="code", outcome="sum", deliverables=["sum.py"], requirements=["adds"],
                   trial={"file": "sum.py", "checks": ["add.py"]})
        runtime.write(self.j / "brief.json", json.dumps(doc))
        runtime.write(self.j / "checks/add.py", "assert False")
        self.use(patch.dict(gateway.CAPACITY, width=2))

        def eligible():
            scope = project.scope_id(self.root, project.delivery_brief(self.root)[0])
            course = {"aligned": scope, "suite": project.check_versions(self.root)}
            return sessions.trial_spec(self.root, {"scope": scope, "course": course}, {"add": (False, "")})

        runtime.write(self.j / "goal.md", "Add two numbers.")
        self.assertEqual(eligible(), ("sum.py", {"add.py": False}))
        runtime.write(self.j / "goal.md", "No subagents. Add two numbers.")
        self.assertIsNone(eligible())

    def emit_read(self, on_line, name):
        call = dict(type="tool_use", id=name, name="Read", input={"file_path": name})
        reply = dict(type="tool_result", tool_use_id=name, content=runtime.read(self.root / name))
        for role, part in (("assistant", call), ("user", reply)):
            on_line(json.dumps({"type": role, "message": {"id": name, "content": [part]}}))

    def test_panel_retries_only_the_missing_inspection(self):
        runtime.write(self.root / "report.md", "23 delays")
        runtime.write(self.root / "raw.txt", "23 of 100 delayed")
        roles = []

        def inspect(cmd, cwd, timeout, stdin, env, on_line):
            self.assertEqual(cwd, self.root)
            self.assertEqual(env["JIG_SESSION"], self.root.as_posix())
            self.assertEqual(timeout, checks.JUDGE_TIMEOUT)
            self.assertEqual(cmd[cmd.index("--tools") + 1], "Read,Glob,Grep")
            roles.extend(re.findall(r"^Specialty: (\w+)", stdin, re.M))
            self.emit_read(on_line, "report.md")
            if "No successful Read result for: raw.txt" in stdin:
                self.emit_read(on_line, "raw.txt")
            on_line(json.dumps({"type": "result", "result": "Read report.md => count is 23\nCLEAR"}))
            return 0, ""

        self.use(patch.object(harness.ClaudeHarness, "binary", return_value="offline-model"))
        self.use(patch.object(panel, "run", inspect))
        self.use(patch.object(panel, "retry_delay", side_effect=AssertionError("unexpected backoff")))
        self.use(patch.dict(gateway.CAPACITY, width=2))
        review = panel.Panel(self.root, "audit", "", {})
        self.assertTrue(review.ask({"domain": ("report.md", "Verify the count", "raw.txt"),
                                    "handoff": ("report.md", "Verify the report")}))
        self.assertCountEqual(roles, ["domain", "domain", "handoff"])
        self.assertEqual(review.reports["domain"]["also"], ["raw.txt"])

    def test_fresh_reviews_and_live_inventory(self):
        runtime.write(self.j / "kind", "research")
        runtime.write(self.j / ".gitignore", "*\n")
        runtime.KEPT["lock"] = self.use(runtime.lock(self.root))
        runtime.write(self.root / "raw.txt", "Corrected: 23 of 100 delayed.")
        runtime.write(self.root / "report.md", "92")
        runner.begin_goal(self.root, "No subagents. Report the corrected count.")
        doc = dict(kind="research", outcome="count", deliverables=["report.md"], requirements=["count"], source_files=["raw.txt"])
        calls, ids = [], set()

        def respond(cmd, cwd, timeout, *, stdin, env, on_line=None):
            self.assertEqual(cwd, self.root)
            self.assertEqual(env["JIG_SESSION"], self.root.as_posix())
            self.assertEqual(timeout, runtime.SESSION_TIMEOUT)
            self.assertEqual(cmd[0], "offline-model")
            self.assertIn("--disallowedTools", cmd)
            ids.add(cmd[cmd.index("--session-id") + 1])
            stage = runtime.STATE["doing"]
            calls.append(stage)
            if stage == "reviewer (start)":
                runtime.write(self.j / "brief.json", json.dumps(doc))
                runtime.write(self.j / "notes.md", "## Plan\n- [ ] R1 count.py")
                runtime.write(self.j / "checks/count.py", "from pathlib import Path\nassert Path('report.md').read_text() == '23'")
            elif stage == "builder":
                self.assertIn(ENTRY.as_posix(), stdin)
                runtime.write(self.root / "report.md", "23")
                runtime.write(self.j / "notes.md", "## Plan\n- [x] R1 count.py")
            result = json.dumps({"type": "result", "result": "DONE"})
            if on_line:
                self.assertEqual(stage, "reviewer (accept)")
                self.emit_read(on_line, "raw.txt")
                runtime.write(self.j / "verdict.md", '- [x] R1: raw.txt "23 of 100" => report gives 23 delays\nVERDICT: MET')
                on_line(result)
                return 0, ""
            return 0, result

        self.use(patch.object(harness.ClaudeHarness, "binary", return_value="offline-model"))
        self.use(patch.object(sessions, "gateway", return_value=("offline", {})))
        self.use(patch.object(sessions, "run", respond))
        self.use(patch.object(runtime, "sessions_left", 7))
        try:
            done, results = runner.loop(self.root)
        finally:
            sessions.forget_baseline()
            if saved := runtime.KEPT.get("files"):
                saved.close()
        self.assertTrue(done, results)
        self.assertEqual(runtime.sessions_left, 0)
        self.assertEqual(calls, ["reviewer (start)", "builder", "reviewer (audit)", "reviewer (slice)"] + ["reviewer (accept)"] * 3)
        self.assertEqual(len(ids), 7)
        self.assertTrue(evidence.current_result(self.root, runtime.STATE))
        self.assertEqual(views.web_verification(doc, runtime.STATE, True)["matched"], {"R1": "Read"})
        stored = views.web_now(self.root)
        self.assertTrue(evidence.current_result(self.root, stored))
        checkpoint = stored["checkpoint"]
        checkpoint["witnesses"][1].pop("observations")
        checkpoint["witness_id"] = evidence.witness_id(checkpoint["witnesses"])
        self.assertFalse(evidence.current_result(self.root, stored))
        record = runtime.goal_queue(self.root).with_suffix(".origin")
        original = record.read_bytes()
        record.unlink()
        self.assertFalse(evidence.current_result(self.root, runtime.STATE))
        self.assertIn("FAIL  _inventory", self.cli("--check", code=1))
        record.write_bytes(original)
        self.assertTrue(evidence.current_result(self.root, runtime.STATE))

    def test_restart_during_acceptance_keeps_the_counted_reviews(self):
        runtime.write(self.j / "kind", "research")
        runtime.write(self.j / ".gitignore", "*\n")
        runtime.KEPT["lock"] = self.use(runtime.lock(self.root))
        runtime.write(self.root / "raw.txt", "Corrected: 23 of 100 delayed.")
        runtime.write(self.root / "report.md", "23")
        runner.begin_goal(self.root, "No subagents. Report the corrected count.")
        doc = dict(kind="research", outcome="count", deliverables=["report.md"], requirements=["count"], source_files=["raw.txt"])
        accepts = []

        def respond(cmd, cwd, timeout, *, stdin, env, on_line=None):
            if runtime.STATE["doing"] == "reviewer (start)":
                runtime.write(self.j / "brief.json", json.dumps(doc))
                runtime.write(self.j / "notes.md", "## Plan\n- [x] R1 count.py")
                runtime.write(self.j / "checks/count.py", "from pathlib import Path\nassert Path('report.md').read_text() == '23'")
            result = json.dumps({"type": "result", "result": "DONE"})
            if not on_line:
                return 0, result
            accepts.append(1)
            if len(accepts) == 3:
                raise KeyboardInterrupt("SIGTERM")
            self.emit_read(on_line, "raw.txt")
            runtime.write(self.j / "verdict.md", '- [x] R1: raw.txt "23 of 100" => report gives 23 delays\nVERDICT: MET')
            on_line(result)
            return 0, ""

        self.use(patch.object(harness.ClaudeHarness, "binary", return_value="offline-model"))
        self.use(patch.object(sessions, "gateway", return_value=("offline", {})))
        self.use(patch.object(sessions, "run", respond))
        self.use(patch.object(runtime, "sessions_left", 20))
        try:
            with self.assertRaises(KeyboardInterrupt):
                runner.loop(self.root)
            self.assertFalse((self.j / "verdict.md").exists())
            saved = runtime.load(self.j / "state.json", {})
            runtime.STATE.clear()
            runtime.STATE.update(saved)
            done, results = runner.loop(self.root)
        finally:
            sessions.forget_baseline()
            if files := runtime.KEPT.get("files"):
                files.close()
        self.assertTrue(done, results)
        self.assertEqual(len(accepts), 4)

    def test_dashboard_launch_uses_entry_and_private_goal(self):
        def launch(root, cmd):
            self.assertEqual(cmd[:-1], [sys.executable, str(ENTRY), "--root", str(root), "--kind", "3d"])
            self.assertEqual(runtime.read(Path(cmd[-1].removeprefix("@"))), "Deliver the scene")

        with patch.object(dashboard, "web_launch", launch):
            self.assertIsNone(dashboard.web_start(self.root, "Deliver the scene", "3d"))
        self.assertFalse(list((self.home / "run").glob("*.goal")))

    def test_missing_assets_stop_before_listening(self):
        with patch.object(dashboard, "files", return_value=self.root), patch.object(dashboard, "Server") as server:
            with self.assertRaisesRegex(SystemExit, "incomplete installation.*jiglib/web"):
                dashboard.web(None, 0, "127.0.0.1")
            server.assert_not_called()

    def test_local_dashboard_nonce_and_disabled_admin(self):
        host = "127.0.0.1"
        server = self.use(dashboard.Server((host, 0), dashboard.Web))
        port = server.server_port
        self.use(patch.object(dashboard.Web, "hosts", {f"{host}:{port}"}))
        worker = threading.Thread(target=server.serve_forever, args=(0.05,))
        worker.start()
        try:
            nonces = set()
            for _ in range(2):
                conn = http.client.HTTPConnection(host, port, timeout=5)
                conn.request("GET", "/")
                page = conn.getresponse()
                self.assertEqual(page.status, 200)
                self.assertEqual(page.getheader("X-Jig-Version"), IDENTITY)
                html = page.read().decode()
                scripts = re.findall(r'<script nonce="([\w-]+)">', html)
                self.assertEqual(len(scripts), 1)
                nonce = scripts[0]
                self.assertIn(f"'nonce-{nonce}'", page.getheader("Content-Security-Policy") or "")
                nonces.add(nonce)
                self.assertNotRegex(html, r"__[A-Z]+__")
                self.assertIn("Make a wish", html)
                self.assertIn("function renderBrief(", html)
                self.assertIn("@media", html)
                conn.close()
            self.assertEqual(len(nonces), 2)
            conn = http.client.HTTPConnection(host, port, timeout=5)
            conn.request("GET", "/api/state")
            response = conn.getresponse()
            self.assertEqual(response.status, 401)
            self.assertEqual(json.load(response)["error"], "sign in")
            conn.request("POST", "/api/login", json.dumps({"email": "admin"}), {"Content-Type": "application/json"})
            self.assertEqual(json.load(conn.getresponse())["error"], "administrator sign-in is disabled")
            conn.close()
        finally:
            server.shutdown()
            worker.join()
