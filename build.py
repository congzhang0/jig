"""Build jig.pyz, its SHA-256 checksum and, with --release, run the publishing checks.

An internal or organization overlay may supply `--overlay DIR` containing a `site.json`
default-configuration file (and optional `workflows/` JSON templates) to bundle into a
site-specific `.pyz` without forking jig's source tree.
"""

import argparse
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


SOURCE = Path(__file__).resolve().parent
# Only ship application files, never a recursive copy of a developer's checkout.
FILES = (
    "jig.py", "jiglib/__init__.py", "jiglib/runtime.py", "jiglib/config.py", "jiglib/harness.py",
    "jiglib/gateway.py", "jiglib/prompts.py", "jiglib/project.py", "jiglib/evidence.py",
    "jiglib/checks.py", "jiglib/panel.py", "jiglib/sessions.py", "jiglib/runner.py",
    "jiglib/views.py", "jiglib/dashboard.py", "jiglib/admin.py", "jiglib/media.py",
    "jiglib/comfy.py", "jiglib/production.py",
    "jiglib/demo/__init__.py", "jiglib/demo/revenue.py", "jiglib/demo/orders.csv",
    "jiglib/web/index.html", "jiglib/web/style.css", "jiglib/web/app.js",
)


def overlay_inputs(overlay: Path | None) -> dict[str, bytes]:
    """Read an optional site overlay directory (site.json and workflows/*.json only)."""
    if overlay is None:
        return {}
    folder = overlay.expanduser().resolve()
    if not folder.is_dir():
        raise ValueError(f"overlay folder does not exist: {folder}")
    extra: dict[str, bytes] = {}
    site = folder / "site.json"
    if site.is_file():
        data = site.read_bytes()
        parsed = json.loads(data.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("overlay site.json must be a JSON object")
        extra["jiglib/site.json"] = data
    workflows = folder / "workflows"
    if workflows.is_dir():
        for path in sorted(workflows.glob("*.json")):
            if not path.is_file() or path.is_symlink():
                continue
            data = path.read_bytes()
            if not isinstance(json.loads(data.decode("utf-8")), dict):
                raise ValueError(f"overlay workflow must be a JSON object: {path.name}")
            extra[f"jiglib/workflows/{path.name}"] = data
    if not extra:
        raise ValueError(f"overlay contains no site.json or workflows/*.json: {folder}")
    return extra


def inputs(overlay: Path | None = None) -> dict[str, bytes]:
    """Discovery can stop a build but must never add anything to the allowlist."""
    found = {p.relative_to(SOURCE).as_posix() for p in (SOURCE / "jiglib").rglob("*")
             if p.suffix in (".py", ".js", ".html", ".css", ".csv") and p.is_file()}
    mismatch = (found | {"jig.py"}) ^ set(FILES)
    if mismatch or len(set(FILES)) != len(FILES):
        raise ValueError(f"check build.FILES for missing, unexpected or duplicate files: {sorted(mismatch)}")
    files = {}
    for filename in FILES:
        path = SOURCE / filename
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"not an ordinary source file: {filename}")
        data = path.read_bytes()
        if path.suffix == ".py":
            ast.parse(data, filename, feature_version=(3, 10))
            compile(data, filename, "exec")
        files["__main__.py" if filename == "jig.py" else filename] = data
    files.update(overlay_inputs(overlay))
    return files


def pack(app: Path, *, overlay: Path | None = None) -> None:
    with ZipFile(app, "x") as archive:
        for name, data in inputs(overlay).items():
            # Fixed timestamps, host OS and mode, regardless of checkout mtimes or umask.
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)


def checksum(app: Path) -> Path:
    return app.with_name(app.name + ".sha256")


def checksum_line(app: Path) -> bytes:
    return f"{hashlib.sha256(app.read_bytes()).hexdigest()}  {app.name}\n".encode()


def verify(app: Path, *, overlay: Path | None = None) -> None:
    """Compare against this checkout without executing the supplied archive."""
    if checksum(app).read_bytes() != checksum_line(app):
        raise ValueError(f"SHA-256 mismatch: {app}")
    files = inputs(overlay)
    with ZipFile(app) as archive:
        if archive.namelist() != list(files):
            raise ValueError("unexpected, missing, reordered or duplicate archive entries")
        for name, data in files.items():
            if archive.getinfo(name).file_size != len(data) or archive.read(name) != data:
                raise ValueError(f"archive differs from source: {name}")


def release_checks(app: Path, *, overlay: Path | None = None) -> None:
    for tool in ("node", "ffmpeg"):
        if not shutil.which(tool):
            raise ValueError(f"{tool} must be on PATH for --release; use a normal build for development")
    subprocess.run(["node", "--check", str(SOURCE / "jiglib/web/app.js")], check=True, cwd=SOURCE)
    # Run only our freshly built candidate, without the checkout, installed packages or operator settings.
    with TemporaryDirectory() as home:
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE") if k in os.environ}
        env.update(HOME=home, USERPROFILE=home, CLAUDE_CONFIG_DIR=home)
        subprocess.run([sys.executable, "-I", "-S", "-B", str(app.resolve()), "--self-test"],
                       cwd=home, env=env, check=True, timeout=30)
    tests = unittest.TestLoader().discover(str(SOURCE / "tests"))
    result = unittest.TextTestRunner().run(tests)
    if not result.testsRun or not result.wasSuccessful() or result.skipped:
        raise ValueError("release requires a complete test run without failures or skips")
    repeated = app.parent / "rebuild"
    pack(repeated, overlay=overlay)
    if app.read_bytes() != repeated.read_bytes():
        raise ValueError("build not reproducible or source changed during validation")


def build(target: Path, *, release: bool = False, overlay: Path | None = None) -> None:
    if target.suffix.lower() != ".pyz" or any(c in target.name for c in "\r\n\\"):
        raise ValueError("choose a .pyz output file")
    sidecar = checksum(target)
    for path in (target, sidecar):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"refusing to replace a link or special file: {path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        app = Path(tmp) / target.name
        pack(app, overlay=overlay)
        checksum(app).write_bytes(checksum_line(app))
        verify(app, overlay=overlay)
        if release:
            release_checks(app, overlay=overlay)
        # Publish the program last. A failed replacement (e.g. an in-use Windows file) keeps the old pair.
        backup = Path(tmp) / "previous.sum"
        if sidecar.is_file():
            shutil.copyfile(sidecar, backup)
        checksum(app).replace(sidecar)
        try:
            app.replace(target)
        except OSError:
            if backup.exists():
                backup.replace(sidecar)
            else:
                sidecar.unlink(missing_ok=True)
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=Path("dist/jig.pyz"), help="output file (default: dist/jig.pyz)")
    parser.add_argument("--overlay", type=Path, help="optional site overlay directory (site.json, workflows/*.json)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--release", action="store_true", help="gate publication on Node, FFmpeg, isolated self-test, full tests and reproducibility")
    mode.add_argument("--verify", action="store_true", help="check an existing archive and its checksum against this source tree")
    args = parser.parse_args()
    try:
        if args.verify:
            verify(args.output, overlay=args.overlay)
        else:
            build(args.output, release=args.release, overlay=args.overlay)
    except (OSError, ValueError, json.JSONDecodeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"jig build: {error}\n")
    print(args.output.resolve())
    print(checksum_line(args.output).decode().strip())
