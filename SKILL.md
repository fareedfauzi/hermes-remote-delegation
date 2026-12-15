---
name: remote-delegation
description: "Delegate tasks to other Hermes Agent installs over Tailscale via their native API Server. Workers are reasoning-only by default; a worker can be opted in to tools (allowlisted toolsets). Can discover candidate workers on the tailnet."
version: 0.1.0
author: fareedfauzi (community)
license: MIT
metadata:
  hermes:
    tags: [delegation, remote, tailscale, api-server, multi-agent]
    homepage: https://github.com/fareedfauzi/hermes-remote-delegation
---

# Remote delegation

Use this skill when the user asks you to hand a task to another Hermes Agent they run on a
different machine. By default a worker is `reasoning`: it answers with text and runs no tools.
A worker registered with `mode: tools` may run only the toolsets listed in its `allow_toolsets`,
and only when the user has asked for work that needs them.

## Commands

All commands use the CLI in this skill directory:

```bash
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py list
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py health [agent]
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py run <agent> "<task>" [--timeout 600]
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py run <agent> "<task>" --no-wait
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py status <local-id|run-id>
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py cancel <local-id|run-id>
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py discover
```

Exit codes: `0` completed, `1` run failed/cancelled/interrupted, `2` config or worker
error, `3` still running when the wait timed out (use `status` later).

## Procedure

1. Run `list` to see which workers are enabled. Only use enabled workers.
2. Run `health <agent>`. If it warns that runs will be refused, do not run the task there.
3. Run `run <agent> "<task>"`. Pass a self-contained task: include all context the worker needs,
   because it has no access to this conversation or to your files.
4. If the wait times out, check with `status <local-id>` rather than submitting again.
   To retry a submission safely after a network error, pass the same `--idempotency-key`.
5. Report the worker's text to the user and say which machine produced it.

## Rules

- Never send secrets, tokens, credentials or private files in a task.
- Ask a worker to use tools only when the user asked for that work, and only on a worker
  with `mode: tools`. `run` refuses any worker whose live toolsets fall outside its mode.
- Never submit a task that asks a worker to read or change files, or run commands, unless
  the user requested exactly that on that worker. Approval-gated actions are denied on workers
  by default (`unattended_mode: deny`).
- `discover` only lists candidates. Never enable a discovered worker unless the user asks.
- Never print or log the worker's API key. Keys come from environment variables.
- Do not enable or edit workers in `agents.yaml` unless the user asks you to.
