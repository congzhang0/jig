"""Installer tests use a temporary installation and synthetic user units only."""

import hashlib
import os
import subprocess
import zipfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import build
import deploy
from test_jig import IsolatedWish


class DeployTests(IsolatedWish):
    def setUp(self):
        super().setUp()
        self.use(redirect_stdout(StringIO()))
        self.base = self.home.parent
        self.prefix = self.base / "jig"
        self.app = self.base / "download/jig.pyz"
        self.current = self.prefix / "jig.pyz"

    def package(self):
        build.build(self.app)
        return hashlib.sha256(self.app.read_bytes()).hexdigest()

    def test_unverified_file_is_not_executed_or_selected(self):
        digest = self.package()
        with patch.object(deploy.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "mismatch"):
                deploy.stage(self.prefix, "0" * 64, self.app)
            with self.assertRaisesRegex(ValueError, "full trusted"):
                deploy.stage(self.prefix, digest[:12], self.app)
            with self.assertRaisesRegex(ValueError, "outside"):
                deploy.stage(self.j, digest, self.app)
            (self.j / "goal.md").write_text("synthetic wish", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "outside"):
                deploy.stage(self.root / "nested", digest, self.app)
            run.assert_not_called()
        self.assertFalse((self.root / "nested").exists())
        self.assertFalse(self.prefix.exists())

    def test_bad_self_test_or_damaged_retained_pair_cannot_be_promoted(self):
        digest = self.package()
        retained = deploy.stage(self.prefix, digest, self.app)
        checksum = build.checksum(retained)
        self.assertEqual(checksum.read_bytes(), build.checksum(self.app).read_bytes())
        self.app.write_bytes(b"print('not a healthy release')\n")
        broken = hashlib.sha256(self.app.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "unexpected self-test"):
            deploy.stage(self.prefix, broken, self.app)
        self.assertEqual(list(retained.parent.parent.iterdir()), [retained.parent])
        self.assertFalse(self.current.exists())
        with patch.object(subprocess, "run") as run:
            checksum.chmod(0o600)
            checksum.write_bytes(b"incorrect")
            with self.assertRaisesRegex(ValueError, "checksum file"):
                deploy.stage(self.prefix, digest)
            retained.chmod(0o600)
            retained.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                deploy.stage(self.prefix, digest)
            run.assert_not_called()

    def test_staging_and_reselecting_by_digest_preserve_the_old_installation(self):
        digest = self.package()
        self.prefix.mkdir(mode=0o700)
        legacy = self.prefix / "jig.py"
        legacy.write_bytes(b"existing installation")
        first = deploy.stage(self.prefix, digest, self.app)
        self.assertEqual(first, self.prefix / "releases" / digest / "jig.pyz")
        self.assertEqual(first.read_bytes(), self.app.read_bytes())
        before = first.stat().st_mtime_ns
        self.assertEqual(deploy.stage(self.prefix, digest), first)
        self.assertEqual(first.stat().st_mtime_ns, before)
        self.assertFalse(self.current.exists())
        self.current.write_bytes(b"unmanaged entry")
        with self.assertRaisesRegex(ValueError, "unmanaged"):
            deploy.select(first)
        self.assertEqual(self.current.read_bytes(), b"unmanaged entry")
        self.current.unlink()
        if os.name == "posix":
            self.assertEqual(first.stat().st_mode & 0o777, 0o400)
            deploy.select(first)
            self.assertEqual(self.current.resolve(), first)
            with zipfile.ZipFile(self.app, "a") as archive:
                archive.comment = b"second fixture release"
            second_id = hashlib.sha256(self.app.read_bytes()).hexdigest()
            second = deploy.stage(self.prefix, second_id, self.app)
            deploy.select(second)
            self.assertIn(second_id[:12], self.python("-I", self.current, "--version"))
            deploy.select(deploy.stage(self.prefix, digest))
            self.assertIn(digest[:12], self.python("-I", self.current, "--self-test"))
            self.assertTrue(second.is_file())
        self.assertEqual(legacy.read_bytes(), b"existing installation")

    def test_prepare_unit_is_inert_and_preserves_host_and_flags(self):
        self.prefix.mkdir(mode=0o700)
        unit = self.base / ".config/systemd/user/jig-lan.service"
        unit.parent.mkdir(parents=True)
        start = "ExecStart=/usr/bin/python3 -B -u %h/jig/jig.py --web --host 192.0.2.42 --port 6386"
        text = f"[Service]\nKillMode=control-group\n{start}\n"
        unit.write_text(text, encoding="utf-8")
        with patch.object(Path, "home", return_value=self.base):
            plan = deploy.prepare_unit(self.prefix, unit.name)
            self.assertEqual(plan, self.prefix / "plans/jig-lan.service.d/80-jig-pyz.conf")
            self.assertEqual(plan.read_text(), "[Service]\nExecStart=\n" + start.replace("jig.py ", "jig.pyz ") + "\n")
            self.assertEqual(deploy.prepare_unit(self.prefix, unit.name), plan)
            self.assertEqual(unit.read_text(), text)
            self.assertEqual(list(unit.parent.iterdir()), [unit])
            unit.write_text(text.replace("--web", "--custom"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "nonstandard"):
                deploy.prepare_unit(self.prefix, unit.name)
            with self.assertRaisesRegex(ValueError, "jig user service"):
                deploy.prepare_unit(self.prefix, "../other.service")
