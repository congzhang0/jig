<div align="center">

<img src="docs/assets/banner.svg" alt="jig — Verification-Gated Autonomous Delivery Loop for AI Agent Harnesses" width="100%">

<br/>

[![CI](https://github.com/congzhang0/jig/actions/workflows/ci.yml/badge.svg)](https://github.com/congzhang0/jig/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-v0.1.0-42c7a0)](https://github.com/congzhang0/jig/releases/tag/v0.1.0)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776ab?logo=python&logoColor=white)](pyproject.toml)
[![Dependencies: Zero](https://img.shields.io/badge/dependencies-zero-73aaff)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-c5abfc)](LICENSE)

<br/>

**Don't let AI agents grade their own homework.**
A zero-dependency, verification-gated autonomous delivery loop around CLI agent harnesses. jig snapshots and protects acceptance checks from tampering, runs independent read-only audits, and requires **paired tool receipts** (`Read` / `Bash` / `WebFetch`) for every acceptance claim before declaring done.

<br/>

<img src="docs/assets/demo.gif" alt="jig autonomous verification loop demo" width="820">

</div>

---

## Why jig?

Most autonomous agent loops stop at *"re-prompt the LLM until it says done."* In real unattended runs, agents quietly weaken tests, skip edge cases, or claim they verified outputs they never opened. jig enforces hard engineering gates outside the model:

| Failure mode without jig | What jig enforces |
| --- | --- |
| Agent edits or weakens a failing test to pass | **`checks.protect()`** snapshots `.jig/checks/`, `brief.json`, `reviews`, and `verdict.md` before every maker run and rolls back tampering automatically. |
| Agent writes *"all numbers match"* without reading the output | **Paired tool receipts** reject any acceptance claim whose quoted passage is not matched against a real `Read`, `Bash`, or `WebFetch` result from that same session (plus on-disk verification). |
| Source inputs get silently modified or corrupted | **Goal-start SHA-256 inventory** (`_preserved`) verifies protected input files byte-for-byte before completion. |
| Rate limits (`429`), disconnects, or restarts kill overnight runs | **Atomic checkpoints & backoff** resume cleanly; inspect anytime via `jig --status` or the local dashboard (`jig --web`). |

- **Tune rigor vs. token budget** — Default is **3 consecutive receipt-verified reviews** (`--reviews 3`) for unattended overnight work; pass `--reviews 1` for fast, low-cost runs while keeping full check protection and receipt matching.
- **Zero runtime dependencies** — Pure Python 3.10+ stdlib + vanilla HTML/CSS/JS. Install via `uv`/`pipx` or ship one byte-for-byte reproducible `jig.pyz`. Local-first dashboard (`jig --web`) opens immediately on `127.0.0.1` with zero login wall.

---

## Quick start (60 seconds)

**Requirements:** Python 3.10+ and an installed CLI agent harness on `PATH`.

```bash
# 1. Install CLI (or download single-file jig.pyz from GitHub Releases)
uv tool install git+https://github.com/congzhang0/jig.git
# Or from a local clone: uv tool install .  |  pipx install .  |  python build.py

# 2. Check detected harnesses, git, process isolation, and config
jig --doctor

# 3. Try the 60-second reconciliation sandbox (duplicate IDs, refunds, whitespace traps)
git clone https://github.com/congzhang0/jig.git && cp -r jig/examples/quickstart /tmp/jig-quickstart
jig --root /tmp/jig-quickstart --kind data --reviews 1 \
  "Reconcile orders.csv into report.md with weekly net revenue and an Exceptions table. Keep orders.csv unchanged."

# 4. Inspect status from CLI or open the local dashboard (zero login wall on 127.0.0.1)
jig --status
jig --web                      # pass --no-browser over SSH or containers
```

See [`examples/quickstart/`](examples/quickstart/README.md) for the dataset traps and reference ground truth.

---

## Supported harnesses

Run `jig --list-harnesses` to inspect detected CLIs and capability tiers. By default (`harness = "auto"`), jig selects the first installed CLI on `PATH`.

| Harness | Command | Status | Highlights |
| --- | --- | --- | --- |
| **`auto`** *(default)* | Auto-detect on `PATH` | Built-in | Picks `claude → codex → gemini → opencode → command` automatically. |
| **`claude`** | `claude -p` | **Verified** | Native tier: per-path write ACLs, read-only specialists, resume, subagents, live transcripts. |
| **`command`** | User command (`JIG_HARNESS_CMD`) | **Verified** | Connect GitHub Copilot CLI, DeepSeek CLI, Aider, or custom scripts ([examples](examples/harnesses/README.md)). |
| **`codex`** | `codex exec --json` | *Protocol-verified* | Workspace-write / read-only sandboxes, `--skip-git-repo-check`, read & command receipts. |
| **`gemini`** | `gemini -p --output-format stream-json` | *Protocol-verified* | Streaming JSONL tool receipts (`Read`, `Bash`, `WebFetch`), delta text, and token stats. |
| **`opencode`** | `opencode run --format json` | *Protocol-verified* | Multi-provider CLI (DeepSeek, OpenRouter, Ollama, Anthropic, OpenAI, Google) with `step_finish` accounting. |

---

## How the loop works

```text
Goal ─► Planner (files only) ─► Specialist Panel ─► Maker (protected checks) ─► Audit ─► Receipt Gate (×N) ─► ✓
```

1. **Plan & Protect (`start`)** — A file-only reviewer writes `.jig/brief.json`, `## Plan`, and `.jig/checks/`. Independent read-only specialists challenge weak checks before work begins.
2. **Build (`build`)** — The maker delivers the slice. Any edit to `.jig/checks/`, `brief.json`, `reviews`, or `verdict.md` is automatically rolled back; optional isolated `trial` races test competing single-file drafts.
3. **Audit (`audit` → `slice`)** — Fresh reviewers hunt regressions and edge cases outside the test suite.
4. **Receipt Gate (`accept` × `N`)** — `N` consecutive fresh reviewers (default `3`, configurable `1`–`5` via `--reviews`) inspect the exact same SHA-256 handoff snapshot and back every claim with paired tool receipts. Any file edit resets the streak.

---

## Local-first dashboard

Run `jig --web` to monitor live sessions, check heatmaps, matched tool receipts, git diffs, file previews, webhooks (`json`, `slack`, `discord`, `teams`), and `#/settings` diagnostics at `http://127.0.0.1:8765/`:

<div align="center">
<img src="docs/assets/dashboard.svg" alt="jig local-first web dashboard" width="820">
</div>

<details>
<summary><strong>Beyond code: 9 deliverable modes</strong> (<code>auto</code>, <code>code</code>, <code>writing</code>, <code>research</code>, <code>data</code>, <code>design</code>, <code>3d</code>, <code>video</code>, <code>mixed</code>)</summary>

| Mode | Focus | Verification standard |
| --- | --- | --- |
| `code` | Software, CLIs, web apps, libraries | Exercise real flows, boundary cases, and regressions via Python checks. |
| `writing` | Guides, articles, books, docs | Structure/length scripts + dual-vote editorial judges + continuity checks. |
| `research` | Decision memos, literature reviews | Re-open primary sources (`source_files` / `WebFetch`), verify quotes in context. |
| `data` | Reconciliation, pipelines, analysis | Profile raw inputs, preserve originals (`_preserved`), independently recompute totals. |
| `design` | Responsive UI, visual deliverables | Inspect rendered output at target sizes and exercise empty/error states. |
| `3d` | GLB/glTF, STL, STEP, CAD scenes | Re-import actual export, verify world extents, render 3 distinct 64×64 views (`_views`). |
| `video` | Playable MP4s, optional ComfyUI batches | Full FFmpeg frame & audio decode (`_video`) + 4×3 sampled frame sheets inspected by reviewers. |
| `mixed` | Multi-artifact projects | Combine media-appropriate checks and verify cross-file agreement. |

</details>

---

## Documentation

- [60-Second Quickstart Sandbox](examples/quickstart/README.md) — Runnable reconciliation benchmark with ground truth
- [Harnesses & Multi-Provider Guide](docs/harnesses.md) — Verification tiers, `auto` detection, and custom adapters
- [Configuration, CLI & Dashboard Reference](docs/configuration.md) — Env vars, `--reviews`, `--status`, team/LAN auth, module map
- [ComfyUI Media Pipeline](docs/comfyui.md) — Optional config-driven still & video rendering batches
- [Open-Core Site Overlays](docs/site-overlay.md) — Bundle internal defaults into `jig.pyz` via `build.py --overlay`
- [Security Policy](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)

---

## Trust & License

- **Trusted sandbox**: Makers execute shell commands and edit files without prompting; use a dedicated OS account, container, or VM for untrusted inputs (`bwrap` PID isolation on Linux; Job Objects on Windows).
- **Bring-Your-Own-CLI**: jig invokes your officially installed CLIs directly and never bundles binaries or proxies consumer OAuth tokens. Independent MIT project; not affiliated with Anthropic, OpenAI, Google, GitHub, or DeepSeek.
- **License**: [MIT](LICENSE)
