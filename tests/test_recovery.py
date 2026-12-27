"""Offline controller regressions: don't buy another decision without new evidence."""

import argparse
import hashlib
import json
import os
import signal
import subprocess
import threading
import time
import unittest
import zipfile
from unittest.mock import patch

from jiglib import checks, dashboard, evidence, gateway, harness, project, runner, runtime, sessions
from test_jig import IsolatedWish


class RecoveryTests(IsolatedWish):
    def setUp(self):
        super().setUp()
        self.use(patch.object(runtime, "sessions_left", 4))
        runtime.KEPT["lock"] = self.use(runtime.lock(self.root))
        runtime.write(self.j / ".gitignore", "*\n")
        runtime.write(self.root / "input.txt", "44 records")
        runner.begin_goal(self.root, "Report the number of records.")
        doc = dict(kind="code", outcome="count", deliverables=["report.txt"], requirements=["number of records"],
                   preserve_files=["input.txt"])
        runtime.write(self.j / "brief.json", json.dumps(doc))
        runtime.write(self.j / "notes.md", "## Plan\n- [ ] R1 check the total")
        runtime.write(self.j / "checks/count.py", "from pathlib import Path\nassert Path('report.txt').read_text() == '44'")
        runtime.write(self.root / "report.txt", "44")
        self.addCleanup(self.close_snapshots)

    @staticmethod
    def close_snapshots():
        sessions.forget_baseline()
        if snapshot := runtime.KEPT.pop("files", None):
            snapshot.close()

    def test_rejected_unchanged_plan_needs_new_evidence_even_after_restart(self):
        def reject(root, phase, progress, *args, **kwargs):
            self.assertEqual(phase, "plan")
            progress["course"]["open"] = {"plan": [dict(status="REVIEW", file=".jig/brief.json", also=[],
                                                       finding="Read R1 => the source of the count is unspecified")]}
            return "REVIEW", "Resolve the objection about R1", {}

        experts = self.use(patch.object(runner, "consult_panel", side_effect=reject))
        self.use(patch.object(runner, "review", return_value=(True, "offline")))
        delay = self.use(patch.object(runner, "retry_delay"))
        suite = self.use(patch.object(runner, "check_round", side_effect=AssertionError("rejected checks must not run")))
        for allowance in (1, 2):
            runtime.sessions_left = allowance
            self.assertFalse(runner.loop(self.root)[0])
            saved = runtime.load(self.j / "state.json", {})
            self.assertTrue(saved["checkpoint"]["course"]["open"]["plan"])
            runtime.STATE.clear()
            runtime.STATE.update(saved)
        self.assertEqual(experts.call_count, 1)
        delay.assert_called_once_with(self.root, 60)
        self.assertIn("unchanged", runtime.STATE["feedback"].lower())
        runtime.write(self.j / "notes.md", "## Plan\n- [ ] R1 check the total against input.txt, reject 43")
        runtime.sessions_left = 1
        self.assertFalse(runner.loop(self.root)[0])
        self.assertEqual(experts.call_count, 2)
        suite.assert_not_called()

    def test_never_recorded_original_waits_for_user_not_new_reviews(self):
        runtime.STATE["checkpoint"]["course"].pop("origin")
        record = runtime.goal_queue(self.root).with_suffix(".origin")
        before = record.read_bytes()

        def revise(root, seconds):
            self.assertEqual(seconds, 60)
            self.assertIn("original", runtime.STATE["doing"])
            self.assertIsNone(runtime.STATE["checks"]["_preserved"][0])
            runtime.private(runtime.goal_queue(root), "A different request")

        delay = self.use(patch.object(checks, "retry_delay", side_effect=revise))
        reviewer = self.use(patch.object(runner, "review", return_value=(True, "offline")))
        self.use(patch.object(runner, "consult_panel", return_value=("WAIT", "offline", {})))
        self.assertFalse(runner.loop(self.root)[0])
        delay.assert_called_once()
        reviewer.assert_not_called()
        self.assertEqual(runtime.sessions_left, 4)
        self.assertEqual(record.read_bytes(), before)

    def test_repeatedly_revised_plan_builds_but_objections_bind_acceptance(self):
        rounds = []

        def revise(root, why, accepted, res):
            rounds.append(why)
            runtime.write(root / ".jig/notes.md", f"## Plan\n- [ ] R1 check the total, revision {len(rounds)}")
            return True, "offline"

        def reject(root, phase, progress, *args, **kwargs):
            finding = f"Read R1 => objection {len(rounds)}"
            progress["course"]["open"] = {"plan": [dict(status="REVIEW", file=".jig/brief.json", also=[], finding=finding)]}
            return "REVIEW", finding, {}

        self.use(patch.object(runner, "review", side_effect=revise))
        self.use(patch.object(runner, "consult_panel", side_effect=reject))
        self.use(patch.object(runner, "retry_delay"))
        runtime.sessions_left = runner.STALL
        self.assertFalse(runner.loop(self.root)[0])
        checkpoint = runtime.load(self.j / "state.json", {})["checkpoint"]
        course = checkpoint["course"]
        self.assertEqual(len(rounds), runner.STALL)
        self.assertTrue(project.approved_plan(self.root, checkpoint))
        self.assertEqual([r["finding"] for r in course["open"]["accept"]], [f"Read R1 => objection {runner.STALL}"])
        self.assertNotIn("plan", course["open"])
        self.assertIn("building now", runtime.read(self.j / "log.md"))
        self.assertFalse(evidence.witnessed(self.root, {**checkpoint, "accepted": 1, "witnesses": [{}]}))

    def test_service_restart_resumes_only_recent_service_stops(self):
        now = time.time()
        stamp = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
        cases = {"restarted": [f"{stamp(now - 60)} stopped by SIGTERM", f"{stamp(now - 50)} sent notification"],
                 "user stop": [f"{stamp(now - 60)} stopped by SIGTERM", f"{stamp(now - 59)} cancelled from the dashboard by a@example.invalid"],
                 "old": [f"{stamp(now - 3 * 86400)} stopped by SIGTERM"],
                 "terminal": [f"{stamp(now - 60)} stopped by Ctrl+C"]}
        for name, lines in cases.items():
            root = self.root.parent / name
            runtime.write(root / ".jig/goal.md", name)
            runtime.write(root / ".jig/log.md", "\n".join(lines) + "\n")
            runtime.register(root)
        started = self.use(patch.object(dashboard, "web_start", return_value=None))
        self.assertEqual([r.name for r in dashboard.resume_interrupted()], ["restarted"])
        started.assert_called_once_with(self.root.parent / "restarted")

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_repeated_service_signal_still_records_the_stop(self):
        import jig

        for name in ("SIGTERM", "SIGHUP"):
            self.addCleanup(signal.signal, getattr(signal, name), signal.getsignal(getattr(signal, name)))
        runtime.KEPT.pop("lock").close()
        real_show = jig.show

        def show(root, **fields):
            if fields.get("doing") == "stopped":
                os.kill(os.getpid(), signal.SIGTERM)
            real_show(root, **fields)

        def loop(root):
            self.assertTrue(runtime.running(root))
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)

        self.use(patch.object(runner, "loop", side_effect=loop))
        self.use(patch.object(jig, "show", side_effect=show))
        code = jig.run_wish(self.root, argparse.Namespace(goal=[], kind=None, max_sessions=1))
        self.assertEqual(code, 130)
        self.assertFalse(runtime.running(self.root))
        self.assertTrue(runtime.read(self.j / "log.md").endswith("stopped by SIGTERM"))
        self.assertEqual(runtime.load(self.j / "state.json", {})["doing"], "stopped")

    def test_changed_check_requires_a_new_readable_revision(self):
        doc, _ = project.delivery_brief(self.root)
        course = {"brief": doc, "suite": project.check_versions(self.root), "revision": ""}
        runtime.write(self.j / "checks/count.py", "from pathlib import Path\nassert Path('report.txt').read_text().strip() == '44'")
        versions = project.check_versions(self.root)

        def issue():
            revision = project.record_line(self.root, "Revision|修订")
            return revision, runner.proposal_issue(self.root, {"course": course, "scope": ""}, doc, versions, revision, False, "audit") or ""

        revision, message = issue()
        self.assertIn("no Revision line found", message)
        self.assertIn("`Revision: <", message)
        self.assertIn("checks/count.py", message)
        runtime.write(self.j / "notes.md", "## Plan\n- [ ] R1 check the total\n\n## Revisions\n"
                      "- **Revision:** count.py rejected a trailing newline the user never forbade (R1) => strip whitespace; still rejects 43")
        revision, message = issue()
        self.assertTrue(revision.startswith("count.py rejected"))
        self.assertNotIn("Approved obligations", message)
        course["revision"] = revision
        self.assertIn("already approved", issue()[1])

    def test_new_revision_counts_anywhere_and_with_a_label_note(self):
        old = "count.py compared stale text for R1 => compares the recomputed total"
        notes = (f"## Plan\n- [ ] R1 check the total\n\nRevision: {old}\n"
                 "Revision (dispute, R1 rounding): count.py rejected 44.0 written by the user's format => accept 44 or 44.0; still rejects 43\n"
                 "## Later notes\nRevision: older text approved earlier => kept\n")
        runtime.write(self.j / "notes.md", notes)
        approved = {"revision": old, "revisions": [old, "older text approved earlier => kept"]}
        self.assertTrue(project.fresh_revision(self.root, approved).startswith("count.py rejected 44.0"))
        self.assertEqual(project.fresh_revision(self.root, {"revision": old}), "older text approved earlier => kept")
        approved["revisions"].append(project.fresh_revision(self.root, approved))
        self.assertIn(project.fresh_revision(self.root, approved), approved["revisions"])

    def test_unmatched_quote_is_named_for_the_reviewer(self):
        doc = {**json.loads(runtime.read(self.j / "brief.json")), "verify": {"R1": "run"}}
        seen = evidence.Observations(self.root, doc)
        seen.consume(json.dumps({"type": "assistant", "message": {"content": [dict(type="tool_use", id="b", name="Bash", input={"command": "python3 .jig/checks/count.py"})]}}))
        seen.consume(json.dumps({"type": "user", "message": {"content": [dict(type="tool_result", tool_use_id="b", content="PASS R1: total 44 records")]}}))
        both = '- [x] R1: ran count.py => "PASS R1: total 44 records"; ffprobe says "video"\nVERDICT: MET'
        self.assertNotIn("R1", seen.match(both))
        self.assertEqual(seen.unmatched["R1"], "video")
        self.assertIn("R1", seen.match('- [x] R1: ran count.py => "PASS R1: total 44 records"\nVERDICT: MET'))
        self.assertEqual(seen.unmatched, {})

    def test_verdict_issue_names_the_exact_defect(self):
        reqs = ["count", "format"]
        good = "- [x] R1: ran count.py => printed 44\n"
        cases = {"- [ ] R2: ran fmt.py => ok header\n": "unchecked",
                 "- [x] R2: ran fmt.py and saw the header line\n": "separator",
                 "- [x] R2: ran count.py => printed 44\n": "word for word",
                 "- [x] R2: checked => verified\n": "assurance"}
        for row, word in cases.items():
            with self.subTest(word=word):
                self.assertIn(word, evidence.verdict_issue(good + row + "VERDICT: MET", reqs))
        self.assertIn("found 3", evidence.verdict_issue(good + "note\n- [x] R2: ran fmt.py => header\nVERDICT: MET", reqs))
        self.assertEqual(evidence.verdict_issue(good + "- [x] R2: ran fmt.py => printed the header\nVERDICT: MET", reqs), "")

    def test_malformed_positive_verdict_is_fixed_in_the_same_session(self):
        doc = json.loads(runtime.read(self.j / "brief.json"))
        runtime.write(self.j / "brief.json", json.dumps({**doc, "verify": {"R1": "run"}}))
        self.use(patch.object(harness.ClaudeHarness, "binary", return_value="offline"))
        self.use(patch.object(sessions, "gateway", return_value=("offline", {})))
        self.use(patch.object(sessions, "transcripts", return_value=[]))
        prompts, commands = [], []

        def respond(cmd, cwd, timeout, *, stdin, env, on_line=None):
            prompts.append(stdin)
            commands.append(cmd)
            if len(prompts) == 1:
                runtime.write(self.j / "verdict.md", "- [x] R1: ran count.py => \"OK 44\"\n- [x] R1: again => same\nVERDICT: MET")
            on_line(json.dumps({"type": "result", "result": "DONE"}))
            return 0, ""

        self.use(patch.object(sessions, "run", respond))
        sessions.session(self.root, "reviewer (accept)", "", {"count": (True, "")})
        self.assertGreaterEqual(len(prompts), 2)
        self.assertIn("is not valid yet", prompts[1])
        self.assertIn("--resume", commands[1])

    def test_too_short_quote_is_explained_not_called_unsourced(self):
        doc = json.loads(runtime.read(self.j / "brief.json"))
        runtime.write(self.j / "brief.json", json.dumps({**doc, "verify": {"R1": "run"}}))
        self.use(patch.object(harness.ClaudeHarness, "binary", return_value="offline"))
        self.use(patch.object(sessions, "gateway", return_value=("offline", {})))
        self.use(patch.object(sessions, "transcripts", return_value=[]))
        prompts = []

        def respond(cmd, cwd, timeout, *, stdin, env, on_line=None):
            prompts.append(stdin)
            if len(prompts) == 1:
                on_line(json.dumps({"type": "assistant", "message": {"content": [dict(type="tool_use", id="b", name="Bash", input={"command": "python3 .jig/checks/count.py"})]}}))
                on_line(json.dumps({"type": "user", "message": {"content": [dict(type="tool_result", tool_use_id="b", content="total 44 records")]}}))
                runtime.write(self.j / "verdict.md", '- [x] R1: ran count.py => printed "44"\nVERDICT: MET')
            on_line(json.dumps({"type": "result", "result": "DONE"}))
            return 0, ""

        self.use(patch.object(sessions, "run", respond))
        sessions.session(self.root, "reviewer (accept)", "", {"count": (True, "")})
        self.assertIn('"44" cannot be checked as a quote', prompts[1])
        self.assertNotIn("is not in any", prompts[1])

    def test_waiting_for_judge_reuses_python_only_on_same_handoff(self):
        runtime.write(self.j / "checks/text.md", "files: report.txt\nGive the count")
        run = self.use(patch.object(checks, "run", return_value=(0, "")))
        judge = self.use(patch.object(checks, "judge", side_effect=[(None, gateway.BUDGET), (None, "busy"), (True, "")]))

        def delay(root, seconds):
            if seconds == 120:
                runtime.write(root / "report.txt", "45")

        self.use(patch.object(checks, "retry_delay", side_effect=delay))
        result = checks.check_round(self.root)
        self.assertTrue(all(ok for ok, _ in result.values()))
        self.assertEqual(judge.call_count, 3)
        self.assertEqual(run.call_count, 2)
        self.assertIsNone(runtime.STATE["checking"])

    def test_bad_positive_verdict_retries_proof_without_counting_it(self):
        runtime.write(self.j / "notes.md", "## Plan\n- [x] R1 verified count")
        runtime.write(self.j / "verdict.md", "- [x] R1: verified\nVERDICT: MET")
        doc, _ = project.delivery_brief(self.root)
        progress = runner.progress_for(project.scope_id(self.root, doc), runtime.STATE["checkpoint"])
        progress.update(next="accept", stamp=project.proof_stamp(self.root))
        self.use(patch.object(runner, "review", return_value=(True, "offline")))
        result, _, reason = runner.review_round(self.root, progress, {"count": (True, "")}, "accept")
        self.assertIn("R1", reason)
        self.assertEqual((result["next"], result["accepted"], result["stamp"]), ("accept", 0, progress["stamp"]))
        self.assertFalse(evidence.current_result(self.root, {"checkpoint": result}, final=False))
        self.assertFalse((self.j / "verdict.md").exists())
        runtime.write(self.j / "verdict.md", "- [ ] R1: REPAIR: replay sample => incorrect total of 42\nVERDICT: NOT MET")
        result, _, _ = runner.review_round(self.root, progress, {"count": (True, "")}, "accept")
        self.assertEqual(result["next"], "repair")
        self.assertTrue((self.j / "verdict.md").exists())

    def test_blocker_about_jig_records_never_waits_for_the_user(self):
        doc, _ = project.delivery_brief(self.root)
        progress = runner.progress_for(project.scope_id(self.root, doc), runtime.STATE["checkpoint"])
        plan = "## Plan\n- [x] R1 verified count\n"
        blockers = {"permission R1 the source owner never granted reuse => the owner must license input.txt": True,
                    "permission R1 citation => `.jig/verdict.md:4` cites output no file emits; jig must re-issue it": False}
        for blocker, waits in blockers.items():
            with self.subTest(waits=waits):
                def write_blocker(root, *args):
                    runtime.write(root / ".jig/notes.md", plan + "Blocker: " + blocker)
                    return True, "offline"

                runtime.write(self.j / "notes.md", plan)
                self.use(patch.object(runner, "review", side_effect=write_blocker))
                result, _, reason = runner.review_round(self.root, progress, {"count": (True, "")}, "stalled")
                self.assertEqual("prerequisite" in result, waits)
                self.assertEqual("Delete the Blocker line" in reason, not waits)

    def test_budget_without_terminal_metadata_stops_unsent_votes(self):
        rule = self.j / "checks/text.md"
        runtime.write(rule, "files: report.txt\nGive the count")
        message = "API Error: Budget has been exceeded! Current cost: 1; max budget: 1"
        self.assertFalse(gateway.api_problem({"type": "result", "result": message}))
        self.assertNotEqual(gateway.api_problem({"is_error": True, "api_error_status": 422}), gateway.BUDGET)
        stream = evidence.Inspection(self.root, "input.txt", [])
        stream.consume(message)
        self.assertEqual(gateway.api_problem(stream.result), gateway.BUDGET)
        self.use(patch.object(harness.ClaudeHarness, "binary", return_value="offline"))
        for response in (message, json.dumps({"type": "result", "is_error": True, "result": message})):
            with self.subTest(response=response), patch.object(checks, "run", return_value=(1, response)) as call:
                budget = threading.Event()
                self.assertEqual(checks.judge(self.root, rule, budget), (None, gateway.BUDGET))
                self.assertTrue(budget.is_set())
                call.assert_called_once()

    def test_loss_before_transcript_can_refresh_settings_but_budget_cannot(self):
        self.use(patch.object(harness.ClaudeHarness, "binary", return_value="offline"))
        self.use(patch.object(sessions, "transcripts", return_value=[]))
        self.use(patch.object(sessions, "retry_delay"))
        setup = self.use(patch.object(sessions, "gateway", return_value=("offline", {})))
        replies = [(1, "connection interrupted"), (1, "API Error: Budget has been exceeded, max budget reached"),
                   (0, json.dumps({"type": "result", "result": "DONE"}))]
        self.use(patch.object(sessions, "run", side_effect=replies))
        self.assertTrue(sessions.session(self.root, "reviewer (start)", "", {})[0])
        self.assertEqual([c.kwargs["fresh"] for c in setup.call_args_list], [False, True, False])
        self.assertIn(gateway.BUDGET, runtime.read(self.j / "log.md"))

    def test_plan_keeps_its_sub_headings(self):
        notes = "## Plan\n### Acceptance\n- [x] R1 a\n#### detail\n- [ ] R2 b\n## Decisions\n- [ ] not planned"
        self.assertEqual(evidence.plan_of(notes), [(True, "R1 a"), (False, "R2 b")])

    def test_broken_brief_names_the_json_defect(self):
        runtime.write(self.j / "brief.json", '{"kind": "code",}')
        self.assertRegex(project.delivery_brief(self.root)[1], "not valid JSON.*line 1")

    def test_revision_written_the_way_models_write_it_is_read_once(self):
        long = "the old check counted headings, not sections; " * 20
        runtime.write(self.j / "notes.md", f"## Plan\n- [ ] R1 x\n\n**Revision（计数口径）**：{long}⇒ count sections; still rejects 43\n")
        line = project.record_line(self.root, "Revision|修订")
        self.assertGreater(line.index("⇒"), 600)
        doc, _ = project.delivery_brief(self.root)
        course = {"brief": doc, "suite": project.check_versions(self.root), "revisions": [],
                  "origin": runtime.STATE["checkpoint"]["course"]["origin"]}
        runtime.write(self.j / "checks/count.py", "from pathlib import Path\nassert Path('report.txt').read_text().strip() == '44'")
        versions = project.check_versions(self.root)
        self.assertFalse(runner.proposal_issue(self.root, {"course": course, "scope": ""}, doc, versions, line, True, "start"))
        self.assertFalse(project.approved_revision(course, line))
        self.assertTrue(project.approved_revision({"revisions": [hashlib.sha256(line.encode()).hexdigest()]}, line))
        self.assertTrue(project.approved_revision({"revisions": [line[:600]]}, line))

    def test_rate_limits_keep_the_session_and_its_work(self):
        self.use(patch.object(harness.ClaudeHarness, "binary", return_value="offline"))
        self.use(patch.object(sessions, "gateway", return_value=("offline", {})))
        self.use(patch.object(sessions, "transcripts", return_value=[self.j / "transcript"]))
        self.use(patch.object(sessions, "requests", return_value=0))
        delays = self.use(patch.object(sessions, "retry_delay"))
        busy = json.dumps({"type": "result", "is_error": True, "terminal_reason": "api_error", "api_error_status": 429,
                           "result": "API Error: Request rejected (429) · max_parallel_requests"})
        replies = [(1, busy)] * 12 + [(0, json.dumps({"type": "result", "result": "DONE"}))]
        run = self.use(patch.object(sessions, "run", side_effect=replies))
        self.assertTrue(sessions.session(self.root, "reviewer (start)", "", {})[0])
        commands = [c.args[0] for c in run.call_args_list]
        ids = [cmd[cmd.index("--resume" if "--resume" in cmd else "--session-id") + 1] for cmd in commands]
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(["--resume" in cmd for cmd in commands], [False] + [True] * 12)
        self.assertLessEqual(max(c.args[1] for c in delays.call_args_list), 300)
        self.assertNotIn("starting it again", runtime.read(self.j / "log.md"))

    def test_dashboard_stop_stays_stopped_but_a_stray_kill_resumes(self):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        cases = {"killed": (f"{stamp} stopped by SIGTERM", "stopped"), "crashed": (f"{stamp} build: 1/2 checks pass (+1)", "builder"),
                 "user stop": (f"{stamp} stopped by SIGTERM", "stopped"), "finished": (f"{stamp} build: 1/2 checks pass", "stopped")}
        for name, (line, doing) in cases.items():
            root = self.root.parent / name
            runtime.write(root / ".jig/goal.md", name)
            runtime.write(root / ".jig/log.md", line + "\n")
            runtime.write(root / ".jig/state.json", json.dumps({"doing": doing}))
            runtime.register(root)
        runtime.private(runtime.stop_marker(self.root.parent / "user stop"), "1")
        self.use(patch.object(dashboard, "web_start", return_value=None))
        tried = {}
        self.assertEqual(sorted(r.name for r in dashboard.resume_interrupted(tried)), ["crashed", "killed"])
        self.assertEqual(dashboard.resume_interrupted(tried), [])

    @unittest.skipUnless(runtime.sandbox(), "no private process view on this system")
    def test_a_sessions_pkill_cannot_reach_other_processes(self):
        outsider = subprocess.Popen(["sleep", "30"])
        self.addCleanup(outsider.wait)
        self.addCleanup(outsider.kill)
        rc, out = runtime.run(["sh", "-c", f"kill {outsider.pid} 2>/dev/null; pkill -f 'slee[p] 30'; echo done"], self.root, 30)
        self.assertEqual((rc, out.strip()), (0, "done"))
        self.assertIsNone(outsider.poll())

    def test_a_backoff_ends_at_once_when_asked(self):
        event = threading.Event()
        event.set()
        start = time.monotonic()
        runtime.retry_delay(self.root, 600, stop=event)
        self.assertLess(time.monotonic() - start, 2)

    def test_uploaded_repository_settings_are_dropped(self):
        archive = self.root.parent / "project.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for name in ("p/.git/HEAD", "p/.git/config", "p/.git/hooks/post-checkout", "p/.git/refs/heads/config",
                         "p/vendor/.git", "p/src/config"):
                z.writestr(name, "x")
        target = self.root.parent / "unpacked"
        dashboard.web_unpack(archive, target)
        self.assertEqual(sorted(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()),
                         [".git/HEAD", ".git/refs/heads/config", "src/config"])

    def test_a_colleagues_sign_in_does_not_reset_admin_guesses(self):
        self.use(patch.object(dashboard, "sign_in", return_value={}))
        for _ in range(10):
            dashboard.web_login({"email": gateway.admin_email(), "password": "guess"}, "192.0.2.9")
        self.assertIsNone(dashboard.web_login({"email": "someone@example.invalid"}, "192.0.2.9")[0])
        self.assertIn("too many", dashboard.web_login({"email": gateway.admin_email(), "password": "guess"}, "192.0.2.9")[0])
