# Configuration & CLI Reference

## Configuration precedence

Settings resolve from highest to lowest priority:

1. **Environment variables** (`JIG_HARNESS`, `JIG_GATEWAY`, `JIG_API_KEY`, ...)
2. **Private user file**: `~/.jig/config.json` (mode `0600` on POSIX, managed via `jig --init` or `#/settings`)
3. **Optional bundled site overlay**: `jiglib/site.json` (added at build time via `build.py --overlay`)
4. **Neutral built-in defaults** (`harness = "auto"`, local-first loopback dashboard)

---

## Settings & environment variables

| Env var | `config.json` key | Default | Purpose |
| --- | --- | --- | --- |
| `JIG_HARNESS` | `harness` | `auto` | Agent harness (`auto`, `claude`, `codex`, `gemini`, `opencode`, `command`) |
| `JIG_HARNESS_CMD` | `harness_cmd` | `""` | External command executed when `harness` is `command` |
| `JIG_GATEWAY` | `gateway_url` | `""` | Optional custom LLM API gateway base URL |
| `JIG_API_KEY` | `api_key` | `""` | Optional gateway/provider API key (write-only in UI) |
| `JIG_MODEL` | `preferred_model` | `""` | Optional default model override |
| — | `model_limits` | `{}` | Optional map of `model_name -> [context_tokens, max_output_tokens]` |
| `JIG_WORKSPACE` | `workspace` | `~/jig-missions` | Default folder for wishes created from the dashboard |
| `JIG_WEBHOOK_URL` | `webhook_url` | `""` | Completion/status webhook URL (write-only in UI) |
| `JIG_WEBHOOK_FORMAT` | `webhook_format` | `json` | Webhook payload format: `json`, `slack`, `discord`, or `teams` |
| `JIG_AUTH_URL` | `auth_url` | `""` | Optional team key-provisioning service base URL |
| `JIG_AUTH_ENDPOINT` | `auth_endpoint` | `/api/jig/auth` | Team auth endpoint path |
| `JIG_DOMAIN` | `domain` | `""` | Optional default email domain for team sign-in |
| `JIG_ADMIN` | `admin_email` | `admin@localhost` | Administrator email for network/team mode |

---

## CLI reference

| Flag | Purpose |
| --- | --- |
| `goal` (`@file`) | Describe what to deliver (or `@path` to read from a file); omit to resume a stopped wish |
| `--root DIR` | Target project directory (default: current working directory) |
| `--kind MODE` | Deliverable mode: `auto` (default), `code`, `writing`, `research`, `data`, `design`, `3d`, `video`, `mixed` |
| `--harness NAME` | Override agent harness for this run (`auto`, `claude`, `codex`, `gemini`, `opencode`, `command`) |
| `--demo` | Run two prepared reports through real checks in a temporary directory, offline. Use alone. Exit 0 means the first report failed as expected and the second passed. |
| `--check [WORDS...]` | Rerun existing checks without a maker. Python checks execute project code; Markdown judges may use a model. Optional substring filters select checks, not full acceptance. |
| `--status` | Show wish status (detailed report inside or with `--root`, or a table of all registered wishes) |
| `--max-sessions N` | Cap maker/reviewer sessions (excluding specialists, judges, and transient retries) |
| `--reviews N` | Consecutive acceptance reviews required before declaring done (`1`–`5`, default `3`; tamper-protected in `.jig/reviews`) |
| `--notify` | Send current wish status to the configured webhook without altering `.jig/log.md` |
| `--web` | Start the web dashboard (auto-signed-in single-user mode on `127.0.0.1` by default) |
| `--no-browser` | Skip opening a browser automatically when starting `--web` (useful over SSH or containers) |
| `--host ADDR` | Dashboard bind address (default `127.0.0.1`; requires auth before binding `0.0.0.0`) |
| `--port PORT` | Dashboard port (default `8765`, or next available port) |
| `--doctor` | Offline environment check: Python, harnesses, Git, FFmpeg, process isolation, and config |
| `--init` | Interactive terminal setup wizard writing `~/.jig/config.json` (mode `0600`) |
| `--list-harnesses` | List all registered harnesses, `PATH` detection status, and capability matrix |
| `--set-admin-password` | Privately configure or reset the dashboard administrator password (PBKDF2-SHA256) |
| `--admin-view` | Start a separate loopback-only read-only operator dashboard without touching running wishes |
| `--self-test` | Verify installation integrity offline without creating project files or opening ports |
| `--version` | Print release version and build ID (`source` or `pyz:<sha256[:12]>`) |

---

## Dashboard modes

- **Local-first mode (default)**: `jig --web` binds to `127.0.0.1:8765` with automatic local session sign-in when no team auth or admin password is set (while still enforcing `Host` checks, `HttpOnly` cookies, and CSRF tokens). Other accounts on the same machine can also open it and start agent runs as you; on a shared machine, set an administrator password first.
- **Team / LAN mode**: Set an administrator password first (`jig --set-admin-password`) and pass `--host 0.0.0.0`. jig refuses to listen unauthenticated on non-loopback interfaces.
- **Read-only operator viewer**: `jig --admin-view` opens a separate `127.0.0.1` read-only dashboard over SSH port forwarding without restarting running workers.

---

## Module layout

| Module | Responsibility |
| --- | --- |
| `jig.py` | CLI entry point (`--doctor`, `--init`, `--list-harnesses`, `--status`, `--check`, `--web`) and mission lifecycle |
| `jiglib/demo/` | Offline reconciliation example, input CSV and independent revenue check |
| `jiglib/runtime.py` | Process isolation (`bwrap` PID namespace / Job Objects), file locks, atomic snapshots, log tailing |
| `jiglib/config.py` | Private `config.json`, overlay defaults, validation, environment diagnostics |
| `jiglib/harness.py` | Harness registry (`auto` + `claude`, `codex`, `gemini`, `opencode`, `command`) and event normalization |
| `jiglib/gateway.py` | Model selection, optional gateway/team auth, session env preparation |
| `jiglib/project.py` | Brief validation, goal-start SHA-256 inventory, handoff fingerprints |
| `jiglib/evidence.py` | Tool-call observation matching, inspection receipts, acceptance gate |
| `jiglib/checks.py` | Parallel Python checks, dual-vote `.md` judges, 3D `_views` verification |
| `jiglib/panel.py` | Independent read-only specialist panels and objection adjudication |
| `jiglib/sessions.py` | Maker/reviewer session orchestration, retries, isolated local trials |
| `jiglib/runner.py` | Round progression, stall pivots, crash recovery, webhook notifications |
| `jiglib/media.py`, `comfy.py`, `production.py` | FFmpeg decoding/assembly + config-driven ComfyUI rendering batches |
| `jiglib/views.py`, `dashboard.py`, `admin.py`, `web/` | Dashboard HTTP server, auth, Settings API, ZIP export, inline SPA |
