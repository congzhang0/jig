"""Runtime state and I/O shared by jig's runner and dashboard."""

import hashlib
import json
import os
import random
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, wait
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

SESSION_TIMEOUT = 7200
WORKERS = min(8, os.cpu_count() or 1)  # checks running side by side
KEPT = {}  # the lock, the goal, and the notes, log and checks as they were before the session
STATE = {}  # what jig is doing now, for the dashboard: .jig/state.json
SHOWING = threading.Lock()  # checks report their results from several threads
STOP = threading.Event()  # jig is stopping: commands still running in other threads are killed
SANDBOX = None  # the prefix that gives a mission's commands their own process view, once probed
HOME = Path.home() / ".jig"
MISSIONS = HOME / "missions"  # every project folder a mission ran in: the dashboard lists them
OWNERS = HOME / "owners.json"  # who started each mission from the dashboard, and on which model; kept out of the project, where sessions write
AUX_SLOTS = min(16, max(4, os.cpu_count() or 1))  # across runners using this HOME, not inside a model client
sessions_left = sys.maxsize  # --max-sessions is shared across rounds, even after a fault
NOTIFY_LOG = ("sent notification", "could not send notification")


if os.name == "nt":  # a job object holds a process and everything it starts: nothing it leaves running survives it, or survives jig
    import ctypes, msvcrt
    K32 = ctypes.WinDLL("kernel32", use_last_error=True)
    K32.CreateJobObjectW.restype = ctypes.c_void_p
    K32.SetInformationJobObject.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    K32.AssignProcessToJobObject.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    KILL_ON_CLOSE = struct.pack("16xI124x" if sys.maxsize > 2 ** 32 else "16xI92x", 0x2000)  # a JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    K32.TerminateJobObject.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    K32.CloseHandle.argtypes = (ctypes.c_void_p,)
    K32.CreateFileW.argtypes = (ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p)
    K32.CreateFileW.restype = ctypes.c_void_p
    K32.GetFileInformationByHandleEx.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint)
else:
    import fcntl


def sandbox():
    """Linux with bubblewrap: a command sees only its own processes, so its `pkill -f` cannot stop jig or another mission.
    Where that is unavailable (or refused, as inside such a view already) commands run directly."""
    global SANDBOX
    if SANDBOX is None:
        prefix = []
        if sys.platform.startswith("linux") and (bwrap := shutil.which("bwrap")):
            prefix = [bwrap, "--unshare-pid", "--die-with-parent", "--dev-bind", "/", "/", "--proc", "/proc", "--"]
            try:
                subprocess.run([*prefix, "true"], check=True, capture_output=True, timeout=30)
            except (OSError, subprocess.SubprocessError):
                prefix = []
        SANDBOX = prefix
    return SANDBOX


def run(cmd, cwd, timeout, stdin="", env=None, *, on_line=None):
    """Keep a bounded tail or consume complete lines as they arrive. A timeout returns None, not the kill status."""
    own = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    try:
        proc = subprocess.Popen([*sandbox(), *cmd], cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", **own)
    except OSError as e:  # e.g. harness binary missing for a moment while it updates itself
        return 1, f"cannot start {cmd[0]}: {e}"
    job = K32.CreateJobObjectW(None, None) if os.name == "nt" else None
    if job and not (K32.SetInformationJobObject(job, 9, KILL_ON_CLOSE, len(KILL_ON_CLOSE)) and K32.AssignProcessToJobObject(job, int(proc._handle))):
        K32.CloseHandle(job)
        job = None
    out, errors = [], []

    def pump():  # only the end is kept: a command that floods its output must not exhaust memory
        with proc.stdout as stream:
            if on_line:
                limit = 4 << 20
                skipping = False
                for line in iter(lambda: stream.readline(limit), ""):
                    # Never interpret a fragment of an oversized event as a receipt or terminal result.
                    more = len(line) == limit and not line.endswith("\n")
                    if not (skipping or more or errors):
                        try:
                            on_line(line)
                        except Exception as e:
                            errors.append(e)  # keep draining the pipe, fail on the caller's thread
                    skipping = more
                return
            blocks = 64 if ("--output-format" in cmd or "--json" in cmd or "--format" in cmd) else 2
            for chunk in iter(lambda: stream.read(65536), ""):
                out.append(chunk)
                del out[:-blocks]

    def feed():  # from a thread: a command that never reads its input must still time out
        try:
            with proc.stdin as stream:
                stream.write(stdin)
        except OSError:
            pass

    reader = threading.Thread(target=pump, daemon=True)
    writer = threading.Thread(target=feed, daemon=True)
    deadline, rc = time.monotonic() + timeout, None
    try:
        reader.start()
        writer.start()
        while rc is None and time.monotonic() < deadline and not STOP.is_set():  # short waits: on Windows Ctrl+C gets through only between them
            try:
                rc = proc.wait(min(1, max(0, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                pass
    finally:  # a leftover still holding the output pipe would otherwise keep the reader waiting
        try:
            if job:
                K32.TerminateJobObject(job, 1)
                K32.CloseHandle(job)
            elif os.name != "nt":
                os.killpg(proc.pid, signal.SIGKILL)
            elif proc.poll() is None:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if proc.poll() is None:
            proc.kill()
        proc.wait()  # reap the child even on interrupt, timeout or STOP
        for thread, pipe in ((writer, proc.stdin), (reader, proc.stdout)):
            if thread.ident is None:
                pipe.close()
            else:
                thread.join(10)
    if errors:
        raise errors[0]
    if reader.is_alive() or writer.is_alive():
        return None, ""
    return rc, ("".join(out) if rc is not None else "")


def collect(jobs):
    """Yield finished jobs immediately; keep the coordinator interruptible on Windows."""
    remaining = set(jobs)
    try:
        while remaining:
            finished, remaining = wait(remaining, 1, return_when=FIRST_COMPLETED)
            yield from finished
    except (KeyboardInterrupt, SystemExit):  # Ctrl+C or SIGTERM
        STOP.set()
        raise


# Mission state, locks and snapshots.
def read(p):
    for _ in range(50):
        try:
            return p.read_text(encoding="utf-8", errors="replace").strip()
        except FileNotFoundError:  # a queued goal or a verdict can be claimed just as the dashboard reads it
            return ""
        except PermissionError:  # Windows: the file is being replaced (os.replace) this instant
            time.sleep(0.02)
    return p.read_text(encoding="utf-8", errors="replace").strip() if p.exists() else ""


def private_dir(p):
    """Create a folder, and any missing parent, that only this account can open."""
    if not p.parent.is_dir():
        private_dir(p.parent)
    p.mkdir(mode=0o700, exist_ok=True)


def own_temp(path):
    """Claim a predictable name in the shared temp folder. Never follow a link or use another account's folder."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        st = os.lstat(path)
        if not stat.S_ISDIR(st.st_mode) or hasattr(os, "getuid") and st.st_uid != os.getuid():
            raise OSError(f"{path} belongs to another account or is not a folder; remove it or set TMPDIR") from None
        os.chmod(path, 0o700)


def empty_temp(path):
    """Clear the mission's temp folder but keep the folder, so no other account can take its name."""
    try:
        entries = list(os.scandir(path))
    except OSError:
        entries = []
    for entry in entries:
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path, ignore_errors=True)
        else:
            try:
                os.unlink(entry.path)
            except OSError:
                pass
    own_temp(path)


def clear_path(p):
    """Remove a link, folder or special file standing where jig keeps a record; never follow the link."""
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    elif os.path.lexists(p) and (p.is_symlink() or not p.is_file()):
        p.unlink()


def write(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def parse(line):
    try:
        return json.loads(line)
    except ValueError:
        return None


def show(root, **now):
    with SHOWING:
        STATE.update(now, pid=os.getpid())
        p = root / ".jig" / "state.json"
        try:  # whole or not at all: the dashboard never reads half a file
            write(p.with_name("state.json.tmp"), json.dumps(STATE))
            os.replace(p.with_name("state.json.tmp"), p)
        except OSError:  # a reader holding the file for a moment (Windows)
            pass


def register(root):
    try:
        if str(root) not in read(MISSIONS).splitlines():
            private_dir(MISSIONS.parent)
            with MISSIONS.open("a", encoding="utf-8") as f:  # appended, so two jigs starting at once cannot drop each other's line
                f.write(f"{root}\n")
    except OSError:
        pass


def private(p, text):
    """Write a file only this account can read (keys, sign-ins, config), whole or not at all."""
    private_dir(p.parent)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write(text)
    try:
        os.replace(tmp, p)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def load(p, default):
    d = parse(read(p)) if p.exists() else None
    return d if isinstance(d, type(default)) else default


def owner_of(root):
    return load(OWNERS, {}).get(str(root)) or {}


def set_owner(root, **info):
    owners = load(OWNERS, {})
    owners[str(root)] = {**(owners.get(str(root)) or {}), **info}
    private(OWNERS, json.dumps(owners, indent=1))


def goal_queue(root):
    """User input waits outside the project so a running session cannot overwrite it when it restores goal.md."""
    return HOME / "run" / (hashlib.sha256(os.fsencode(root)).hexdigest() + ".next")


def pending_goal(root):
    queue = goal_queue(root)
    return read(queue) or read(queue.with_suffix(".applying"))


def stop_marker(root):
    """A user's Stop, written before the signal, so no resumer takes it for a service restart or a stray kill."""
    return goal_queue(root).with_suffix(".stop")


def retry_delay(root, seconds, stop=None):
    """A goal revision or a Stop need not wait out a backoff. Jittered: many wishes share one gateway."""
    deadline = time.monotonic() + seconds * random.uniform(0.8, 1.2)
    while (left := deadline - time.monotonic()) > 0:
        if STOP.is_set() or (stop is not None and stop.is_set()) or pending_goal(root):
            break
        time.sleep(min(left, 1))


@contextmanager
def auxiliary(root, budget=None, *, optional=False, render=0):
    """Short-lived OS locks. A crash releases the lease; don't queue speculative work before the maker. render: media job slots."""
    folder = HOME / "run"
    private_dir(folder)
    while not STOP.is_set() and not (budget and budget.is_set()) and not pending_goal(root):
        for i in range(render or AUX_SLOTS):
            with (folder / (f"render-{i}.lock" if render else f"worker-{i}.lock")).open("a+b") as handle:
                try:
                    handle.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except (BlockingIOError, PermissionError):
                    continue
                yield not (STOP.is_set() or budget and budget.is_set() or pending_goal(root))
                return
        if optional or STOP.wait(0.25):
            break
    yield False


def say(root, msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(msg.splitlines())}"
    (root / ".jig").mkdir(parents=True, exist_ok=True)
    with (root / ".jig" / "log.md").open("a+b") as f:
        if f.tell():  # a truncated or manually edited last line must not swallow the next goal boundary
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(os.linesep.encode())
        f.write((line + os.linesep).encode("utf-8"))
    try:
        print(line, file=sys.stderr, flush=True)
    except OSError:  # the console or pipe it was started with is gone: the log has it
        pass


def lock(root):
    """One jig per project folder until the runner closes the file or exits."""
    f = open(root / ".jig" / "lock", "a+")
    for _ in range(20):  # the dashboard holds it for an instant whenever it looks whether the mission runs
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1) if os.name == "nt" else fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            time.sleep(0.1)
    f.close()
    raise SystemExit("jig: this wish is already running")


@contextmanager
def starting(root):
    """One start or delete of a wish at a time, across dashboards: a resume must not swallow a new goal sent at the same moment."""
    path = goal_queue(root).with_suffix(".starting")
    private_dir(path.parent)
    with path.open("a+b") as handle:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1) if os.name == "nt" else fcntl.flock(handle, fcntl.LOCK_EX)
        yield  # closing the file releases it


def running(root):
    """Whether a jig holds the mission's lock (taken and given back at once)."""
    p = root / ".jig" / "lock"
    if not os.path.exists(p):
        return False
    try:
        f = open(p, "a+")
    except PermissionError:  # a session made its folder read-only
        f = open(p, "rb")
    with f:
        try:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f, fcntl.LOCK_UN)
        except OSError:
            return True
    return False


class Snapshot:
    """One private spool, not a second in-memory copy of every fixture and the entire history."""

    def __init__(self, paths):
        self.files = {}
        self.data = tempfile.SpooledTemporaryFile(max_size=256 << 10)
        try:
            for path in paths:
                if not path.is_file():
                    continue
                start, digest = self.data.tell(), hashlib.sha256()
                with path.open("rb") as f:
                    for block in iter(lambda: f.read(128 << 10), b""):
                        digest.update(block)
                        self.data.write(block)
                self.files[path] = start, self.data.tell() - start, digest.digest()
        except BaseException:
            self.close()
            raise

    def restore(self, path, *, destination=None):
        start, size, _ = self.files[path]
        path = destination or path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.data.seek(start)
        clear_path(path)
        path.unlink(missing_ok=True)  # a new file: the old one may be read-only or hard-linked to a project file
        with path.open("wb") as f:
            while size:
                block = self.data.read(min(size, 128 << 10))
                if not block:
                    raise OSError("incomplete snapshot")
                f.write(block)
                size -= len(block)

    def close(self):
        self.data.close()


def keep(root):
    """Put back the notes, log and checks that a stray `rm -rf` or `git clean -x` wiped, then remember how they look now."""
    jig = root / ".jig"
    old = KEPT.get("files")
    if not (jig / ".gitignore").exists():
        if old:
            for f in old.files:
                if not f.exists():
                    old.restore(f)
        write(jig / ".gitignore", "*\n")
        say(root, "the .jig folder was wiped: put back as it was before the session")
    if not (jig / "lock").exists():  # the lock held is on a deleted file now: take the new one, or a second jig could start here
        previous = KEPT.get("lock")
        KEPT["lock"] = lock(root)
        if previous:
            previous.close()
    KEPT["files"] = Snapshot([jig / "notes.md", jig / "log.md", jig / "kind", jig / "brief.json", *(jig / "checks").rglob("*")])
    if old:
        old.close()


# Incremental log and transcript counters.
def file_version(path, st):
    """The preview and verification badge need the same change signal, independent of size and mtime."""
    changed = st.st_ctime_ns
    if os.name == "nt":  # st_ctime can still be creation time; an editor can preserve mtime and size
        # Read attributes only, sharing reads, writes and deletes. Never create or lock a project file.
        handle = K32.CreateFileW(os.fspath(path), 0x80, 7, None, 3, 0, None)
        if handle == ctypes.c_void_p(-1).value:
            return None
        try:
            basic = (ctypes.c_longlong * 5)()  # FILE_BASIC_INFO: four times, then attributes and padding
            ok = K32.GetFileInformationByHandleEx(handle, 0, ctypes.byref(basic), ctypes.sizeof(basic))
        finally:
            K32.CloseHandle(handle)
        changed = basic[3] if ok else 0  # ChangeTime, not LastWriteTime
    if changed:
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, changed
    return None


def records(stream, *, complete=False):
    """Bound single records too. Leave a partial JSONL line for the next refresh."""
    limit = 4 << 20
    while line := stream.readline(limit):
        if len(line) == limit and not line.endswith(b"\n"):
            while line and not line.endswith(b"\n"):
                line = stream.readline(limit)
            continue  # never parse an arbitrary suffix of an oversized record
        if complete and not line.endswith(b"\n"):
            stream.seek(-len(line), os.SEEK_CUR)
            break
        yield line.decode("utf-8", "replace").rstrip("\r\n")


class Tail:
    """Follow an append-only file without holding it open. Detect replacement, truncation and regrowth."""
    complete = False

    def __init__(self, path):
        self.path, self.version, self.pos, self.anchor = path, None, 0, b""
        self.reset()

    def update(self):
        try:
            with self.path.open("rb") as f:
                st = os.fstat(f.fileno())
                version = file_version(self.path, st)
                if version and version == self.version:
                    return self
                if self.pos:
                    f.seek(self.pos - len(self.anchor))
                    if (not version or not self.version or version[:2] != self.version[:2] or st.st_size <= self.pos
                            or not self.anchor.endswith(b"\n") or f.read(len(self.anchor)) != self.anchor):
                        self.reset()
                        f.seek(0)
                for line in records(f, complete=self.complete):
                    self.consume(line)
                self.pos, self.version = f.tell(), version
                f.seek(max(0, self.pos - 128))
                self.anchor = f.read(min(self.pos, 128))
        except FileNotFoundError:
            self.__init__(self.path)
        except OSError:
            self.version = None  # a concurrent writer; re-read rather than count a partial batch twice
        return self


def count_event(counts, text):
    if text.startswith(("build:", "review (")):
        counts["sessions"] += 1
    elif text.startswith("panel ("):
        if m := re.match(r"panel \(\w+\): (\d+) reports", text):
            counts["reports"] += int(m[1])
    else:
        return
    for m in re.finditer(r"\b(\d+) tokens, (\d+) requests\b", text.rsplit(" [", 1)[-1]):
        counts["tokens"] += int(m[1])
        counts["requests"] += int(m[2])


class GoalLog(Tail):
    """Keep the visible tail, but count the entire current goal, not just its last 3,000 events."""

    def reset(self):
        self.lines, self.chars = deque(), 0
        self.first = self.last_event = self.completion = ""
        self.usage = dict(sessions=0, reports=0, requests=0, tokens=0)

    def consume(self, line):
        event = line[20:]
        if event.startswith("new goal:"):
            self.reset()  # even an identical goal issued in the same second is a new boundary
        if not self.lines:
            self.first = line[:19]
        if not event.startswith(NOTIFY_LOG):
            self.last_event = event[:100]
        if event.startswith("goal met: "):
            self.completion = line[:500]
        count_event(self.usage, event)
        line = line[:65536]
        self.lines.append(line)
        self.chars += len(line)
        while len(self.lines) > 3000 or self.chars > 1_000_000:
            self.chars -= len(self.lines.popleft())

    def __len__(self):
        return len(self.lines)

    def __getitem__(self, key):
        return list(self.lines)[key] if isinstance(key, slice) else self.lines[key]


def goal_log(root):
    return GoalLog(root / ".jig" / "log.md").update()


def totals(log):
    if isinstance(log, GoalLog):
        return log.usage.copy()
    counts = dict(sessions=0, reports=0, requests=0, tokens=0)
    for line in log:
        count_event(counts, line[20:])
    return counts


def recorded_reviews(log):
    """Older versions had different acceptance targets; do not assume today's count for them."""
    event = log.completion[20:] if isinstance(log, GoalLog) else next((s[20:] for s in reversed(log) if s[20:].startswith("goal met: ")), "")
    match = re.search(r"\b(\d+) acceptance reviews?", event)
    return int(match[1]) if match else 0


def goal_met(log):
    """Only jig's completion event counts, never a phrase in a goal, a model error or a notification."""
    if isinstance(log, GoalLog):
        return log.last_event.startswith("goal met: ")
    last = next((line[20:] for line in reversed(log) if not line[20:].startswith(NOTIFY_LOG)), "")
    return last.startswith("goal met: ")


def event_time(line):
    return log_time(line[:19])


@lru_cache(maxsize=4096)
def log_time(stamp):
    try:
        return time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None


def transcripts(sid):
    """Transcript JSONL files for a session, delegated to the active harness."""
    from . import harness
    return harness.current().transcripts(sid)


class Usage:
    """Exact last value per response, including late corrections. Spill long sessions to a private temporary database."""

    def __init__(self):
        self.recent, self.db = {}, None
        self.requests = self.tokens = 0

    def add(self, key, value=0):
        if not isinstance(key, str) or not key:
            return
        if self.db is None and len(self.recent) >= 2048:
            import sqlite3
            # Dashboard requests take turns under WEB['read'], not necessarily on the same thread.
            self.db = sqlite3.connect("", check_same_thread=False)
            self.db.execute("PRAGMA cache_size=-256")
            self.db.execute("CREATE TABLE usage (id TEXT PRIMARY KEY, n INTEGER) WITHOUT ROWID")
            self.db.executemany("INSERT INTO usage VALUES (?, ?)", self.recent.items())
            self.recent.clear()
        if self.db is None:
            old = self.recent.get(key)
            self.recent[key] = value
        else:
            row = self.db.execute("SELECT n FROM usage WHERE id=?", (key,)).fetchone()
            old = row[0] if row else None
            self.db.execute("INSERT OR REPLACE INTO usage VALUES (?, ?)", (key, value))
        self.requests += old is None
        self.tokens += value - (old or 0)

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def __del__(self):
        self.close()


def requests(sid):
    """Model requests a session made, its subagents' included (a response spans several transcript lines with one id)."""
    ids = Usage()
    try:
        for f in transcripts(sid):
            with f.open("rb") as lines:
                for d in map(parse, records(lines)):
                    if isinstance(d, dict) and d.get("type") == "assistant" and isinstance(d.get("message"), dict):
                        ids.add(d["message"].get("id"))
    except OSError:
        pass
    finally:
        ids.close()
    return ids.requests
