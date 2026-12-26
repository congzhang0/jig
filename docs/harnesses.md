# Agent Harnesses

jig separates its **verification loop** (planning, check protection, specialist panels, evidence receipts, 3x acceptance gate) from the **underlying CLI agent harness** through `jiglib/harness.py`.

## Built-in harnesses

Run `jig --list-harnesses` to see which CLIs are detected on your `PATH` and what each adapter supports. By default (`harness = "auto"`), jig selects the first installed CLI on `PATH` in capability order:

`claude` -> `codex` -> `gemini` -> `opencode` -> `command` (fallback: `claude`).

| Harness | CLI | Status | `per_path_write_acl` | `read_only_tools` | `session_resume` | `subagents` | `stream_events` | `transcripts` |
| --- | --- | --- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`auto`** *(default)* | First installed CLI on `PATH` | Built-in | Inherits | Inherits | Inherits | Inherits | Yes | Inherits |
| **`claude`** | `claude -p` (Claude Code) | **Verified** *(native tier)* | Yes | Yes | Yes | Yes | Yes | Yes |
| **`command`** | Custom CLI (`JIG_HARNESS_CMD`) | **Verified** *(E2E tested)* | — | — | — | — | Yes | — |
| **`codex`** | `codex exec --json --skip-git-repo-check` (OpenAI Codex CLI) | *Protocol-verified* *(live CLI community-tested)* | — | Yes (`--sandbox read-only`) | — | — | Yes | — |
| **`gemini`** | `gemini -p --output-format stream-json --yolo` | *Protocol-verified* *(live CLI community-tested)* | — | — | — | — | Yes | — |
| **`opencode`** | `opencode run --format json` (OpenCode) | *Protocol-verified* *(live CLI community-tested)* | — | — | — | — | Yes | — |

> **Honest compatibility note:** `claude` is jig's full native tier (CLI flags verified against `claude 2.1.220`) and `command` is verified end-to-end with real subprocess execution. `codex` (including `--skip-git-repo-check` and safe single-file read receipt extraction), `gemini` (including streaming `delta: true` text chunks and `stats` tokens), and `opencode` (including `filePath` read receipts and multi-step `step_finish` token aggregation) all pass jig's full autonomous loop test suite (`start -> specialist panels -> build + tamper rollback -> audit -> slice -> accept`) against their documented JSONL stream schemas. Because upstream CLI flag/schema updates move quickly, community field reports and PRs for live Codex/Gemini/OpenCode releases are very welcome.

### Graceful capability degradation

Even when a CLI harness does not expose native per-path write ACLs (`per_path_write_acl: false`), jig still enforces two independent filesystem-level safety nets:

1. **`checks.protect()`** snapshots `.jig/goal.md`, `kind`, `brief.json`, `verdict.md`, and `.jig/checks/**` before every maker or check run and restores unauthorized mutations automatically.
2. **`project.proof_stamp()`** hashes every project file before and after every review session; any unintended edit immediately invalidates the review and triggers a `dispute` investigation.

---

## Selecting a harness

- **Automatic (default)**: Leave `harness = "auto"` (no setup required when any supported CLI is on `PATH`).
- **Interactive setup**: `jig --init`
- **CLI flag (per run)**: `jig --harness opencode "your goal"`
- **Environment variable**: `JIG_HARNESS=codex`
- **Dashboard**: **Settings -> Agent harness** (`~/.jig/config.json`)

---

## Multi-provider & DeepSeek usage (OpenCode & `command`)

- **OpenCode (`opencode`)**: Supports DeepSeek, OpenRouter, local Ollama, Anthropic, OpenAI, and Google endpoints out of the box via `opencode run --format json` (configured in OpenCode or via `gateway_url` / `api_key` / `preferred_model`).
- **Custom command (`command`)**: Connect GitHub Copilot CLI, DeepSeek CLI, Antigravity CLI, Aider, or your own wrapper script without editing jig's Python code. See [examples/harnesses/](../examples/harnesses/README.md).

```bash
export JIG_HARNESS=command
export JIG_HARNESS_CMD="$PWD/examples/harnesses/generic-wrapper.sh"
jig --doctor
```

jig invokes `harness_cmd` in the project directory with the prompt on `stdin` and context variables (`JIG_ROLE`, `JIG_HARNESS_SID`, `JIG_MODEL`, `JIG_SYSTEM_PROMPT`, `JIG_TRIAL_TARGET`).

---

## Implementing a native Python harness

Subclass `jiglib.harness.Harness` and register it via `jiglib.harness.register(...)`:

```python
from pathlib import Path
from jiglib.harness import Harness, register


class MyAgentHarness(Harness):
    name = "my-agent"
    display_name = "My Agent CLI"
    description = "Headless adapter for my-agent."
    capabilities = {
        "per_path_write_acl": False,
        "read_only_tools": True,
        "session_resume": False,
        "subagents": False,
        "stream_events": True,
        "transcripts": False,
    }

    def binary(self) -> str:
        return "my-agent"

    def maker_cmd(self, settings: Path, *, sid: str, resume: bool, alone: bool,
                  agents_json: str, strict_mcp: bool) -> list[str]:
        return [self.binary(), "run", "--json"]

    def reviewer_cmd(self, settings: Path, *, why: str, planning: bool, sid: str,
                     resume: bool, alone: bool, strict_mcp: bool, observe: bool) -> list[str]:
        return [self.binary(), "run", "--json"]

    def specialist_cmd(self, settings: Path, env: dict, *, system_prompt: str) -> list[str]:
        return [self.binary(), "run", "--read-only", "--json"]

    def judge_cmd(self, settings: Path, *, system_prompt: str) -> list[str]:
        return [self.binary(), "run", "--no-tools", "--json"]

    def trial_cmd(self, settings: Path, env: dict, *, target: str) -> list[str]:
        return [self.binary(), "run", "--json"]

    def normalize_events(self, raw_line: str) -> list[dict]:
        """Map one native JSONL line to zero or more jig canonical events."""
        ...

    def parse_result(self, output: str) -> dict:
        """Extract the final canonical result object from buffered stdout."""
        ...


register(MyAgentHarness())
```

### Canonical event schema

To participate in verifiable `Read`/`WebFetch`/`Bash` receipts during acceptance reviews and specialist inspections, `normalize_events()` should return dicts matching:

- Assistant tool call:
  `{"type": "assistant", "message": {"id": "...", "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "..."}}]}}`
- Tool result:
  `{"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "...", "is_error": false}]}}`
- Final turn summary:
  `{"type": "result", "is_error": false, "result": "...", "num_turns": 3, "modelUsage": {"model-name": {"inputTokens": 1200, "outputTokens": 300}}}`

---

## Bring-Your-Own-CLI & Trademark Notice

jig is an independent MIT-licensed project and is **not affiliated with, sponsored by, or endorsed by Anthropic, OpenAI, Google, GitHub, or DeepSeek**.

- jig never bundles, patches, or redistributes third-party agent binaries.
- jig never extracts, proxies, or resells consumer subscription OAuth credentials. Users install and authenticate their chosen official CLI directly on their own machine (and use API keys or authorized enterprise gateways for automated/team workflows in accordance with each provider's terms of service).
