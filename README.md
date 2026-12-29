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

jig runs your CLI agent, protects the acceptance checks, and asks fresh reviewer
sessions to back their claims with matching tool results before calling the work done.
It makes false "done" claims harder. It [does not make them impossible](#what-jig-does-not-guarantee).

[Try it offline](#quick-start) · [Use it from your IDE](#use-it-from-your-ide) · [How it works](#how-the-loop-works)

<br/>

<img src="docs/assets/demo.gif" alt="Terminal output of jig --demo: the revenue check rejects the first sample report and passes the corrected one" width="820">

</div>

---

## Quick start

**See the check engine reject a wrong report.** No agent, API key, or project
needed. With [uv](https://docs.astral.sh/uv/):

```sh
uvx --from jig-loop jig --demo
```

Or from a checkout: `python jig.py --demo`.

```text
FAIL  revenue
      Expected 'Net revenue: $5,430.75', got 'Net revenue: $6,030.75'
```

The data is made up, and we planted the mistake: one $600 sample order appears
twice in the CSV, and the first prepared report counts it twice. The same check
passes on the second, corrected report, and jig confirms that `orders.csv`
stayed byte-for-byte unchanged.

The check really runs, but no AI is involved. The demo shows how jig accepts or
rejects a result. It does not show money saved, or how often jig catches an
agent's mistakes; we have no benchmark for that yet.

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

A simple agent loop re-prompts the model until it says "done". An unattended agent can weaken a test, skip an edge case, or claim it verified an output it never opened. jig puts these gates outside the model:

| Failure mode without jig | What jig enforces |
| --- | --- |
| Agent edits or weakens a failing test to pass | **`checks.protect()`** snapshots `.jig/checks/`, `brief.json`, `reviews`, and `verdict.md` before every maker run and restores them afterwards. |
| Agent writes *"all numbers match"* without reading the output | **Paired tool receipts** reject an acceptance claim unless its quoted passage appears in a `Read`, `Bash`, or `WebFetch` result from that same session. |
| Source inputs get silently modified or corrupted | **Goal-start SHA-256 inventory** (`_preserved`) verifies protected input files byte-for-byte before completion. |
| Rate limits (`429`), disconnects, or restarts kill overnight runs | **Atomic checkpoints & backoff** resume cleanly; inspect anytime via `jig --status` or the local dashboard (`jig --web`). |

- **Tune rigor vs. token budget** — Default is **3 consecutive reviews** (`--reviews 3`). Each is a full model session and costs tokens. `--reviews 1` is cheaper and keeps check protection and receipt matching.
- **Zero runtime dependencies** — Pure Python 3.10+ stdlib + vanilla HTML/CSS/JS. Install via `uv`/`pipx` or ship one byte-for-byte reproducible `jig.pyz`. The local dashboard (`jig --web`) needs no sign-in on `127.0.0.1`; on a shared machine, [set a password](SECURITY.md#shared-machines).

---

## Supported harnesses

Run `jig --list-harnesses` to inspect detected CLIs and capability tiers. By default (`harness = "auto"`), jig selects the first installed CLI on `PATH`.

| Harness | Command | Status | Highlights |
| --- | --- | --- | --- |
| **`auto`** *(default)* | Auto-detect on `PATH` | Built-in | Picks `claude → codex → gemini → opencode → command` automatically. |
| **`claude`** | `claude -p` | Primary | Most complete: per-path write ACLs, read-only specialists, resume, subagents, live transcripts. |
| **`command`** | User command (`JIG_HARNESS_CMD`) | Subprocess-tested | Connect GitHub Copilot CLI, DeepSeek CLI, Aider, or custom scripts ([examples](examples/harnesses/README.md)). |
| **`codex`** | `codex exec --json` | *Experimental* | Workspace-write / read-only sandboxes, `--skip-git-repo-check`, read & command receipts. |
| **`gemini`** | `gemini -p --output-format stream-json` | *Experimental* | Streaming JSONL tool receipts (`Read`, `Bash`, `WebFetch`), delta text, and token stats. |
| **`opencode`** | `opencode run --format json` | *Experimental* | Multi-provider CLI (DeepSeek, OpenRouter, Ollama, Anthropic, OpenAI, Google) with `step_finish` accounting. |

*Experimental* means tested against simulated event streams, not in a complete live run. See the
[compatibility notes](docs/harnesses.md#what-has-been-tested), and please [report](https://github.com/congzhang0/jig/issues) what works or breaks.

---

## How the loop works

```text
Goal ─► Planner (files only) ─► Specialist Panel ─► Maker (protected checks) ─► Audit ─► Receipt Gate (×N) ─► ✓
```

1. **Plan & Protect (`start`)** — A file-only reviewer writes `.jig/brief.json`, `## Plan`, and `.jig/checks/`. Independent read-only specialists challenge weak checks before work begins.
2. **Build (`build`)** — The maker delivers the slice. Any edit to `.jig/checks/`, `brief.json`, `reviews`, or `verdict.md` is rolled back; optional isolated `trial` races test competing single-file drafts.
3. **Audit (`audit` → `slice`)** — Fresh reviewers hunt regressions and edge cases outside the test suite.
4. **Receipt Gate (`accept` × `N`)** — `N` consecutive fresh reviewers (default `3`, configurable `1`–`5` via `--reviews`) inspect the exact same SHA-256 handoff snapshot and back their claims with paired tool receipts. Any file edit resets the streak.

### What jig does not guarantee

- **Receipts are not proof of correctness.** They show that a tool returned the quoted passage in that session, not that the reviewer understood it or drew the right conclusion.
- **Reviewers are models too.** Repeated reviews can share the same blind spot, especially with the same model. Checks are also written by a model, so read `.jig/checks/` for work that matters.
- **Protection is rollback, not a security boundary.** The agent runs with your account's permissions. On Linux, `bwrap` separates processes only; it does not restrict files or network access.
- **More verification costs more.** Planning, specialists, audits and reviews all use tokens. One live run of the 10-row [reconciliation example](examples/quickstart/README.md#one-recorded-run) took 67 minutes and about 9.6 million tokens, mostly cache reads in the session we inspected, even with a single acceptance review. For a small change you can check yourself, running your agent directly is usually better.
- **No effectiveness benchmark yet.** We have no published data on defect detection, false alarms or cost compared with a plain agent loop.

---

## Local-first dashboard

Run `jig --web` to monitor live sessions, check heatmaps, matched tool receipts, git diffs, file previews, webhooks (`json`, `slack`, `discord`, `teams`), and `#/settings` diagnostics at `http://127.0.0.1:8765/`:

<div align="center">
<img src="docs/assets/dashboard.png" alt="jig dashboard showing one wish, its checks and its plan" width="820">
<br/><sub>The real dashboard, showing sample data rather than a live agent run.</sub>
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

- [Reconciliation sandbox](examples/quickstart/README.md) — A small live example with a known answer
- [Harnesses & Multi-Provider Guide](docs/harnesses.md) — What has been tested, `auto` detection, and custom adapters
- [Configuration, CLI & Dashboard Reference](docs/configuration.md) — Env vars, `--reviews`, `--status`, team/LAN auth, module map
- [ComfyUI Media Pipeline](docs/comfyui.md) — Optional config-driven still & video rendering batches
- [Open-Core Site Overlays](docs/site-overlay.md) — Bundle internal defaults into `jig.pyz` via `build.py --overlay`
- [Security Policy](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)

---

## Trust & License

- **Not a sandbox**: Makers execute shell commands and edit files without prompting. Use a dedicated OS account, container, or VM for untrusted inputs or goals.
- **Bring-Your-Own-CLI**: jig invokes your officially installed CLIs directly and never bundles binaries or proxies consumer OAuth tokens. Independent MIT project; not affiliated with Anthropic, OpenAI, Google, GitHub, or DeepSeek.
- **License**: [MIT](LICENSE)
