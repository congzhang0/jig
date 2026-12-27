<div align="center">

<img src="docs/assets/banner.svg" alt="jig — Verification-Gated Autonomous Delivery Loop for AI Agent Harnesses" width="100%">

<br/>

[![CI](https://github.com/congzhang0/jig/actions/workflows/ci.yml/badge.svg)](https://github.com/congzhang0/jig/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/congzhang0/jig?color=42c7a0)](https://github.com/congzhang0/jig/releases/latest)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776ab?logo=python&logoColor=white)](pyproject.toml)
[![Dependencies: Zero](https://img.shields.io/badge/dependencies-zero-73aaff)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-c5abfc)](LICENSE)

<br/>

**Don't let AI agents grade their own homework.**

jig runs your CLI agent, protects the acceptance checks, and asks fresh reviewers
to prove their claims with actual tool results before calling the work done.

[Try it offline](#quick-start) · [Use it from your IDE](#use-it-from-your-ide) · [How it works](#how-the-loop-works)

<br/>

<img src="docs/assets/demo.gif" alt="jig autonomous verification loop demo" width="820">

</div>

---

## Quick start

**Catch a $600 mistake.** No agent, API key, or project needed. From this checkout:

```sh
python jig.py --demo
```

Once **jig 0.1.1** is on PyPI, skip the checkout with [uv](https://docs.astral.sh/uv/):

```sh
uvx --from jig-loop jig --demo
```

```text
FAIL  revenue
      Expected 'Net revenue: $5,430.75', got 'Net revenue: $6,030.75'
```

That's the point: the first sample report counted `ORD-1004` twice. The same
check passes on the corrected report. jig also verifies that `orders.csv`
stayed byte-for-byte unchanged. This is a real local check in a temporary
directory, not a simulated AI review.

### Run on your project

Install from a checkout with `uv tool install .` or `pipx install .`.
For PyPI releases, use `uv tool install jig-loop` or `pipx install jig-loop`.
The package is `jig-loop`; the command is `jig`.
Prefer one file? Download [`jig.pyz`](https://github.com/congzhang0/jig/releases/latest/download/jig.pyz)
and use `python jig.pyz` in place of `jig` (Python 3.10+).

Live runs use your configured [agent CLI](#supported-harnesses) and can edit
files and execute commands. From a trusted project directory:

```sh
jig --doctor
jig "Fix the failing CSV import and add a regression test."
```

In another terminal in the same directory, run `jig --status` or `jig --web`.
Use `jig --check` to rerun existing checks without starting a maker.
Want a worked example first? [Try the reconciliation sandbox](examples/quickstart/README.md).

### Use it from your IDE

Install the [jig skill](skills/jig/SKILL.md) in a host that supports Agent Skills.
With the optional [skills CLI](https://github.com/vercel-labs/skills):

```sh
npx skills add congzhang0/jig --skill jig
```

For a local checkout, replace `congzhang0/jig` with its directory path.
Or copy `skills/jig/` into `.claude/skills/` (Claude Code) or `.agents/skills/`
(Codex, Cursor, Antigravity) in your project. The skill uses the same installed
`jig` command, not an IDE plugin or a server. Try:

> Use jig to rerun the existing checks for this project. Show what failed, but don't start a maker.

> Use jig to fix the CSV import and add a regression test. Run in the background if supported.

The host handles background tasks. An IDE integration does not replace the
configured CLI agent needed for a live run.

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

- [Reconciliation sandbox](examples/quickstart/README.md) — Runnable benchmark with ground truth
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
