# Changelog

All notable changes to **jig** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.2] - 2026-12-29

### Fixed
- Claude Code: with `"verbose": true` in the user's Claude settings, every maker, planning and judge session was treated as lost and restarted, wasting tokens. Found in a live run.
- Codex: stop passing `--full-auto`, which current Codex releases reject. Codex maker, reviewer and trial sessions could not start.
- Codex: a temporary "Reconnecting" error no longer fails a turn that later completes.
- Codex: accept `cat -n` and similar viewers as file reads, and stop accepting `sed` commands that change what is shown or write files.
- Gemini and OpenCode: show the actual error message; Gemini warnings no longer count as failures.
- Rule protection now handles records replaced by folders, links or hard links. Replacing `.jig/checks` with a link to a project folder could make the rollback delete project files.
- `~/.jig` and dashboard uploads are created readable by your account only. The mission temp folder is never taken over from another account.
- `--doctor` and the dashboard report process isolation as available only when `bwrap` can start.
- `--web --host ::1` works. An unknown harness, an invalid port, a negative session limit and a missing `--check` directory give a clear error.

### Changed
- The demo and documentation state that the sample data is made up and the mistake is planted. The previous "$600 mistake" headline could be read as real savings.
- The README images show real `jig --demo` output and the real dashboard with sample data. They were mock-ups before.
- The quickstart records one complete live run with Claude Code, including its time and token use.
- Documentation covers what jig does not guarantee and what was tested for each harness. Codex, Gemini and OpenCode are labelled experimental.
- `jig --web` warns that other accounts on the machine can reach the local dashboard.

## [0.1.1] - 2026-12-27

### Added
- `jig --demo` runs real checks offline on two sample reports, catches a $600 overcount and verifies the source CSV stayed unchanged. No model or account required.
- [Agent Skill](skills/jig/SKILL.md) for starting, monitoring and checking work from compatible hosts, with distinct instructions for check-only requests.
- GitHub release assets now include a wheel and a source distribution alongside the reproducible `jig.pyz`. The workflow verifies the source archive against the tested application and uses tag-only PyPI Trusted Publishing.

### Changed
- The [live quickstart](examples/quickstart/README.md) now copies only the input, not the answer key. The canonical CSV moved to [jiglib/demo/orders.csv](jiglib/demo/orders.csv).

### Fixed
- Close the project lock after temporary directory cleanup, including on interruption and when replacing a deleted lock.

## [0.1.0] - 2026-12-26

### Added
- **Verification-gated autonomous loop**: Separate maker, reviewer, and independent read-only specialist roles; tamper-protected `.jig/` rules (`checks.protect()`), executable Python checks, dual-vote text judges, SHA-256 preservation proofs, 3D re-import + multi-view checks, FFmpeg full-decode frame sheets, and configurable consecutive acceptance reviews (`--reviews 1..5`, default `3`) with paired tool-call receipts (`Read`, `Bash`, `WebFetch`).
- **Pluggable multi-harness architecture (`jiglib/harness.py`)**: Harness-agnostic `auto` detection (default) plus verified adapters for **Claude Code (`claude`)** and **Custom command (`command`)**, and experimental protocol-tested adapters for **OpenAI Codex CLI (`codex`)**, **Gemini CLI (`gemini`)**, and **OpenCode (`opencode`)** with unified JSONL event normalization.
- **Zero-dependency packaging**: Pure Python 3.10+ stdlib + vanilla HTML/CSS/JS; ships as both a PEP 621 package (`pyproject.toml`) and a byte-for-byte reproducible single-file `jig.pyz` (`build.py`).
- **Out-of-the-box CLI ergonomics**: `--doctor` environment diagnostics, `--init` interactive setup wizard, `--list-harnesses`, `--status` terminal wish summary, and `--no-browser` headless dashboard startup.
- **Local-first web dashboard**: Zero-login loopback mode on `127.0.0.1` (with `Host`, HttpOnly Cookie, and CSRF protection), first-run setup banner, live Steps/Shell/Subagents/File/Media viewer, `#/settings` UI with write-only secrets and pre-save webhook testing, and optional authenticated LAN/team mode (`--set-admin-password`, `--admin-view`).
- **Generic webhooks, quickstart & media pipeline**: Completion notifications for `json`, `slack`, `discord`, and `teams`, a 60-second runnable quickstart dataset (`examples/quickstart/`), and config-driven ComfyUI rendering (`jiglib/comfy.py`, `jiglib/production.py`).
- **Open-core site overlays**: `build.py --overlay DIR` bundles organization defaults (`site.json`, `workflows/*.json`) reproducibly without forking upstream.
