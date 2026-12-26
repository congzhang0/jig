#!/usr/bin/env bash
# Example bridge for connecting an arbitrary headless CLI agent via `JIG_HARNESS=command`.
set -euo pipefail

PROMPT="$(cat)"
read -r -a CLI_ARGS <<< "${AGENT_CLI:-my-agent-cli}"

# Replace CLI_ARGS with the headless command and flags of your chosen agent
# (for example: DeepSeek CLI, GitHub Copilot CLI, Aider, or a custom API script).
if [[ -n "${JIG_MODEL:-}" ]]; then
  printf '%s\n' "$PROMPT" | "${CLI_ARGS[@]}" --model "$JIG_MODEL"
else
  printf '%s\n' "$PROMPT" | "${CLI_ARGS[@]}"
fi
