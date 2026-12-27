---
name: jig
description: Use when the user asks to run jig, inspect a jig wish, or rerun its acceptance checks. Distinguish checking existing work from authorizing an autonomous delivery run.
---

# jig

Use the `jig` CLI in the user's trusted workspace. Resolve the requested
project directory to an absolute path (`ROOT` below). Always use the same
`--root`. Pass arguments literally, not as interpolated shell code.

- Inside `JIG_SESSION`, never launch another loop. Only run `--check` on
  the session root when permitted. Skip all setup and other commands.
- Otherwise, use `jig --version` to confirm the CLI is installed. If missing,
  suggest `uv tool install jig-loop` or `pipx install jig-loop`. Do not install silently.

## Pick the least intrusive action

| User intent | Command |
| --- | --- |
| Try jig without a project or agent | `jig --demo` |
| Inspect progress or results | `jig --root ROOT --status` |
| Rerun existing checks, no maker | `jig --root ROOT --check` |
| Resume a stopped run, when explicitly requested | `jig --root ROOT` |
| Start or revise a goal, when explicitly authorized to edit files | `jig --root ROOT -- "GOAL"` |

For checks, look for `.jig/checks/` first. Missing checks are not a pass;
do not invent checks or start a maker to satisfy a check-only request.
Python checks execute project code and Markdown judges can use a model.
Never edit `.jig/` or weaken the review count to get a pass.

Before starting or resuming, run `jig --doctor` and inspect any existing
wish with `--status`. Do not start a second writer on a running project.
Use the user's goal as one literal argument; a leading `@` reads a file,
so use that form only for a goal file the user specified. Use the host's
background task facility when available; otherwise run in the foreground.
Do not promise that a job survives closing the host.

Report the root, actual status, failing checks and next action. A successful
launch or a green `--check` is not acceptance. Only report the wish accepted
when `--status` shows `[accepted]` for that root.
