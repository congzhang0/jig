# Changelog

All notable changes to **jig** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-26

### Added
- **Verification-gated autonomous loop**: Separate maker, reviewer, and independent read-only specialist roles; tamper-protected `.jig/` rules (`checks.protect()`), executable Python checks, dual-vote text judges, SHA-256 preservation proofs, 3D re-import + multi-view checks, FFmpeg full-decode frame sheets, and configurable consecutive acceptance reviews (`--reviews 1..5`, default `3`) with paired tool-call receipts (`Read`, `Bash`, `WebFetch`).
- **Pluggable multi-harness architecture (`jiglib/harness.py`)**: Harness-agnostic `auto` detection (default) plus verified adapters for **Claude Code (`claude`)** and **Custom command (`command`)**, and experimental protocol-tested adapters for **OpenAI Codex CLI (`codex`)**, **Gemini CLI (`gemini`)**, and **OpenCode (`opencode`)** with unified JSONL event normalization.
- **Zero-dependency packaging**: Pure Python 3.10+ stdlib + vanilla HTML/CSS/JS; ships as both a PEP 621 package (`pyproject.toml`) and a byte-for-byte reproducible single-file `jig.pyz` (`build.py`).
- **Out-of-the-box CLI ergonomics**: `--doctor` environment diagnostics, `--init` interactive setup wizard, `--list-harnesses`, `--status` terminal wish summary, and `--no-browser` headless dashboard startup.
- **Local-first web dashboard**: Zero-login loopback mode on `127.0.0.1` (with `Host`, HttpOnly Cookie, and CSRF protection), first-run setup banner, live Steps/Shell/Subagents/File/Media viewer, `#/settings` UI with write-only secrets and pre-save webhook testing, and optional authenticated LAN/team mode (`--set-admin-password`, `--admin-view`).
- **Generic webhooks, quickstart & media pipeline**: Completion notifications for `json`, `slack`, `discord`, and `teams`, a 60-second runnable quickstart dataset (`examples/quickstart/`), and config-driven ComfyUI rendering (`jiglib/comfy.py`, `jiglib/production.py`).
- **Open-core site overlays**: `build.py --overlay DIR` bundles organization defaults (`site.json`, `workflows/*.json`) reproducibly without forking upstream.
