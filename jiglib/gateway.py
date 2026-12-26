"""Model selection, optional gateway/team-auth access and session settings."""

import hashlib
import json
import os
import platform
import re
import ssl
import time
import unicodedata
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from urllib.parse import urlsplit

from . import config, runtime
from .runtime import SESSION_TIMEOUT, WORKERS, load, owner_of, parse, private, read

USERS = runtime.HOME / "users"  # optional private files for team-mode users
SETTINGS = {"skipWebFetchPreflight": True, "enableWorkflows": True, "workflowSizeGuideline": "medium"}
CLIENT_LIMITS = {  # Limit fan-out and nested retries, not how many sessions a wish may need.
    "CLAUDE_CODE_MAX_SUBAGENTS_PER_SESSION": "64", "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1",
    "CLAUDE_CODE_MAX_TOOL_USE_CONCURRENCY": "8", "CLAUDE_CODE_WORKFLOWS": "1",
    "BASH_DEFAULT_TIMEOUT_MS": "600000", "BASH_MAX_TIMEOUT_MS": "7200000", "CLAUDE_ASYNC_AGENT_STALL_TIMEOUT_MS": "1800000",
    "API_TIMEOUT_MS": "600000", "CLAUDE_CODE_MAX_RETRIES": "6"}
OWN = {}  # cached probe of this machine's own model setup
FANOUT = max(2, WORKERS)
CAPACITY = {"width": min(4, FANOUT), "cool": 0.0}
BUDGET = "Gateway budget exceeded"


def auth_url() -> str:
    return config.current()["auth_url"]


def auth_endpoint() -> str:
    return config.current()["auth_endpoint"]


def gateway_url() -> str:
    return config.current()["gateway_url"]


def admin_email() -> str:
    return config.current()["admin_email"]


def domain() -> str:
    return config.current()["domain"]


def preferred_model() -> str:
    return config.current()["preferred_model"]


def model_limits() -> dict:
    return config.current()["model_limits"]


def email_of(text):
    """Normalize a typed email; if a team domain is configured, bare usernames expand to user@domain."""
    v = unicodedata.normalize("NFKC", str(text or "")).replace("\u3002", ".").strip().strip("'\"<> ").lower()
    dom = domain()
    if re.fullmatch(r"[a-z0-9][a-z0-9._-]*", v):
        if v == "admin":
            return admin_email()
        if dom:
            v += "@" + dom
    if len(v) <= 254 and re.fullmatch(r"[a-z0-9._%+-]+@[a-z0-9-]+(\.[a-z0-9-]+)*", v):
        if "." in v.partition("@")[2] or v == admin_email() or v.endswith("@localhost"):
            return v
    return ""


def user_file(email):
    return USERS / (re.sub(r"[^a-z0-9._@-]", "_", email) + ".json")


class Refused(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):  # a key is never forwarded to wherever a redirect points
        return None


def http(url, body=None, key=None, timeout=30, direct=True, api_key=False):
    """JSON HTTP helper. `direct=True` bypasses environment proxies for local/intranet endpoints; `direct=False` uses them."""
    ctx = ssl.create_default_context()
    for ca in ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt"):
        try:
            ctx.load_verify_locations(cafile=ca) if os.path.isfile(ca) else None
        except (OSError, ssl.SSLError):
            pass
    opener = urllib.request.build_opener(*[urllib.request.ProxyHandler({})] * direct, urllib.request.HTTPSHandler(context=ctx), NoRedirect)
    auth = {} if not key else {"x-api-key": key, "anthropic-version": "2023-06-01"} if api_key else {"Authorization": "Bearer " + key}
    headers = {"Content-Type": "application/json", "User-Agent": "jig", **auth}
    try:
        req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers=headers)
        with opener.open(req, timeout=timeout) as r:
            data = r.read(4_000_000)
            return json.loads(data.decode("utf-8", "replace")) if data.strip() else {}
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read(65536).decode("utf-8", "replace"))
        except (OSError, ValueError):
            err = {}
        finally:
            e.close()
        err = err.get("error") or err.get("detail") if isinstance(err, dict) else None
        err = err if isinstance(err, dict) else {"message": err} if isinstance(err, str) else {}
        why = ". ".join(str(err[k]).strip().rstrip(".") for k in ("message", "suggestion") if err.get(k))
        raise Refused(e.code, why or f"HTTP {e.code} from {urlsplit(url).netloc}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Refused(0, f"no answer from {urlsplit(url).netloc} ({getattr(e, 'reason', e)})") from None


def gateway_models(key, timeout=15, base=None, direct=True, api_key=False):
    """(models this key can call, {model: [context window, output]}) as the gateway lists them now."""
    base = (base if base is not None else gateway_url()).rstrip("/")
    if not base:
        return [], {}
    listed = http(base + "/v1/models", key=key, timeout=timeout, direct=direct, api_key=api_key).get("data") or []
    models, limits = [m["id"] for m in listed if isinstance(m, dict) and isinstance(m.get("id"), str)], {}
    try:
        for m in http(base + "/v1/model/info", key=key, timeout=timeout, direct=direct, api_key=api_key).get("data") or []:
            info = (m.get("model_info") or {}) if isinstance(m, dict) else {}
            window, output = info.get("max_input_tokens"), info.get("max_output_tokens") or info.get("max_tokens")
            if isinstance(window, int) and isinstance(output, int) and window > 0 and output > 0:
                limits[m.get("model_name")] = [window, output]
    except (Refused, AttributeError, TypeError):
        pass
    return list(dict.fromkeys(models)), limits


def sign_in(email):
    """Fetch a team user's gateway key from the configured team auth service (if enabled)."""
    auth = auth_url()
    if not auth:
        raise Refused(400, "team authentication is not configured; set auth_url in ~/.jig/config.json or JIG_AUTH_URL")
    reply = http(auth + auth_endpoint(), {"email": email, "machine": "jig-" + platform.node()})
    gw = reply.get("gateway") if isinstance(reply, dict) else None
    key = gw.get("key") if isinstance(gw, dict) else None
    if not isinstance(key, str) or not key.strip():
        raise Refused(404, f"the auth service has no gateway key for {email}: ask your administrator to provision access")
    key, models, limits, listed = key.strip(), [m for m in gw.get("models") or [] if isinstance(m, str)], {}, None
    base = (gw.get("url") or gateway_url()).rstrip("/")
    if base:
        try:
            found, limits = gateway_models(key, base=base)
            models, listed = found or models, time.time() if found else None
        except Refused as e:
            if e.status in (401, 403):
                raise Refused(e.status, f"the model gateway refuses the key provisioned for {email} ({e})") from None
        except (AttributeError, TypeError):
            pass
    old = load(user_file(email), {})
    user = {**old, "email": email, "key": key, "models": list(dict.fromkeys(models)) or old.get("models") or [],
            "limits": {**(old.get("limits") or {}), **limits}, "expires": gw.get("expires"), "updated": time.time(), "listed": listed}
    if base:
        user["gateway_url"] = base
    private(user_file(email), json.dumps(user))
    return user


def model_for(user, wanted=None):
    models = user.get("models") or []
    pref = preferred_model()
    if wanted and wanted in models:
        return wanted
    if pref and (pref in models or not models):
        return pref
    return models[0] if models else (wanted or pref or None)


def own_setup():
    """(models, {model: [context, output]}, default_model) from jig's gateway config or this machine's local setup."""
    from . import harness as harness_mod

    cfg = config.current()
    active_harness = harness_mod.current().name
    cache_key = (active_harness, cfg["gateway_url"], bool(cfg["api_key"]), cfg["preferred_model"])
    hit = OWN.get("hit")
    if hit and hit[1] == cache_key and time.time() < hit[0]:
        return hit[2]
    conf = load(Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json", {}) if active_harness == "claude" else {}
    env = {**os.environ, **{k: str(v) for k, v in (conf.get("env") if isinstance(conf.get("env"), dict) else {}).items()}}
    named = [m.strip() for m in (cfg["preferred_model"], conf.get("model"),
                                 *((env.get("ANTHROPIC_MODEL"), env.get("ANTHROPIC_CUSTOM_MODEL_OPTION"),
                                    *(env.get(f"ANTHROPIC_DEFAULT_{a}_MODEL") for a in ("OPUS", "SONNET", "HAIKU")))
                                   if active_harness == "claude" else ()))
             if isinstance(m, str) and m.strip()]
    base = (cfg["gateway_url"] or (env.get("ANTHROPIC_BASE_URL", "") if active_harness == "claude" else "")).strip().rstrip("/")
    token = cfg["api_key"] or (env.get("ANTHROPIC_AUTH_TOKEN") if active_harness == "claude" else "")
    key = env.get("ANTHROPIC_API_KEY") if active_harness == "claude" and not cfg["api_key"] else ""
    listed, limits = [], dict(cfg["model_limits"])
    if token or key:
        for direct in (True, False):
            try:
                found, gw_limits = gateway_models(token or key, 5, base or "https://api.anthropic.com", direct, api_key=not token)
                listed = found
                limits.update(gw_limits)
                break
            except (Refused, AttributeError, TypeError):
                continue
    fallback = ["opus", "sonnet", "haiku"] if active_harness == "claude" and not base else []
    models = list(dict.fromkeys(named + listed + fallback))
    default = cfg["preferred_model"] if cfg["preferred_model"] in models else (models[0] if models else None)
    found = (models, limits, default)
    OWN["hit"] = (time.time() + (600 if listed or not base else 60), cache_key, found)
    return found


def choices(email):
    """(models, default_model, has_user_key) for a user or local operator."""
    user = load(user_file(email), {}) if email and email != "local" else {}
    if user.get("key"):
        return user.get("models") or [], model_for(user), True
    models, _, default = own_setup()
    return models, default, bool(config.current()["gateway_url"] and config.current()["api_key"])


def pick(email, wanted):
    models, default, _ = choices(email)
    return wanted if wanted in models else default


def tune(*, pressure=False, utilized=0):
    """Adjust once per wave. No increase on retries, optional skips, or a single fast answer."""
    now = time.monotonic()
    width = CAPACITY["width"]
    if pressure:
        CAPACITY.update(width=max(1, width // 2), cool=now + 90)
    elif now >= CAPACITY["cool"] and utilized >= width:
        CAPACITY["width"] = min(FANOUT, width + 1)


def gateway(root, fresh=False):
    """(settings file, environment) for this mission's sessions."""
    cfg = config.current()
    mission = owner_of(root)
    email, model, env = mission.get("owner"), None, dict(CLIENT_LIMITS)
    width = CAPACITY["width"]
    env.update(CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS=str(width), CLAUDE_CODE_WORKFLOW_MAX_CONCURRENT_AGENTS=str(width))
    user = load(user_file(email), {}) if email and email != "local" else {}
    if email and email != "local" and cfg["auth_url"] and (
            fresh or not user.get("key") or time.time() - (user.get("updated") or 0) > 12 * 3600):
        try:
            user = sign_in(email)
        except Refused:
            if not user.get("key") and email != admin_email():
                raise
    limits = dict(cfg["model_limits"])
    window = output = None
    if user.get("key"):
        base = (user.get("gateway_url") or cfg["gateway_url"]).rstrip("/")
        model = model_for(user, mission.get("model"))
        window, output = (user.get("limits") or {}).get(model) or limits.get(model) or (65536, 8192)
        env.update({"ANTHROPIC_AUTH_TOKEN": user["key"], "ANTHROPIC_API_KEY": "",
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "NODE_USE_SYSTEM_CA": "1",
                    "CLAUDE_CODE_USE_BEDROCK": "0", "CLAUDE_CODE_USE_VERTEX": "0", "CLAUDE_CODE_USE_FOUNDRY": "0"})
        if base:
            env["ANTHROPIC_BASE_URL"] = base
            for name in ("NO_PROXY", "no_proxy"):
                env[name] = ",".join(filter(None, [os.environ.get(name), urlsplit(base).hostname]))
        if model:
            env["ANTHROPIC_SMALL_FAST_MODEL"] = model
            env.update({f"ANTHROPIC_DEFAULT_{a}_MODEL": model for a in ("HAIKU", "SONNET", "OPUS")})
    else:
        if cfg["gateway_url"]:
            env["ANTHROPIC_BASE_URL"] = cfg["gateway_url"]
            env["NODE_USE_SYSTEM_CA"] = "1"
            for name in ("NO_PROXY", "no_proxy"):
                env[name] = ",".join(filter(None, [os.environ.get(name), urlsplit(cfg["gateway_url"]).hostname]))
        if cfg["api_key"]:
            env["ANTHROPIC_AUTH_TOKEN"] = cfg["api_key"]
            env["ANTHROPIC_API_KEY"] = ""
        model = mission.get("model") or cfg["preferred_model"] or None
        if model:
            window, output = own_setup()[1].get(model) or limits.get(model) or (None, None)
            if cfg["gateway_url"]:
                env["ANTHROPIC_SMALL_FAST_MODEL"] = model
                env.update({f"ANTHROPIC_DEFAULT_{a}_MODEL": model for a in ("HAIKU", "SONNET", "OPUS")})
    if model:
        env.update({"ANTHROPIC_MODEL": model, "CLAUDE_CODE_SUBAGENT_MODEL": model, "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1"})
        if window:
            output = max(1024, min(output, window // 2))
            env.update({"CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(output), "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(window)})
            if min(window * 4 // 5, 200000) >= 100000:
                env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(min(window * 4 // 5, 200000))
    data = json.dumps({**({"model": model} if model else {}), "env": env, **SETTINGS})
    crc = f"{zlib.crc32(str(root).encode()):08x}"
    path = runtime.HOME / "run" / f"{crc}.{hashlib.sha256(data.encode()).hexdigest()[:12]}.settings.json"
    if read(path) != data:
        try:
            private(path, data)
        except OSError:
            if read(path) != data:
                raise
    for old in (runtime.HOME / "run").glob(f"{crc}.*settings.json"):
        if old != path:
            try:
                if time.time() - old.stat().st_mtime > SESSION_TIMEOUT * 2:
                    old.unlink()
            except OSError:
                pass
    return path, env


def spending_refusal(message):
    text = " ".join(message.casefold().split())
    return "budget has been exceeded" in text and ("current cost" in text or "max budget" in text)


def model_event(line):
    """Some clients stop with a plain API error instead of a final stream-json event."""
    event = parse(line)
    if event is None and line.lstrip().lower().startswith("api error:") and spending_refusal(line):
        return {"type": "result", "is_error": True, "result": line}
    return event


def api_problem(result, error_output=""):
    """A spending refusal is shared by a batch. A 422 alone, token limits or text in a good answer are not."""
    if not result:
        return BUDGET if spending_refusal(error_output) else ""
    if not result.get("is_error"):
        return ""
    message = str(result.get("result") or "")
    if spending_refusal(message):
        return BUDGET
    if result.get("terminal_reason") != "api_error" and not isinstance(result.get("api_error_status"), int):
        return ""
    return " ".join(message.split()) or "model API error"


def service_trouble(result):
    """"busy" (rate limit) or "outage" (gateway, network) when the service failed the call, not the session's content; else ""."""
    if not result or not result.get("is_error"):
        return ""
    status, text = result.get("api_error_status"), str(result.get("result") or "").casefold()
    if status == 429 or "rate limit" in text or "max_parallel" in text or "overloaded" in text:
        return "busy"
    if status in (408, 500, 502, 503, 504, 529) or status is None and result.get("terminal_reason") == "api_error":
        return "outage"
    return ""


def retry_notice(seconds, budget):
    return (BUDGET + "; " if budget else "") + f"retrying in {seconds}s"


def token_count(result):
    return sum(sum(m.get(k) or 0 for k in ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens"))
               for m in (result.get("modelUsage") or {}).values() if isinstance(m, dict))
