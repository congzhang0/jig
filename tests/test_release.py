"""The release is tested as bytes, as an isolated application and as an upgrade."""

import hashlib
import os
import re
import zipfile
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

import build
from jiglib import IDENTITY, __version__
from test_jig import ENTRY, IsolatedWish


class ReleaseTests(IsolatedWish):
    def setUp(self):
        super().setUp()
        self.app = self.root.parent / "release files/jig.pyz"
        self.sidecar = build.checksum(self.app)

    def test_release_is_reproducible_and_contains_only_application_files(self):
        other = self.app.with_name("copy.pyz")
        build.build(self.app)
        build.build(other)
        self.assertEqual(self.app.read_bytes(), other.read_bytes())
        digest = hashlib.sha256(self.app.read_bytes()).hexdigest()
        self.assertEqual(self.sidecar.read_bytes(), f"{digest}  jig.pyz\n".encode())
        self.assertIn(digest, self.python(ENTRY.with_name("build.py"), "--verify", self.app))
        with zipfile.ZipFile(self.app) as archive:
            expected = {"__main__.py", "jiglib/web/app.js", "jiglib/web/style.css", "jiglib/web/index.html"}
            expected.add("jiglib/demo/orders.csv")
            expected.update(p.relative_to(ENTRY.parent).as_posix() for p in (ENTRY.parent / "jiglib").rglob("*.py"))
            self.assertCountEqual(archive.namelist(), expected)
            self.assertIsNone(archive.testzip())
            js = archive.read("jiglib/web/app.js").decode()
            html = archive.read("jiglib/web/index.html").decode()
        refs = set(re.findall(r'''\$\(["']([\w-]+)["']\)''', js))
        ids = re.findall(r'''\bid=["']([\w-]+)["']''', html)
        self.assertLessEqual({"readmode", "lemail", "hrows", "settingsbtn", "sdiag", "ssave"}, refs)
        self.assertIn("settings", ids)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertFalse(refs - set(ids), f"missing HTML IDs: {refs - set(ids)}")

    def test_corruption_and_unapproved_entries_fail_verification(self):
        build.build(self.app)
        with zipfile.ZipFile(self.app, "a") as archive:
            archive.writestr("unexpected.txt", "unapproved")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            build.verify(self.app)
        self.sidecar.write_bytes(build.checksum_line(self.app))
        with self.assertRaisesRegex(ValueError, "entries"):
            build.verify(self.app)

    def test_failed_checks_and_failed_swap_preserve_old_pair(self):
        self.app.parent.mkdir()
        self.app.write_bytes(b"old application")
        self.sidecar.write_bytes(b"old checksum")
        with patch.object(build, "FILES", build.FILES[:-1]), self.assertRaisesRegex(ValueError, "build.FILES"):
            build.build(self.app)
        with patch.object(build, "release_checks", side_effect=ValueError("failed gate")), self.assertRaisesRegex(ValueError, "failed gate"):
            build.build(self.app, release=True)
        replace = Path.replace

        def locked(path, destination):
            if destination == self.app:
                raise PermissionError("in use")
            return replace(path, destination)

        with patch.object(Path, "replace", locked), self.assertRaises(PermissionError):
            build.build(self.app)
        self.assertEqual(self.app.read_bytes(), b"old application")
        self.assertEqual(self.sidecar.read_bytes(), b"old checksum")
        self.assertCountEqual(self.app.parent.iterdir(), (self.app, self.sidecar))

    def test_standalone_version_and_self_test_never_create_a_wish(self):
        build.build(self.app)
        self.sidecar.unlink()
        digest = hashlib.sha256(self.app.read_bytes()).hexdigest()
        identity = f"jig {__version__} (pyz:{digest[:12]})"
        self.assertEqual(self.python(ENTRY, "--version").strip(), IDENTITY)
        self.assertEqual(self.python("-I", "-S", self.app, "--version").strip(), identity)
        self.assertEqual(self.python("-I", "-S", self.app, "--self-test").strip(), identity + ": self-test OK")
        self.python(self.app, "--self-test", "a wish", code=2)
        self.assertFalse(self.home.exists())
        self.assertFalse((self.j / "goal.md").exists())

    def test_incomplete_archive_is_not_healthy(self):
        contents = build.inputs()
        for missing in ("jiglib/web/style.css", "jiglib/demo/orders.csv", "jiglib/demo/revenue.py"):
            with self.subTest(missing=missing):
                broken = self.root / "incomplete.pyz"
                with zipfile.ZipFile(broken, "w") as archive:
                    for name, data in contents.items():
                        if name != missing:
                            archive.writestr(name, data)
                self.assertIn("installation check failed", self.python("-I", "-S", broken, "--self-test", code=1))

    def test_demo_runs_real_checks_outside_the_callers_project(self):
        build.build(self.app)
        (self.j / "checks/trap.py").write_text("raise SystemExit('wrong project')", encoding="utf-8")
        csv = self.root / "orders.csv"
        csv.write_bytes(b"unrelated")
        for cmd in ((ENTRY,), ("-I", "-S", self.app)):
            with self.subTest(cmd=cmd):
                out = self.python(*cmd, "--demo")
                self.assertLess(out.index("FAIL  revenue"), out.index("pass  revenue"))
                self.assertIn("Expected 'Net revenue: $5,430.75', got 'Net revenue: $6,030.75'", out)
                self.assertEqual(out.count("pass  _preserved"), 2)
                self.assertEqual(csv.read_bytes(), b"unrelated")
                self.assertFalse((self.root / "report.md").exists())
                self.assertFalse(self.home.exists())
                self.assertFalse(list((self.root.parent / "scratch").iterdir()))
        self.cli("--demo", code=2)
        self.python(ENTRY, "--demo", "a wish", code=2)
        with patch.dict(os.environ, JIG_SESSION=str(self.root)):
            self.python(ENTRY, "--demo", code=1)

    def test_demo_fails_if_input_changes_even_when_revenue_matches(self):
        from jiglib import demo

        def changed(root):
            prepare(root)
            with (root / "orders.csv").open("ab") as csv:
                csv.write(b"\n")

        prepare = demo.prepare
        with patch.object(demo, "prepare", changed), patch("builtins.print"):
            self.assertEqual(demo.demo(), 1)

    def test_demo_does_not_mistake_a_timeout_for_a_rejected_report(self):
        from jiglib import demo

        green = {"_deliverables": (True, ""), "_preserved": (True, "")}
        results = [{**green, "revenue": (False, "timed out after 90s")}, {**green, "revenue": (True, "")}]
        with patch.object(demo, "run_checks", side_effect=results), patch("builtins.print"):
            self.assertEqual(demo.demo(), 1)

    def test_lazy_imports_and_children_use_pinned_release(self):
        build.build(self.app)
        entry = self.app
        if os.name == "posix":
            entry = self.app.parent.parent / "current.pyz"
            entry.symlink_to(self.app)
        probe = dedent('''
            import runpy, sys
            from pathlib import Path
            from unittest.mock import patch
            entry, real = map(Path, sys.argv[1:])
            sys.argv = [str(entry), "--version"]
            try:
                runpy.run_path(str(entry), run_name="__main__")
            except SystemExit as exit:
                assert exit.code == 0
            if entry.is_symlink():
                entry.unlink()
            from jiglib import JIG, dashboard, sessions
            assert JIG == real == sessions.JIG
            assert 'id="login"' in dashboard.page("fixed")
            with patch.object(dashboard, "web_launch", return_value=None) as launch:
                dashboard.web_start(Path.cwd())
                assert launch.call_args.args[1][1] == str(real)
        ''')
        self.python("-I", "-S", "-c", probe, entry, self.app)
