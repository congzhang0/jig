"""Administrator recovery and mission visibility in an isolated jig home."""

import http.client
import json
import os
import secrets
import sys
import threading
from contextlib import closing, redirect_stdout
from io import StringIO
from unittest.mock import patch
from urllib.parse import urlencode

import jig
from jiglib import admin, dashboard, gateway, runtime, views
from test_jig import ENTRY, IsolatedWish


class AdminTests(IsolatedWish):
    def provision(self):
        password = secrets.token_urlsafe(24)
        output = StringIO()
        with patch.object(sys, "argv", [str(ENTRY), "--set-admin-password"]), patch.object(sys, "stdin") as tty, \
                patch.object(admin.getpass, "getpass", side_effect=[password, password]), redirect_stdout(output):
            tty.isatty.return_value = True
            self.assertEqual(jig.main(), 0)
        self.assertNotIn(password, output.getvalue())
        self.assertNotIn(password, runtime.read(self.home / "admin.json"))
        return password

    def serve(self, *, readonly=False):
        host = "127.0.0.1"
        server = self.use(dashboard.Server((host, 0), dashboard.Web))
        self.port = server.server_port
        self.use(patch.object(dashboard.Web, "hosts", None))
        with patch.object(dashboard, "Server") as factory, patch.object(dashboard.webbrowser, "open") as browser, redirect_stdout(StringIO()):
            factory.return_value.server_address = (host, self.port)
            dashboard.web(None, self.port, host, admin_view=readonly)
            if readonly:
                browser.assert_not_called()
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

    def login(self, email, password=None):
        data, cookie = self.request("/api/login", body={"email": email, "password": password})
        self.assertTrue(data["ok"], data.get("error"))
        self.assertTrue(cookie)
        return cookie

    def wishes(self):
        other = self.root.parent / "second user"
        cli = self.root.parent / "command line"
        for root in (self.root, other, cli):
            runtime.write(root / ".jig/goal.md", root.name)
        runtime.register(self.root)
        runtime.register(cli)
        runtime.register(self.root.parent / "gone")
        runtime.set_owner(self.root, owner="first@example.invalid")
        runtime.set_owner(other, owner="second@example.invalid")
        return other, cli

    def test_admin_all_wishes_and_ordinary_ownership(self):
        other, cli = self.wishes()
        password = self.provision()
        sign_in = self.use(patch.object(dashboard, "sign_in", return_value={}))
        self.serve()
        self.request("/api/state", status=401)
        for candidate in (None, secrets.token_urlsafe(20), 42):
            data, cookie = self.request("/api/login", body={"email": "admin", "password": candidate})
            self.assertFalse(data["ok"])
            self.assertFalse(cookie)
        sign_in.assert_not_called()
        administrator = self.login(" Admin ", password)
        profile, _ = self.request("/api/me", cookie=administrator)
        self.assertEqual((profile["email"], profile["admin"]), ("admin@example.invalid", True))
        selected = "?" + urlencode({"root": str(other)})
        state, _ = self.request("/api/state" + selected, cookie=administrator)
        self.assertCountEqual([m["root"] for m in state["missions"]], list(map(str, (self.root, other, cli))))
        self.assertEqual(state["mission"]["root"], str(other))
        self.request("/api/tree" + selected, cookie=administrator)
        ordinary = self.login("first@example.invalid")
        state, _ = self.request("/api/state" + selected, cookie=ordinary)
        self.assertEqual([m["root"] for m in state["missions"]], [str(self.root)])
        self.assertIsNone(state["mission"])
        self.request("/api/tree" + selected, cookie=ordinary, status=404)
        self.request("/api/tree?" + urlencode({"root": str(cli)}), cookie=ordinary, status=404)

    def test_team_actions_still_require_owner_and_csrf(self):
        other, _ = self.wishes()
        self.use(patch.dict(os.environ, JIG_AUTH_URL="https://auth.example.invalid"))
        self.use(patch.object(dashboard, "sign_in", return_value={}))
        start = self.use(patch.object(dashboard, "web_start", return_value=None))
        upload = self.use(patch.object(dashboard, "web_upload", return_value=(None, "fixture")))
        self.serve()
        user = self.login("first@example.invalid")
        me, _ = self.request("/api/me", cookie=user)
        own = {"root": str(self.root)}
        self.request("/api/resume", body=own, cookie=user, status=403)
        self.request("/api/upload", body={}, cookie=user, status=403)
        rejected, _ = self.request("/api/resume", body={"root": str(other)}, cookie=user, csrf=me["csrf"])
        self.assertFalse(rejected["ok"])
        start.assert_not_called()
        upload.assert_not_called()
        self.request("/api/resume", body=own, cookie=user, csrf=me["csrf"])
        start.assert_called_once_with(self.root)
        self.request("/api/upload", body={}, cookie=user, csrf=me["csrf"])
        upload.assert_called_once()

    def test_admin_disabled_during_login_cannot_get_a_session(self):
        password = self.provision()
        self.use(patch.dict(os.environ, JIG_AUTH_URL="https://auth.example.invalid"))
        self.serve()
        with patch.object(dashboard, "sign_in", side_effect=lambda _: (self.home / "admin.json").unlink()):
            response, cookie = self.request("/api/login", body={"email": "admin", "password": password})
        self.assertFalse(response["ok"])
        self.assertFalse(cookie)

    def test_admin_reset_revokes_only_old_admin_sessions(self):
        password = self.provision()
        self.use(patch.dict(os.environ, JIG_AUTH_URL="https://auth.example.invalid"))
        self.use(patch.object(dashboard, "sign_in", return_value={}))
        self.serve()
        old = self.login(gateway.admin_email(), password)
        user = self.login("first@example.invalid")
        saved = runtime.read(self.home / "web-sessions.json")
        self.assertNotIn(password, saved)
        self.assertNotIn(json.loads(runtime.read(self.home / "admin.json"))["digest"], saved)
        views.WEB.update(sessions=None, prune_sessions=0)
        self.request("/api/state", cookie=old)
        new_password = self.provision()
        self.request("/api/state", cookie=old, status=401)
        self.request("/api/state", cookie=user)
        data, _ = self.request("/api/login", body={"email": "admin", "password": password})
        self.assertFalse(data["ok"])
        new = self.login("admin", new_password)
        self.request("/api/state", cookie=new)
        (self.home / "admin.json").unlink()
        self.request("/api/state", cookie=new, status=401)
        self.request("/api/state", cookie=user)

    def test_admin_setup_requires_private_interactive_confirmation(self):
        self.provision()
        path = self.home / "admin.json"
        before = path.read_bytes()
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with patch.object(sys, "stdin") as tty:
            tty.isatty.return_value = False
            with self.assertRaisesRegex(SystemExit, "interactive terminal"):
                admin.set_password()
            tty.isatty.return_value = True
            for entries in ([""], [" " * 12], [secrets.token_hex(10), secrets.token_hex(10)], [admin.getpass.GetPassWarning()]):
                with patch.object(admin.getpass, "getpass", side_effect=entries), self.assertRaises(SystemExit):
                    admin.set_password()
        self.assertEqual(path.read_bytes(), before)
        self.assertIsNone(admin.stored("different@example.invalid"))
        with patch.dict(os.environ, JIG_SESSION=str(self.root)):
            self.assertIn("only runs the checks", self.cli("--set-admin-password", code=1))
        self.cli("--set-admin-password", "unexpected-argument", code=2)
        self.assertEqual(path.read_bytes(), before)
        for invalid in ("{", "[]", "{}", json.dumps({**json.loads(before), "digest": ""})):
            runtime.private(path, invalid)
            self.assertIsNone(dashboard.web_password())

    def test_admin_environment_override_is_not_inherited(self):
        stored = self.provision()
        secret = secrets.token_urlsafe(24)
        os.environ["JIG_ADMIN_PASSWORD"] = secret
        with self.assertRaisesRegex(SystemExit, "overrides"):
            admin.set_password()
        self.use(patch.object(dashboard, "sign_in", side_effect=gateway.Refused(404, "offline")))
        self.serve()
        self.assertNotIn("JIG_ADMIN_PASSWORD", os.environ)
        data, _ = self.request("/api/login", body={"email": "admin", "password": stored})
        self.assertFalse(data["ok"])
        self.request("/api/state", cookie=self.login("admin", secret))
        os.environ["JIG_ADMIN_PASSWORD"] = ""
        self.assertIsNone(dashboard.web_password())

    def test_admin_view_does_not_write_to_team_dashboard_or_wishes(self):
        self.cli("--admin-view", code=1)
        self.cli("--admin-view", "--host", "0.0.0.0", code=2)
        other, cli = self.wishes()
        password = self.provision()
        with self.assertRaisesRegex(SystemExit, "127.0.0.1"):
            dashboard.web(None, 0, "0.0.0.0", admin_view=True)
        for name in ("web-sessions.json", "dashboard.url"):
            runtime.private(self.home / name, "unchanged")
        before = {p: p.read_bytes() for p in self.home.iterdir() if p.is_file()}
        self.serve(readonly=True)
        data, refused = self.request("/api/login", body={"email": "first@example.invalid"})
        self.assertFalse(data["ok"])
        self.assertFalse(refused)
        cookie = self.login("admin", password)
        self.assertTrue(cookie.startswith("jig_admin_view="))
        me, _ = self.request("/api/me", cookie=cookie)
        self.assertTrue(me["admin"] and me["readonly"] and not me["can_configure"])
        self.request("/api/settings", cookie=cookie, status=403)
        state, _ = self.request("/api/state", cookie=cookie)
        self.assertCountEqual([m["root"] for m in state["missions"]], list(map(str, (self.root, other, cli))))
        for action in ("start", "stop", "resume", "goal", "delete", "upload", "settings"):
            self.request("/api/" + action, body={"root": str(other)}, cookie=cookie, csrf=me["csrf"], status=403)
        self.request("/api/logout", body={}, cookie=cookie, csrf=me["csrf"])
        self.request("/api/state", cookie=cookie, status=401)
        self.assertTrue((other / ".jig/goal.md").exists())
        self.assertEqual({p: p.read_bytes() for p in self.home.iterdir() if p.is_file()}, before)
        self.assertFalse(dashboard.UPLOADS.exists())
