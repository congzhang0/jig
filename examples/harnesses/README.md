# Custom Harness Wrappers (`command` harness)

Use `JIG_HARNESS=command` and `JIG_HARNESS_CMD` to connect **any** headless CLI agent (such as GitHub Copilot CLI, DeepSeek CLI, Antigravity CLI, or Aider) to jig without modifying jig's Python source.

## Contract

jig executes your command inside the project working directory with:
- **stdin**: Full session prompt
- **env**:
  - `JIG_ROLE` — `"builder"`, `"reviewer (start)"`, `"reviewer (accept)"`, `"specialist:<name>"`, `"judge"`, or `"trial"`
  - `JIG_HARNESS_SID` — Unique session UUID
  - `JIG_MODEL` — Configured `preferred_model` (if set)
  - `JIG_SYSTEM_PROMPT` — System instruction (for `specialist` / `judge`)
  - `JIG_TRIAL_TARGET` — Single-file target path (for `trial`)
- **stdout**: Either plain text ending in `DONE` (or `PASS`/`FAIL` for judges, `CLEAR`/`GAP`/`REVIEW` for specialists), or newline-delimited JSON matching jig's canonical event schema (see [docs/harnesses.md](../../docs/harnesses.md)).

## Usage example

```bash
chmod +x examples/harnesses/generic-wrapper.sh
export JIG_HARNESS=command
export JIG_HARNESS_CMD="$PWD/examples/harnesses/generic-wrapper.sh"
jig --doctor
```
