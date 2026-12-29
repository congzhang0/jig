# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in **jig**, please report it privately instead of opening a public issue:

- **Email:** whpuzc@gmail.com
- **Subject:** `[SECURITY] jig: <brief summary>`

Please include a clear description of the issue, steps to reproduce, and affected versions. You should receive an acknowledgement within 72 hours.

## Security Model & Scope

Understanding jig's trust boundary helps distinguish real vulnerabilities from intended behavior:

### In scope
- Escaping project boundaries via symlinks, ZIP slip during dashboard upload/unpack, or path traversal in `/api/file` and `/api/tree`.
- Bypassing dashboard authentication, CSRF protection (`X-Jig-Token`), `Host` header validation, or exposing secrets (`api_key`, `webhook_url`, admin verifiers, ComfyUI tokens) in API responses, logs, or ZIP downloads.
- Bypassing check/rule protection (`checks.protect()`, `proof_stamp()`) or forging acceptance receipts (`Observations`, `Inspection`).
- Allowing unauthenticated network binding on non-loopback interfaces.

### Shared machines

- **The local dashboard has no sign-in by default.** Any account that can connect to `127.0.0.1` on the machine gets a session that can start agents, and so run commands, as the user running jig. Before using `jig --web` on a shared machine, run `jig --set-admin-password`.
- `~/.jig` and uploaded projects are created for your account only. Versions up to 0.1.1 used your umask; to correct an existing folder, run `chmod 700 ~/.jig`.

### Out of scope (by design)
- **Isolation of the agent itself**: `bwrap` on Linux gives commands their own process view and nothing else. Files and network stay accessible. Rolling back `.jig/` rules protects the review process from a careless or gaming agent; it does not contain a malicious one.
- **Local code execution by maker sessions**: Maker sessions intentionally run shell commands and edit files inside the project directory under the OS account running jig. Always run untrusted goals inside a dedicated OS account, container, or VM.
- **Third-party agent CLI vulnerabilities**: Report vulnerabilities in `claude`, `codex`, `gemini`, `opencode`, or custom CLIs directly to their respective vendors.
