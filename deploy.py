"""Stage an immutable jig.pyz and optionally select it on a managed POSIX host.

This operator tool can run over SSH on stdin. It is not needed by jig. It never
stops a process, writes service configuration or reloads a service manager.
"""

import argparse
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if path.is_symlink() or not path.is_dir() or (os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o022)):
        raise ValueError(f"need an owned directory not writable by others: {path}")


def checked_bytes(path: Path, digest: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"expected a regular archive: {path}")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"SHA-256 mismatch: {path}")
    return data


def receipt(digest: str) -> bytes:
    return f"{digest}  jig.pyz\n".encode("ascii")


def smoke(app: Path, digest: str) -> None:
    # Only execute after matching an independently supplied digest. No inherited jig or model settings.
    checked_bytes(app, digest)
    sidecar = app.with_name("jig.pyz.sha256")
    if sidecar.is_symlink() or not sidecar.is_file() or sidecar.read_bytes() != receipt(digest):
        raise ValueError(f"missing or incorrect checksum file: {sidecar}")
    if os.name == "posix":
        for path in (app, sidecar):
            info = path.lstat()
            if info.st_uid != os.getuid() or info.st_mode & 0o777 != 0o400 or info.st_nlink != 1:
                raise ValueError(f"need an owned read-only release file: {path}")
    with TemporaryDirectory() as home:
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE") if k in os.environ}
        env.update(HOME=home, USERPROFILE=home, CLAUDE_CONFIG_DIR=home)
        result = subprocess.run([sys.executable, "-I", "-B", "-S", str(app.resolve()), "--self-test"],
                                env=env, cwd=home, capture_output=True, text=True, timeout=30, check=True)
    if not result.stdout.strip().endswith(f"(pyz:{digest[:12]}): self-test OK"):
        raise ValueError("unexpected self-test or build identity")
    print(result.stdout.strip())


def stage(prefix: Path, digest: str, source: Path | None = None) -> Path:
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("supply the full trusted SHA-256, not the short build ID")
    location = prefix.resolve()
    if location != prefix.absolute() or ".jig" in location.parts or any(
            (folder / ".jig/goal.md").exists() for folder in (location, *location.parents)):
        raise ValueError("install at a real path outside projects and their records")
    data = checked_bytes(source, digest) if source else None
    releases = prefix / "releases"
    private_dir(prefix)
    private_dir(releases)
    app = releases / digest / "jig.pyz"
    if os.path.lexists(app.parent):
        private_dir(app.parent)
        smoke(app, digest)  # identical re-installs are safe; never repair in place
    else:
        if data is None:
            raise ValueError("unknown release; stage it with --from first")
        with TemporaryDirectory(dir=releases) as tmp:
            folder = Path(tmp) / "candidate"
            private_dir(folder)
            candidate = folder / app.name
            for path, payload in ((candidate, data), (folder / "jig.pyz.sha256", receipt(digest))):
                path.write_bytes(payload)
                if os.name == "posix":
                    path.chmod(0o400)
            smoke(candidate, digest)
            folder.rename(app.parent)
    return app


def select(app: Path) -> None:
    """Switch one relative link, retaining every version for rollback by digest."""
    prefix = app.parents[2]
    current = prefix / "jig.pyz"
    target = app.relative_to(prefix)
    previous = None
    if os.path.lexists(current):
        if not current.is_symlink() or not re.fullmatch(r"releases/[0-9a-f]{64}/jig\.pyz", os.readlink(current)):
            raise ValueError(f"refusing to replace an unmanaged entry: {current}")
        previous = current.readlink()
        if previous == target:
            return
    with TemporaryDirectory(dir=prefix) as tmp:
        link = Path(tmp) / current.name
        link.symlink_to(target)
        link.replace(current)
    print(f"Selected {current} -> {target}")
    if previous:
        print(f"Previous SHA-256: {previous.parent.name}")


def prepare_unit(prefix: Path, name: str) -> Path:
    """Prepare a drop-in OUTSIDE systemd for a conventional ~/jig source installation."""
    if prefix != Path.home() / "jig" or not re.fullmatch(r"jig(?:-[a-zA-Z0-9_-]+)?\.service", name):
        raise ValueError("unit plans require a jig user service installed under ~/jig")
    unit = Path.home() / ".config/systemd/user" / name
    starts = [line.strip() for line in unit.read_text(encoding="utf-8").splitlines() if line.strip().startswith("ExecStart=")]
    pattern = r"ExecStart=/usr/bin/python3(?: -[IBu]+)* %h/jig/jig\.py --web(?: --host [\d.:]+)?(?: --port \d+)?"
    if len(starts) != 1 or not re.fullmatch(pattern, starts[0], flags=re.ASCII):
        raise ValueError(f"review nonstandard ExecStart manually: {name}")
    content = "[Service]\nExecStart=\n" + starts[0].replace("/jig.py ", "/jig.pyz ") + "\n"
    folder = prefix / "plans" / (name + ".d")
    private_dir(folder.parent)
    private_dir(folder)
    plan = folder / "80-jig-pyz.conf"
    if os.path.lexists(plan):
        if plan.is_symlink() or not plan.is_file() or plan.read_bytes() != content.encode():
            raise ValueError(f"existing plan differs: {plan}")
    else:
        with plan.open("xb") as stream:
            stream.write(content.encode())
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sha256", help="trusted full digest of a new or retained release")
    parser.add_argument("--from", type=Path, dest="source", help="incoming .pyz, omitted to select a retained version")
    parser.add_argument("--prefix", type=Path, default=Path.home() / "jig", help="installation directory (default: ~/jig)")
    parser.add_argument("--select", action="store_true", help="atomically select this version for future invocations")
    parser.add_argument("--plan-unit", action="append", default=[], help="prepare an inactive migration template; repeat per user unit")
    args = parser.parse_args()
    if os.name != "posix" or os.environ.get("JIG_SESSION"):
        parser.error("run as the POSIX service operator, outside a wish; on Windows copy jig.pyz directly")
    try:
        prefix = args.prefix.expanduser().absolute()
        app = stage(prefix, args.sha256.lower(), args.source)
        print(f"Verified {app}")
        for unit in args.plan_unit:
            print(f"Not applied: {prepare_unit(prefix, unit)}")
        if args.select:
            select(app)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"jig deploy: {error}\n")


if __name__ == "__main__":
    main()
