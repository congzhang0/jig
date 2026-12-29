"""Mission management, settings endpoints and HTTP server for the jig dashboard."""

import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
import zipfile
import zlib
from functools import cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from . import IDENTITY, JIG, admin, config, gateway, harness, holds_jig, runner, runtime
from .evidence import FINALS, MAX_REVIEWS, MIN_REVIEWS
from .gateway import Refused, choices, email_of, gateway_models, pick, sign_in, user_file
from .prompts import KINDS
from .runtime import (
    NOTIFY_LOG, event_time, goal_log, goal_met, goal_queue, load, owner_of, parse, pending_goal, private, read,
    records, register, running, say, set_owner, stop_marker,
)
from .views import (
    CACHE_LOCK, MOVIES, WEB, is_privileged, web_disposable, web_file, web_index, web_mission, web_missions,
    web_now, web_snapshot, web_status, web_tree, web_workspace, web_zip, workspace_root,
)

NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def web_start(root, goal=None, kind=None, reviews=None):
    """Start jig on a mission: with a goal, a new one; without, it goes on where it stopped."""
    with runtime.starting(root):
        if running(root):
            return "this wish is already running"
        cmd = [sys.executable, str(JIG), "--root", str(root)]
        handoff = None
        if goal is not None:
            if not goal:
                return "describe what you wish for"
            if kind is not None and kind not in ("auto", *KINDS):
                return "choose a listed wish type"
            if reviews is not None:
                if type(reviews) is not int or not MIN_REVIEWS <= reviews <= MAX_REVIEWS:
                    return f"reviews must be an integer between {MIN_REVIEWS} and {MAX_REVIEWS}"
                cmd += ["--reviews", str(reviews)]
            if kind:
                cmd += ["--kind", kind]
            handoff = runtime.HOME / "run" / f"{uuid.uuid4()}.goal"
            private(handoff, goal)
            cmd.append("@" + str(handoff))
        try:
            return web_launch(root, cmd)
        except OSError as e:
            return f"cannot start this wish: {e.strerror or e}"
        finally:
            if handoff:
                handoff.unlink(missing_ok=True)


def web_launch(root, cmd):
    io = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": str(root)}
    if os.name != "nt":
        proc = subprocess.Popen(cmd, start_new_session=True, **io)
    else:
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            proc = subprocess.Popen(cmd, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **io)
        except OSError:
            proc = subprocess.Popen(cmd, creationflags=flags, **io)
    with CACHE_LOCK:
        WEB.setdefault("runners", {})[proc.pid] = proc
    for _ in range(100):
        if running(root) and (root / ".jig" / "goal.md").is_file():
            return None
        if proc.poll() is not None:
            last = (goal_log(root) or ["run it from the command line to see why"])[-1]
            return f"jig stopped at once (exit code {proc.returncode}): {last[20:] if event_time(last) else last}"
        time.sleep(0.1)
    return "this wish has not confirmed startup yet; check its status before retrying"


def web_new(email, body):
    """(error, root): a new mission in the user's workspace (local/admin may name any absolute path)."""
    name, goal = str(body.get("name") or "").strip(), str(body.get("goal") or "").strip()
    upload, source = str(body.get("upload") or ""), str(body.get("source") or "").strip()
    kind = body.get("kind", "auto")
    if kind not in ("auto", *KINDS):
        return "choose a listed wish type", None
    reviews = body.get("reviews")
    if reviews is not None and (type(reviews) is not int or not MIN_REVIEWS <= reviews <= MAX_REVIEWS):
        return f"reviews must be an integer between {MIN_REVIEWS} and {MAX_REVIEWS}", None
    explicit = is_privileged(email) and os.path.isabs(os.path.expanduser(name))
    if explicit:
        root = Path(name).expanduser().resolve()
    elif re.fullmatch(r"[^\W_][\w .-]{0,63}", name) and ".." not in name and not name.endswith(".") and not re.fullmatch(
            r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])", name.split(".")[0].rstrip(), re.I):
        root = web_workspace(email) / name
    else:
        return "use 1–64 characters, starting with a letter or number; spaces, dots, dashes and underscores are allowed", None
    if holds_jig(root):
        return f"that folder holds {JIG.name} itself", None
    if ".jig" in root.parts:
        return "that folder is inside a wish's records (.jig)", None
    if not goal:
        return "describe what you wish for", None
    if upload and not (re.fullmatch(r"[\w-]{24}", upload) and WEB.get("uploads", {}).get(upload) == email and (UPLOADS / f"{upload}.zip").exists()):
        return "the upload is gone: choose the project again", None
    if source:
        if not web_may_copy(email):
            return "only an administrator may start from a folder on this machine: upload the project instead", None
        source = Path(source).expanduser().resolve()
        if not source.is_dir():
            return f"there is no folder {source} on this machine", None
        if root.is_relative_to(source) or len(source.parts) < 2:
            return "the project folder cannot be inside the folder it copies", None
    fresh = reserved = False
    try:
        with WEB["act"]:
            if root in WEB.setdefault("creating", set()) or (root / ".jig" / "goal.md").exists():
                return "there is already a wish by that name", None
            try:
                if not root.exists():
                    root.mkdir(parents=True)
                    fresh = True
                elif not root.is_dir():
                    return f"{root} is not a folder", None
                elif (not explicit or upload or source) and any(root.iterdir()):
                    return f"{root} already exists and is not empty: choose a different wish name", None
            except OSError as e:
                return f"cannot use {root}: {e.strerror or e}", None
            WEB["creating"].add(root)
            reserved = True
        try:
            if upload:
                web_unpack(UPLOADS / f"{upload}.zip", root)
            elif source:
                web_copy(source, root)
            if upload or source:
                web_baseline(root)
        except (OSError, zipfile.BadZipFile, ValueError, RuntimeError, NotImplementedError, EOFError, zlib.error) as e:
            if fresh:
                web_rmtree(root)
            return f"cannot {'unpack the upload' if upload else 'copy ' + str(source)}: {getattr(e, 'strerror', None) or e}", None
        with WEB["act"]:
            set_owner(root, owner=email, model=pick(email, body.get("model")), created=time.time(), managed=fresh and not explicit,
                      **({"imported": "upload"} if upload else {"imported": str(source)} if source else {}))
            register(root)
            return web_start(root, goal, kind, reviews), root
    finally:
        if upload:
            WEB["uploads"].pop(upload, None)
            (UPLOADS / f"{upload}.zip").unlink(missing_ok=True)
        if reserved:
            with WEB["act"]:
                WEB["creating"].discard(root)


def web_goal(root, body):
    goal = str(body.get("goal") or "").strip()
    if not goal:
        return "describe what you wish for"
    if body.get("after_session"):
        if not running(root) or web_now(root).get("doing") in ("finishing", "goal met", "stopped"):
            return "this wish is finishing; reopen New wish to start the update"
        private(goal_queue(root), goal)
        return None
    if running(root):
        return "this wish is already running"
    if body.get("kind") not in (None, "auto", *KINDS):
        return "choose a listed wish type"
    if body.get("model"):
        set_owner(root, model=pick(owner_of(root).get("owner"), body.get("model")))
    return web_start(root, goal, body.get("kind"))


def alive_runner(root, pid):
    if os.name == "nt" or not isinstance(pid, int):
        return False
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    return b"--root" in args and os.fsencode(root) in args


def interrupted(root, now):
    if stop_marker(root).exists() or running(root) or alive_runner(root, web_now(root).get("pid")):
        return False
    log = goal_log(root)
    if goal_met(log) and not pending_goal(root):
        return False
    last = next((line for line in reversed(log) if not line[20:].startswith(NOTIFY_LOG)), "")
    if re.fullmatch(r"stopped by SIG(?:TERM|HUP)", last[20:]):
        when = event_time(last)
        return bool(when) and now - when < 86400
    if last[20:].startswith(("stopped by", "cancelled", "goal ")) or web_now(root).get("doing") in (None, "stopped", "goal met"):
        return False
    try:
        return now - (root / ".jig" / "state.json").stat().st_mtime < 86400
    except OSError:
        return False


def resume_interrupted(tried=None):
    resumed, now, tried = [], time.time(), {} if tried is None else tried
    for root in web_missions("local"):
        try:
            if now - tried.get(root, 0) < 600 or not interrupted(root, now):
                continue
            tried[root] = now
            if error := web_start(root):
                print(f"jig: could not resume {root}: {error}", flush=True)
            else:
                resumed.append(root)
        except OSError as e:
            print(f"jig: could not check {root}: {e}", flush=True)
    return resumed


def keep_resumed(closed, interval=60):
    tried = {}
    while not closed.is_set():
        try:
            for root in resume_interrupted(tried):
                print(f"jig: resumed {root}", flush=True)
        except Exception as e:
            print(f"jig: resume check failed: {type(e).__name__}: {e}", flush=True)
        closed.wait(interval)


def web_stop(root):
    pid = web_now(root).get("pid")
    if not running(root):
        return "this wish is not running"
    if not isinstance(pid, int):
        return "cannot tell which process runs this wish (started by an older jig?)"
    try:
        private(stop_marker(root), f"{time.time():.0f}")
    except OSError:
        pass
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid), "/FI", "IMAGENAME eq python*"], capture_output=True, timeout=60, **NO_WINDOW)
        else:
            os.kill(pid, signal.SIGTERM)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"cannot stop it: {e}"
    for _ in range(50):
        if not running(root):
            return None
        time.sleep(0.2)
    return "this wish did not stop"


IMPORT_SKIP = {".jig", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox"}
UPLOADS, UPLOAD_MAX = runtime.HOME / "uploads", 2 << 30


def web_may_copy(email):
    return is_privileged(email) or Web.hosts is not None


def expire_uploads():
    now = time.time()
    for f in UPLOADS.glob("*.zip"):
        try:
            if now - f.stat().st_mtime > 86400:
                f.unlink()
        except OSError:
            pass
    uploads = WEB.setdefault("uploads", {})
    for uid in list(uploads):
        if not (UPLOADS / f"{uid}.zip").is_file():
            uploads.pop(uid, None)


def web_upload(email, stream, size):
    if not 0 < size <= UPLOAD_MAX:
        return f"the project must be a zip of at most {UPLOAD_MAX >> 30} GB", None
    runtime.private_dir(UPLOADS)
    UPLOADS.chmod(0o700)  # also folders created by older versions
    expire_uploads()
    if len(WEB["uploads"]) >= 128:
        return "too many pending uploads; finish an existing import first", None
    uid = secrets.token_urlsafe(18)
    path, left = UPLOADS / f"{uid}.zip", size
    try:
        with open(path, "wb") as f:
            while left and (chunk := stream.read(min(left, 1 << 20))):
                f.write(chunk)
                left -= len(chunk)
        if left or not zipfile.is_zipfile(path):
            path.unlink(missing_ok=True)
            return "that is not a zip file, or it did not arrive whole", None
    except OSError as e:
        path.unlink(missing_ok=True)
        return f"cannot keep the upload: {e.strerror or e}", None
    WEB.setdefault("uploads", {})[uid] = email
    return None, uid


def web_unpack(src, root):
    total, copied = 0, set()
    with open(src, "rb") as f:
        f.seek(max(0, f.seek(0, os.SEEK_END) - 65557))
        tail = f.read()
        pos = tail.rfind(b"PK\x05\x06")
        if pos < 0 or pos + 22 > len(tail):
            raise ValueError("missing ZIP directory")
        entries_count, directory_size = struct.unpack_from("<HI", tail, pos + 10)
        if entries_count > 60000 or directory_size > 32 << 20:
            raise ValueError("ZIP directory exceeds 60,000 entries or 32 MiB")
    with zipfile.ZipFile(src) as z:
        if len(z.infolist()) > 60000:
            raise ValueError("more than 60,000 entries")
        entries = []
        for i in z.infolist():
            n = i.filename.replace("\\", "/")
            if len(n) > 4096 or n.count("/") > 128:
                raise ValueError("ZIP path too long or too deeply nested")
            parts = [p for p in n.split("/") if p not in ("", ".")]
            if not i.is_dir() and parts and not n.startswith("/") and ".." not in parts and not any(":" in p for p in parts) \
                    and not stat.S_ISLNK(i.external_attr >> 16):
                entries.append((i, parts))
        venvs = {tuple(parts[:-1]) for _, parts in entries if parts[-1] == "pyvenv.cfg"}
        strip = len({parts[0] for _, parts in entries}) == 1 and all(len(parts) > 1 for _, parts in entries)
        for i, parts in entries:
            if any(tuple(parts[:k]) in venvs for k in range(1, len(parts))) or any(p in IMPORT_SKIP for p in parts[strip:-1]):
                continue
            low = [p.lower() for p in parts]
            if ".git" in low[strip:]:
                at = low.index(".git", strip)
                if (at == len(low) - 1 or low[at + 1] == "hooks" or low[-1] in ("commondir", "gitdir")
                        or low[-1] in ("config", "config.worktree") and (low[-2] == ".git" or "modules" in low[at + 1:-1])):
                    continue
            total += i.file_size
            if total > 4 * UPLOAD_MAX:
                raise ValueError("it unpacks to more than 8 GB")
            dest = root.joinpath(*parts[strip:])
            if dest in copied:
                raise ValueError(f"duplicate input file: {dest.relative_to(root)}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(i) as s, open(dest, "wb") as d:
                shutil.copyfileobj(s, d, 1 << 20)
            copied.add(dest)
            if os.name != "nt" and i.external_attr >> 16 & 0o111:
                os.chmod(dest, 0o755)
        if not copied:
            raise ValueError("the archive has no usable input files")


def web_copy(src, root):
    def skip(top, names):
        return [n for n in names if n in IMPORT_SKIP or os.path.isfile(os.path.join(top, n, "pyvenv.cfg"))]
    shutil.copytree(src, root, symlinks=True, ignore=skip, dirs_exist_ok=True)


def web_baseline(root):
    if (root / ".git").exists():
        return
    stamp = f"{int(time.time()) - 5} +0000"
    env = {**os.environ, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp, "GIT_AUTHOR_NAME": "jig", "GIT_AUTHOR_EMAIL": "jig@localhost",
           "GIT_COMMITTER_NAME": "jig", "GIT_COMMITTER_EMAIL": "jig@localhost"}
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--no-verify", "-m", "The project as it was imported"]):
        try:
            subprocess.run(["git", "-C", str(root), *args], env=env, capture_output=True, timeout=600, **NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return


def web_rmtree(p):
    def force(func, path, _):
        os.chmod(path, stat.S_IWRITE)
        func(path)
    for _ in range(20):
        if not os.path.lexists(p):
            return True
        try:
            shutil.rmtree(p, **{"onexc" if sys.version_info >= (3, 12) else "onerror": force})
        except OSError:
            time.sleep(0.5)
    return not os.path.lexists(p)


def web_delete(root):
    with runtime.starting(root):
        return delete_wish(root)


def delete_wish(root):
    if running(root) and (error := web_stop(root)):
        return error, None
    sids = {str(web_now(root).get("sid"))}
    try:
        with (root / ".jig" / "log.md").open("rb") as log:
            for line in records(log):
                sids.update(re.findall(r"--resume ([0-9a-f-]{36})", line))
    except FileNotFoundError:
        pass
    whole = web_disposable(root)
    target = root if whole else root / ".jig"
    grave = target.with_name(f".{target.name.lstrip('.')}.deleted-{secrets.token_hex(4)}")
    try:
        os.rename(target, grave)
    except FileNotFoundError:
        grave = None
    except OSError as e:
        return f"cannot delete {target}: {e.strerror or e}. Close whatever has a file in it open (a terminal, an editor) and try again", None
    left = grave and not web_rmtree(grave)
    base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    for sid in sids:
        try:
            sid = str(uuid.UUID(sid))
        except ValueError:
            continue
        for f in base.glob(f"*/{sid}.jsonl"):
            try:
                f.unlink()
                web_rmtree(f.with_suffix(""))
                f.parent.rmdir()
            except OSError:
                pass
    crc = f"{zlib.crc32(str(root).encode()):08x}"
    web_rmtree(os.path.join(tempfile.gettempdir(), f"jig-{root.name}-{crc}"))
    for f in (runtime.HOME / "run").glob(f"{crc}.*settings.json"):
        f.unlink(missing_ok=True)
    (runtime.HOME / "run" / f"{crc}.judged.json").unlink(missing_ok=True)
    goal_queue(root).unlink(missing_ok=True)
    goal_queue(root).with_suffix(".applying").unlink(missing_ok=True)
    goal_queue(root).with_suffix(".origin").unlink(missing_ok=True)
    goal_queue(root).with_suffix(".verdict").unlink(missing_ok=True)
    stop_marker(root).unlink(missing_ok=True)
    suffixes = [".render"]
    legacy = (config.site_defaults().get("comfy_defaults") or {}).get("legacy_brief_key")
    if isinstance(legacy, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,31}", legacy):
        suffixes.append("." + legacy)
    for suffix in suffixes:
        jobs = goal_queue(root).with_suffix(suffix)
        if jobs.is_dir() and not jobs.is_symlink():
            web_rmtree(jobs)
    owners = load(runtime.OWNERS, {})
    if owners.pop(str(root), None) is not None:
        private(runtime.OWNERS, json.dumps(owners, indent=1))
    kept = [line for line in read(runtime.MISSIONS).splitlines() if line.strip() and line != str(root)]
    private(runtime.MISSIONS, "".join(f"{line}\n" for line in kept))
    with CACHE_LOCK:
        for cache in ("tree", "git", "state", "words", "proof", "logs"):
            WEB.get(cache, {}).pop(root, None)
        for cache in ("tx", "agents"):
            items = WEB.get(cache, {})
            for path in list(items):
                if path.stem in sids or path.parent.parent.name in sids:
                    item = items.pop(path)
                    if cache == "tx":
                        item.usage.close()
    note = f"{root.name} is deleted" + (", its folder too" if whole else f"; the project's own files stay in {root}")
    return None, note + (f" (some files were in use: {grave} is left over)" if left else "")


def web_password() -> admin.Password | None:
    if "JIG_ADMIN_PASSWORD" in os.environ:
        password = os.environ.pop("JIG_ADMIN_PASSWORD")
        WEB["admin_override"] = admin.Password.create(password) if password.strip() else None
    if "admin_override" in WEB:
        return WEB["admin_override"]
    return admin.stored(gateway.admin_email())


def local_auto_mode() -> bool:
    """Single-user local mode: loopback-only, not admin-view, no team auth and no admin password set."""
    return (bool(WEB.get("local_only")) and not WEB.get("admin_view")
            and not gateway.auth_url() and web_password() is None)


def access_mode() -> str:
    if WEB.get("admin_view"):
        return "admin-view"
    return "local" if local_auto_mode() else "team"


def web_cookie():
    return "jig_admin_view" if WEB.get("admin_view") else "jig"


def session_active(hit, now):
    if not isinstance(hit, dict):
        return False
    expires = hit.get("expires")
    if not (isinstance(expires, (int, float)) and expires > now):
        return False
    email = hit.get("email")
    if not isinstance(email, str) or not email or not isinstance(hit.get("csrf"), str) or not hit["csrf"]:
        return False
    if email == "local":
        return local_auto_mode()
    if email == gateway.admin_email():
        credential = web_password()
        return credential is not None and hit.get("admin_revision") == credential.revision
    return "admin_revision" not in hit and not WEB.get("admin_view")


def web_sessions():
    if WEB["sessions"] is None:
        WEB["sessions"] = {} if WEB.get("admin_view") else load(runtime.HOME / "web-sessions.json", {})
    now = time.time()
    if now >= WEB.get("prune_sessions", 0):
        WEB["sessions"] = {k: v for k, v in WEB["sessions"].items() if session_active(v, now)}
        WEB["prune_sessions"] = now + 300
    return WEB["sessions"]


def web_saved():
    if WEB.get("admin_view"):
        return
    WEB["prune_sessions"] = 0
    try:
        private(runtime.HOME / "web-sessions.json", json.dumps(web_sessions()))
    except OSError:
        pass


def web_me(email):
    privileged = is_privileged(email)
    if WEB.get("admin_view"):
        return {"email": email, "admin": privileged, "local": False, "can_configure": False, "readonly": True,
                "models": [], "model": None, "key": False, "folders": False, "finals": FINALS}
    user = load(user_file(email), {}) if email != "local" else {}
    if user.get("key") and time.time() - (user.get("listed") or 0) > 600:
        try:
            models, limits = gateway_models(user["key"], timeout=5, base=user.get("gateway_url") or gateway.gateway_url())
        except (Refused, AttributeError, TypeError):
            models = None
        if models:
            user = load(user_file(email), {})
            user.update(models=models, limits={**(user.get("limits") or {}), **limits}, listed=time.time())
            private(user_file(email), json.dumps(user))
    models, model, key = choices(email)
    active = harness.current()
    return {"email": email, "admin": privileged, "local": email == "local", "can_configure": privileged,
            "harness": active.display_name, "harness_name": active.name,
            "models": models, "model": model, "key": key, "expires": user.get("expires"),
            "workspace": str(web_workspace(email)), "finals": FINALS, "folders": web_may_copy(email), "sep": os.sep}


def login_attempt(ip):
    with WEB["login"]:
        for k in [k for k, v in WEB["tries"].items() if not v or v[-1] < time.time() - 300]:
            del WEB["tries"][k]
        tries = WEB["tries"].setdefault(ip, [])
        tries[:] = [t for t in tries if t > time.time() - 300]
        if len(tries) >= 10:
            return None
        tries.append(time.time())
        return tries


def admin_login_error(candidate, session):
    credential = web_password()
    if not credential:
        return "administrator sign-in is disabled"
    if not credential.matches(candidate):
        return "wrong password" if candidate else "password"
    if session is not None:
        session["admin_revision"] = credential.revision
    return None


def web_login(body, ip, *, session=None):
    """(error, email). Admin proves a password; team users sign in via configured auth_url."""
    admin_addr = gateway.admin_email()
    email = email_of(body.get("email"))
    tries = login_attempt((ip, email == admin_addr))
    if tries is None:
        return "too many sign-in attempts: wait a few minutes", None
    if not email:
        dom = gateway.domain() or "example.com"
        return f"type your email, e.g. user@{dom}", None
    if email == admin_addr:
        if error := admin_login_error(body.get("password"), session):
            return error, None
    elif WEB.get("admin_view"):
        return "administrator sign-in required", None
    if not WEB.get("admin_view") and (email != admin_addr or gateway.auth_url()):
        try:
            sign_in(email)
        except Refused as e:
            if email != admin_addr:
                return str(e), None
    with WEB["login"]:
        tries.clear()
    return None, email


@cache
def page_template() -> str:
    """Assemble the inline page once, leaving dynamic values for each response."""
    assets = files("jiglib").joinpath("web")
    html = assets.joinpath("index.html").read_text(encoding="utf-8")
    for marker, name in (("__STYLE__", "style.css"), ("__SCRIPT__", "app.js")):
        content = assets.joinpath(name).read_text(encoding="utf-8")
        html = html.replace(marker, content.removesuffix("\n"))
    return html


def page(nonce: str) -> str:
    mode = access_mode()
    dom = gateway.domain()
    admin_addr = gateway.admin_email()
    placeholder = f"user@{dom}" if dom else "you@example.com"
    return (page_template()
            .replace("__NONCE__", nonce, 1)
            .replace("__ACCESS__", mode, 1)
            .replace("__PLACEHOLDER__", placeholder)
            .replace("__DOMAIN__", dom)
            .replace('"__ADMIN__"', json.dumps(admin_addr).replace("<", "\\u003c")))


def byte_range(header, size):
    if header is None:
        return 0, size
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", header.strip(), re.I)
    if not match or not any(match.groups()):
        return None
    first, last = match.groups()
    if first:
        start, end = int(first), min(size, int(last) + 1) if last else size
    else:
        start, end = max(0, size - int(last)), size
    return (start, end) if start < end else None


class Web(BaseHTTPRequestHandler):
    hosts = None

    def log_message(self, *_):
        pass

    def reply(self, code, body, nonce=None, cookie=None):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8" if nonce else "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if cookie is not None:
            self.send_header("Set-Cookie", f"{web_cookie()}={cookie}; Path=/; HttpOnly; SameSite=Lax; Max-Age={14 * 86400 if cookie else 0}")
        if nonce:
            self.send_header("X-Jig-Version", IDENTITY)
            self.send_header("Content-Security-Policy", f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
                                                        "connect-src 'self'; img-src data:; media-src 'self'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def session(self):
        prefix = web_cookie() + "="
        token = next((c[len(prefix):].strip('"') for c in map(str.strip, (self.headers.get("Cookie") or "").split(";"))
                      if c.startswith(prefix)), "")
        with WEB["login"]:
            hit = web_sessions().get(hashlib.sha256(token.encode()).hexdigest()) if token else None
        return (token, hit) if session_active(hit, time.time()) else (None, None)

    def ensure_local_session(self):
        """Issue an HttpOnly CSRF-protected session automatically in loopback single-user mode."""
        token = secrets.token_urlsafe(32)
        session = {"email": "local", "csrf": secrets.token_urlsafe(24), "expires": time.time() + 14 * 86400}
        with WEB["login"]:
            web_sessions()[hashlib.sha256(token.encode()).hexdigest()] = session
            web_saved()
        return token, session

    def visible(self, email, root):
        return next((r for r in web_missions(email) if str(r) == root), None)

    def send_file(self, root, rel, inline):
        mime = MOVIES.get(Path(rel).suffix.lower())
        try:
            path = root / rel
            if rel not in web_tree(root) or inline and not mime or path.resolve() != root.resolve() / rel or not path.is_file():
                raise FileNotFoundError
            data = path.open("rb")
        except (OSError, ValueError, RuntimeError):
            return self.reply(404, {"ok": False, "error": "no such file"})
        with data:
            size = os.fstat(data.fileno()).st_size
            header = self.headers.get("Range") if inline else None
            bounds = byte_range(header, size)
            if bounds is None:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = bounds
            data.seek(start)
            self.send_response(206 if header else 200)
            if header:
                self.send_header("Content-Range", f"bytes {start}-{end-1}/{size}")
            if inline:
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            else:
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(path.name)}")
            self.send_header("Content-Type", mime if inline else "application/octet-stream")
            self.send_header("Content-Length", str(end - start))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            remaining = end - start
            while remaining and (chunk := data.read(min(remaining, 1 << 20))):
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_GET(self):
        if self.hosts is not None and self.headers.get("Host") not in self.hosts:
            return self.reply(403, {"ok": False, "error": "forbidden"})
        url = urlsplit(self.path)
        if url.path == "/":
            nonce = secrets.token_urlsafe(16)
            return self.reply(200, page(nonce), nonce)
        token, me = self.session()
        if url.path == "/api/me" and not me and local_auto_mode():
            token, me = self.ensure_local_session()
        if url.path == "/api/download" and not (me and self.visible(me["email"], parse_qs(url.query).get("root", [""])[0])):
            self.send_response(302)
            self.send_header("Location", "/#/dl/" + quote(parse_qs(url.query).get("root", [""])[0], safe=""))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if url.path.startswith("/api/") and not me:
            return self.reply(401, {"ok": False, "error": "sign in"})
        if url.path == "/api/me":
            return self.reply(200, {"ok": True, "csrf": me["csrf"], **web_me(me["email"])}, cookie=token)
        if url.path == "/api/settings":
            if WEB.get("admin_view") or not is_privileged(me["email"]):
                return self.reply(403, {"ok": False, "error": "administrator access required"})
            return self.reply(200, {"ok": True, "config": config.public(), "diagnostics": config.diagnostics()})
        if url.path in ("/api/tree", "/api/file", "/api/download"):
            q = parse_qs(url.query)
            root = self.visible(me["email"], q.get("root", [""])[0])
            if not root:
                return self.reply(404, {"ok": False, "error": "no such wish"})
            if url.path == "/api/tree":
                return self.reply(200, {"ok": True, **web_index(root)})
            if url.path == "/api/file" and (q.get("raw") or q.get("media")):
                with self.server.transfers:
                    return self.send_file(root, q.get("path", [""])[0], inline=not q.get("raw"))
            if url.path == "/api/file":
                offset = q.get("offset", ["0"])[0]
                return self.reply(200, web_file(root, q.get("path", [""])[0], int(offset) if offset.isdigit() else 0))
            with self.server.transfers, web_zip(root) as data:
                size = data.seek(0, 2)
                data.seek(0)
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition", f'attachment; filename="{quote(root.name)}.zip"')
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                shutil.copyfileobj(data, self.wfile)
            return
        if url.path == "/api/state":
            with WEB["read"]:
                selected = parse_qs(url.query).get("root", [""])[0]
                missions, mission, owners = [], None, load(runtime.OWNERS, {})
                for root in web_missions(me["email"], owners):
                    who = owners.get(str(root)) or {}
                    try:
                        snapshot = web_snapshot(root, who)
                        missions.append(snapshot[0])
                        if str(root) == selected:
                            mission = web_mission(root, snapshot, who)
                    except OSError as e:
                        print(f"jig: cannot read {root}: {e}", flush=True)
                state = {"ok": True, "now": time.time(), "missions": missions, "mission": mission}
            return self.reply(200, state)
        self.reply(404, {"ok": False, "error": "not found"})

    def deny_post(self, size, reason):
        left = min(max(size, 0), 64 << 20)
        while left > 0 and (chunk := self.rfile.read(min(left, 1 << 16))):
            left -= len(chunk)
        return self.reply(403, {"ok": False, "error": reason})

    def upload(self, size):
        _, me = self.session()
        if not me or not secrets.compare_digest(self.headers.get("X-Jig-Token", "").encode(), me["csrf"].encode()):
            return self.deny_post(size, "sign in again")
        if not 0 < size <= UPLOAD_MAX:
            self.close_connection = True
            return self.reply(413, {"ok": False, "error": f"the project must be a zip of at most {UPLOAD_MAX >> 30} GB"})
        with self.server.transfers:
            error, uid = web_upload(me["email"], self.rfile, size)
        self.close_connection = bool(error)
        return self.reply(200, {"ok": not error, "error": error, "id": uid})

    def login(self, body):
        session = {}
        error, email = web_login(body, self.client_address[0], session=session)
        if error:
            return self.reply(200, {"ok": False, "error": error, "password": email_of(body.get("email")) == gateway.admin_email()})
        token = secrets.token_urlsafe(32)
        session.update(email=email, csrf=secrets.token_urlsafe(24), expires=time.time() + 14 * 86400)
        if not session_active(session, time.time()):
            return self.reply(200, {"ok": False, "error": "administrator settings changed; sign in again", "password": True})
        with WEB["login"]:
            web_sessions()[hashlib.sha256(token.encode()).hexdigest()] = session
            web_saved()
        return self.reply(200, {"ok": True}, cookie=token)

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = -1
        if self.hosts is not None and self.headers.get("Host") not in self.hosts:
            return self.deny_post(size, "forbidden")
        if WEB.get("admin_view") and path not in ("/api/login", "/api/logout"):
            return self.deny_post(size, "read-only administrator view")
        if path == "/api/upload":
            return self.upload(size)
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self.deny_post(size, "forbidden")
        if not 0 <= size <= 1_000_000:
            return self.reply(413, {"ok": False, "error": "too large"})
        body = parse(self.rfile.read(size))
        body = body if isinstance(body, dict) else {}
        if path == "/api/login":
            return self.login(body)
        token, me = self.session()
        if not me or not secrets.compare_digest(self.headers.get("X-Jig-Token", "").encode(), me["csrf"].encode()):
            return self.reply(403, {"ok": False, "error": "sign in again"})
        email, root, error, note = me["email"], None, None, None
        if path == "/api/logout":
            with WEB["login"]:
                web_sessions().pop(hashlib.sha256(token.encode()).hexdigest(), None)
                web_saved()
            return self.reply(200, {"ok": True}, cookie="")
        if path == "/api/settings":
            if not is_privileged(email):
                return self.reply(403, {"ok": False, "error": "administrator access required"})
            with WEB["act"]:
                err, updated = config.update(body)
                if not err:
                    gateway.OWN.clear()
            if err:
                return self.reply(200, {"ok": False, "error": err})
            return self.reply(200, {"ok": True, "config": updated, "diagnostics": config.diagnostics()})
        if path == "/api/settings/test-webhook":
            if not is_privileged(email):
                return self.reply(403, {"ok": False, "error": "administrator access required"})
            err = runner.send_test_notification(url=body.get("webhook_url"), fmt=body.get("webhook_format"))
            return self.reply(200, {"ok": not err, "error": err})
        if path == "/api/start":
            error, root = web_new(email, body)
        else:
            with WEB["act"]:
                if path in ("/api/stop", "/api/resume", "/api/goal", "/api/delete"):
                    root = self.visible(email, str(body.get("root") or ""))
                    if not root:
                        error = "no such wish"
                    elif path == "/api/delete":
                        with WEB["read"]:
                            error, note = web_delete(root)
                    elif path == "/api/stop":
                        error = web_stop(root)
                        if not error:
                            say(root, f"cancelled from the dashboard by {email}")
                    elif path == "/api/resume":
                        error = "this wish is fulfilled; set a new goal" if web_status(root, goal_log(root)) == "met" \
                            else web_start(root)
                    else:
                        error = web_goal(root, body)
                else:
                    return self.reply(404, {"ok": False, "error": "not found"})
        self.reply(200, {"ok": not error, "error": error, "note": note, "root": str(root) if root else None})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32
    connections = threading.BoundedSemaphore(32)
    transfers = threading.BoundedSemaphore(3)
    next_cleanup = 0

    def process_request(self, request, client_address):
        request.settimeout(45)
        if not self.connections.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.0 503 Busy\r\nRetry-After: 3\r\nContent-Length: 0\r\n\r\n")
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()

    def service_actions(self):
        if WEB.get("admin_view"):
            return
        with CACHE_LOCK:
            runners = WEB.get("runners", {})
            for pid, proc in list(runners.items()):
                if proc.poll() is not None:
                    del runners[pid]
        if time.monotonic() >= self.next_cleanup:
            self.next_cleanup = time.monotonic() + 300
            if UPLOADS.is_dir():
                expire_uploads()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


def listen(host, port):
    Server.allow_reuse_address = os.name != "nt"
    Server.address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
    for p in [port] if port else [*range(8765, 8775), 0]:
        try:
            return Server((host, p), Web)
        except OSError as e:
            error = e
    raise SystemExit(f"jig: cannot listen on {host}:{port or 'any port'} ({error}); pick another with --port")


def dashboard_address(host):
    if host not in ("0.0.0.0", "::", ""):
        return host
    try:
        target = urlsplit(gateway.gateway_url()).hostname or "192.0.2.1"
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((target, 80))
            return probe.getsockname()[0]
    except OSError:
        return platform.node()


def announce_dashboard(root, port, local, url, identity, *, open_browser=True):
    try:
        private(runtime.HOME / "dashboard.url", url)
    except OSError:
        pass
    print(f"jig dashboard: {url}  (Ctrl+C quits it; wishes keep running)", flush=True)
    if local and local_auto_mode():
        print(f"  local single-user mode (no sign-in required); wishes go to {workspace_root() / '<name>'}", flush=True)
        print("  other accounts on this machine can reach it too; if it is shared, run --set-admin-password first", flush=True)
    elif local:
        print(f"  this machine only; admin: {identity}; serve to a team with --host 0.0.0.0", flush=True)
    else:
        print(f"  team dashboard on {url}; open port {port} in the firewall if colleagues cannot connect", flush=True)
        extra = f"; team auth: {gateway.auth_url()}" if gateway.auth_url() else ""
        print(f"  admin: {identity}{extra}; workspace: {workspace_root()}", flush=True)
    if local and open_browser:
        webbrowser.open(url + (f"#/m/{quote(str(root), safe='')}" if root else ""))


def web(root, port, host, *, admin_view=False, open_browser=True):
    if admin_view and host != "127.0.0.1":
        raise SystemExit("jig: the read-only administrator view only listens on 127.0.0.1")
    local = host in ("127.0.0.1", "localhost", "::1")
    enabled = web_password() is not None
    if admin_view and not enabled:
        raise SystemExit("jig: administrator sign-in is disabled; run --set-admin-password first")
    if not local and not enabled and not gateway.auth_url():
        raise SystemExit("jig: refusing to serve unauthenticated on a network interface; run --set-admin-password or configure auth_url first")
    try:
        page_template()
    except (OSError, UnicodeError) as e:
        raise SystemExit(f"jig: incomplete installation: cannot read dashboard assets in jiglib/web ({e}); reinstall jig") from e
    WEB.update(root=root, admin_view=admin_view, local_only=local, sessions=None, prune_sessions=0)
    server = listen(host, port)
    closed = threading.Event()
    try:
        port = server.server_address[1]
        Web.hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"} if local else None
        address = ("::1" if host == "::1" else "127.0.0.1") if local else dashboard_address(host)
        url = f"http://[{address}]:{port}/" if ":" in address else f"http://{address}:{port}/"
        if admin_view:
            print(f"jig administrator view (read-only): {url}  (Ctrl+C quits it)", flush=True)
        else:
            announce_dashboard(root, port, local, url, gateway.admin_email() if enabled else "disabled", open_browser=open_browser)
            threading.Thread(target=keep_resumed, args=(closed,), daemon=True).start()
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        closed.set()
        server.server_close()
    return 0
