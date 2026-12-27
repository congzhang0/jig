"""Installation paths shared by the CLI, self-checks and dashboard launches."""

import hashlib
from pathlib import Path
from zipimport import zipimporter

__version__ = "0.1.1"


def _installation() -> tuple[Path, Path | None]:
    # A runner starts in the user's project, not in the application directory.
    if __spec__ and isinstance(__spec__.loader, zipimporter):
        return Path(__spec__.loader.archive).resolve(), None  # no physical package directory
    package = Path(__file__).resolve().parent
    return package.parent / "jig.py", package


JIG, _PACKAGE = _installation()
BUILD = "source" if _PACKAGE else "pyz:" + hashlib.sha256(JIG.read_bytes()).hexdigest()[:12]
IDENTITY = f"jig {__version__} ({BUILD})"


def holds_jig(root: Path) -> bool:
    """Never use the installation, including the extracted modules and UI, as a wish."""
    folder = root.resolve()
    return JIG.is_relative_to(folder) or (_PACKAGE is not None and folder.is_relative_to(_PACKAGE))


def check_installation() -> None:
    """Offline smoke test. Do not start a wish, open a port, or load operator credentials."""
    from importlib.resources import files
    from zipfile import ZipFile

    if _PACKAGE is None:
        with ZipFile(JIG) as bundle:
            if bad := bundle.testzip():
                raise ValueError(f"damaged archive entry: {bad}")

    from . import config, dashboard, harness, runner, sessions

    if dashboard.JIG != JIG or sessions.JIG != JIG or dashboard.runtime is not runner.runtime:
        raise ValueError("dashboard and runner do not share an installation")
    if "claude" not in harness.available():
        raise ValueError("default claude harness is not registered")
    if not isinstance(config.DEFAULTS, dict):
        raise ValueError("invalid configuration defaults")
    demo = files("jiglib.demo")
    for name in ("orders.csv", "revenue.py"):
        if not demo.joinpath(name).read_bytes().strip():
            raise ValueError(f"empty demo resource: {name}")
    page = dashboard.page("installation-test")
    markers = ('nonce="installation-test"', 'data-access="', 'id="login"', 'id="settings"', 'id="readmode"', '@media', 'function renderBrief(')
    if not all(marker in page for marker in markers) or any(key in page for key in ("__STYLE__", "__SCRIPT__", "__ACCESS__", "__PLACEHOLDER__")):
        raise ValueError("incomplete dashboard assets")
