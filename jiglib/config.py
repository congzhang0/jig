"""Private configuration, optional site overlay defaults and environment diagnostics.

Precedence (highest to lowest):
1. Environment variables (JIG_HARNESS, JIG_GATEWAY, JIG_API_KEY, ...)
2. Private user configuration (~/.jig/config.json, mode 0600 on POSIX)
3. Optional bundled site overlay (jiglib/site.json, added via build.py --overlay)
4. Neutral built-in DEFAULTS (local-first, zero company-specific settings)
"""

import json
import os
import re
import shutil
import stat
import sys
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit

from . import runtime

WEBHOOK_FORMATS = ("json", "slack", "discord", "teams")
SECRETS = ("api_key", "webhook_url")

DEFAULTS = {
    "harness": "auto",
    "harness_cmd": "",
    "gateway_url": "",
    "api_key": "",
    "preferred_model": "",
    "model_limits": {},
    "domain": "",
    "admin_email": "admin@localhost",
    "auth_url": "",
    "auth_endpoint": "/api/jig/auth",
    "workspace": "",
    "webhook_url": "",
    "webhook_format": "json",
}

ENV_MAP = {
    "harness": ("JIG_HARNESS",),
    "harness_cmd": ("JIG_HARNESS_CMD",),
    "gateway_url": ("JIG_GATEWAY",),
    "api_key": ("JIG_API_KEY",),
    "preferred_model": ("JIG_MODEL",),
    "domain": ("JIG_DOMAIN",),
    "admin_email": ("JIG_ADMIN",),
    "auth_url": ("JIG_AUTH_URL",),
    "auth_endpoint": ("JIG_AUTH_ENDPOINT",),
    "workspace": ("JIG_WORKSPACE",),
    "webhook_url": ("JIG_WEBHOOK_URL",),
    "webhook_format": ("JIG_WEBHOOK_FORMAT",),
}


def config_path() -> Path:
    return runtime.HOME / "config.json"


def site_defaults() -> dict:
    """Optional site.json bundled into jiglib/ by an organization overlay build."""
    try:
        node = files("jiglib").joinpath("site.json")
        if node.is_file():
            data = json.loads(node.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError, ModuleNotFoundError):
        pass
    return {}


def stored() -> dict:
    """Read ~/.jig/config.json safely; ignore symlinks and oversized/malformed files."""
    path = config_path()
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
            return {}
        data = json.loads(path.read_bytes().decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def current() -> dict:
    """Resolved effective configuration with precedence env > config.json > site.json > defaults."""
    merged = {**DEFAULTS}
    for source in (site_defaults(), stored()):
        for key in DEFAULTS:
            if key in source and source[key] is not None:
                merged[key] = source[key]
    for key, names in ENV_MAP.items():
        for name in names:
            if name in os.environ:
                merged[key] = os.environ[name]
                break
    return normalize(merged)


def normalize(cfg: dict) -> dict:
    out = dict(DEFAULTS)
    out["harness"] = str(cfg.get("harness") or "auto").strip().lower() or "auto"
    out["harness_cmd"] = str(cfg.get("harness_cmd") or "").strip()
    out["gateway_url"] = str(cfg.get("gateway_url") or "").strip().rstrip("/")
    out["api_key"] = str(cfg.get("api_key") or "").strip()
    out["preferred_model"] = str(cfg.get("preferred_model") or "").strip()
    limits = cfg.get("model_limits")
    clean_limits = {}
    if isinstance(limits, dict):
        for k, v in limits.items():
            if isinstance(k, str) and k.strip() and isinstance(v, (list, tuple)) and len(v) == 2:
                if all(type(n) is int and n > 0 for n in v):
                    clean_limits[k.strip()] = [v[0], v[1]]
    out["model_limits"] = clean_limits
    out["domain"] = str(cfg.get("domain") or "").strip().lower().lstrip("@")
    out["admin_email"] = str(cfg.get("admin_email") or "admin@localhost").strip().lower() or "admin@localhost"
    out["auth_url"] = str(cfg.get("auth_url") or "").strip().rstrip("/")
    endpoint = str(cfg.get("auth_endpoint") or "/api/jig/auth").strip()
    out["auth_endpoint"] = endpoint if endpoint.startswith("/") else "/" + endpoint
    out["workspace"] = str(cfg.get("workspace") or "").strip()
    out["webhook_url"] = str(cfg.get("webhook_url") or "").strip()
    fmt = str(cfg.get("webhook_format") or "json").strip().lower()
    out["webhook_format"] = fmt if fmt in WEBHOOK_FORMATS else "json"
    return out


def env_overrides() -> list[str]:
    return [key for key, names in ENV_MAP.items() if any(name in os.environ for name in names)]


def valid_url(url: str) -> bool:
    if not url:
        return True
    try:
        parsed = urlsplit(url)
        return parsed.scheme in ("http", "https") and bool(parsed.hostname) and not re.search(r"[\s\\]", url)
    except ValueError:
        return False


def validate_patch(patch: dict) -> tuple[str | None, dict]:
    """Validate an incoming settings update from the dashboard or CLI."""
    if not isinstance(patch, dict):
        return "invalid settings payload", {}
    from . import harness as harness_mod

    allowed = set(DEFAULTS) | {"clear_api_key", "clear_webhook_url"}
    unknown = set(patch) - allowed
    if unknown:
        return f"unknown setting(s): {', '.join(sorted(unknown))}", {}
    cleaned = {}
    if "harness" in patch:
        name = str(patch["harness"] or "").strip().lower()
        if name != "auto" and name not in harness_mod.available():
            return f"unknown harness: {name}", {}
        cleaned["harness"] = name
    if "harness_cmd" in patch:
        val = str(patch["harness_cmd"] or "").strip()
        if len(val) > 1024 or any(c in val for c in "\r\n\0"):
            return "invalid harness_cmd", {}
        cleaned["harness_cmd"] = val
    for field in ("gateway_url", "auth_url", "webhook_url"):
        if field in patch:
            val = str(patch[field] or "").strip()
            if val and not valid_url(val):
                return f"{field} must be a valid http:// or https:// URL", {}
            if field in SECRETS:
                if val:
                    cleaned[field] = val
            else:
                cleaned[field] = val.rstrip("/")
    if "api_key" in patch:
        val = str(patch["api_key"] or "").strip()
        if val:
            if any(c in val for c in "\r\n"):
                return "api_key cannot contain newlines", {}
            cleaned["api_key"] = val
    if patch.get("clear_api_key") is True:
        cleaned["api_key"] = ""
    if patch.get("clear_webhook_url") is True:
        cleaned["webhook_url"] = ""
    if "preferred_model" in patch:
        val = str(patch["preferred_model"] or "").strip()
        if len(val) > 128 or any(c in val for c in "\r\n"):
            return "invalid preferred_model", {}
        cleaned["preferred_model"] = val
    if "domain" in patch:
        val = str(patch["domain"] or "").strip().lower().lstrip("@")
        if val and not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", val):
            return "domain must be a valid hostname, e.g. example.com", {}
        cleaned["domain"] = val
    if "admin_email" in patch:
        val = str(patch["admin_email"] or "").strip().lower()
        if val and not re.fullmatch(r"[a-z0-9._%+-]+@[a-z0-9-]+(\.[a-z0-9-]+)*", val):
            return "admin_email must be a valid email address", {}
        cleaned["admin_email"] = val or "admin@localhost"
    if "auth_endpoint" in patch:
        val = str(patch["auth_endpoint"] or "").strip()
        if val and (not val.startswith("/") or any(c in val for c in " \r\n")):
            return "auth_endpoint must start with / and contain no spaces", {}
        cleaned["auth_endpoint"] = val or "/api/jig/auth"
    if "workspace" in patch:
        val = str(patch["workspace"] or "").strip()
        if val and any(c in val for c in "\r\n\0"):
            return "invalid workspace path", {}
        cleaned["workspace"] = val
    if "webhook_format" in patch:
        fmt = str(patch["webhook_format"] or "json").strip().lower()
        if fmt not in WEBHOOK_FORMATS:
            return f"webhook_format must be one of: {', '.join(WEBHOOK_FORMATS)}", {}
        cleaned["webhook_format"] = fmt
    if "model_limits" in patch:
        limits = patch["model_limits"]
        if not isinstance(limits, dict):
            return "model_limits must be an object mapping model names to [context, output]", {}
        out_limits = {}
        for k, v in limits.items():
            if not isinstance(k, str) or not k.strip() or not isinstance(v, list) or len(v) != 2 or not all(type(n) is int and n > 0 for n in v):
                return f"invalid model_limits entry for {k!r}", {}
            out_limits[k.strip()] = v
        cleaned["model_limits"] = out_limits
    return None, cleaned


def update(patch: dict) -> tuple[str | None, dict]:
    """Validate and atomically persist updated settings to ~/.jig/config.json (mode 0600)."""
    err, cleaned = validate_patch(patch)
    if err:
        return err, {}
    data = stored()
    data.update(cleaned)
    try:
        runtime.private(config_path(), json.dumps(data, indent=2, sort_keys=True) + "\n")
    except OSError as e:
        return f"cannot save configuration: {e.strerror or e}", {}
    return None, public()


def public() -> dict:
    """Sanitized settings view for the dashboard: never exposes raw API keys or webhook URLs."""
    from . import comfy, harness as harness_mod

    cfg = current()
    safe = {k: v for k, v in cfg.items() if k not in SECRETS}
    safe["api_key_set"] = bool(cfg["api_key"])
    safe["webhook_url_set"] = bool(cfg["webhook_url"])
    safe["env_overrides"] = env_overrides()
    safe["config_path"] = str(config_path())
    safe["harnesses"] = harness_mod.list_info()
    safe["resolved_harness"] = harness_mod.current().name
    safe["webhook_formats"] = list(WEBHOOK_FORMATS)
    safe["comfy_profiles"] = comfy.configured_profiles()
    return safe


def diagnostics() -> dict:
    """Offline environment check: binaries on PATH, Python version, process isolation."""
    from . import harness as harness_mod

    active = harness_mod.current().detect()
    git_path = shutil.which("git")
    ffmpeg_path = shutil.which("ffmpeg")
    if sys.platform.startswith("linux"):
        bwrap_path, works = shutil.which("bwrap"), bool(runtime.sandbox())  # installed is not enough: the system may forbid it
        isolation = {"available": works, "path": f"{bwrap_path} is installed but cannot start here" if bwrap_path and not works else bwrap_path,
                     "label": "bubblewrap (PID namespace only)"}
    elif os.name == "nt":
        isolation = {"available": True, "path": "kernel32 JobObject", "label": "Windows Job Object"}
    else:
        isolation = {"available": True, "path": "process groups", "label": "POSIX process groups"}
    return {
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "platform": sys.platform,
        "harness": active,
        "harness_mode": current()["harness"],
        "git": {"available": bool(git_path), "path": git_path},
        "ffmpeg": {"available": bool(ffmpeg_path), "path": ffmpeg_path},
        "isolation": isolation,
        "config_exists": config_path().is_file(),
    }
