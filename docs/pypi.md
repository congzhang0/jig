# jig — Don't let AI agents grade their own homework.

Give your CLI agent a goal. jig protects the acceptance checks, runs them outside
the agent, and requires fresh reviewers to back their claims with real tool
results before it marks the work complete. This makes false "done" claims
harder, not impossible: reviewers are models too.

## See the check engine reject a wrong report

```sh
uvx --from jig-loop jig --demo
```

The demo uses made-up data with a planted mistake: one order counted twice.
The first report fails, the corrected one passes, and jig checks the original
CSV's SHA-256 both times. It runs locally in a temporary directory, with no
model, account, or API key. It shows how the checks work, not how well an
agent performs or how much money you would save.

## Use it on your own project

```sh
uv tool install jig-loop  # or: pipx install jig-loop
jig --doctor
jig --root ./my-project "Fix the failing CSV import and add a regression test."
```

The package is `jig-loop`; the command is `jig`. Requires Python 3.10+ with
no third-party runtime dependencies. Live runs need a configured agent CLI
such as Claude Code. Codex, Gemini CLI and OpenCode support is experimental.
Agents can run commands and change files. Use a trusted workspace.

[What jig does not guarantee](https://github.com/congzhang0/jig#what-jig-does-not-guarantee) ·
[Quickstart](https://github.com/congzhang0/jig#quick-start) ·
[Agent setup](https://github.com/congzhang0/jig/blob/main/docs/harnesses.md) ·
[CLI reference](https://github.com/congzhang0/jig/blob/main/docs/configuration.md) ·
[Source and issues](https://github.com/congzhang0/jig)
