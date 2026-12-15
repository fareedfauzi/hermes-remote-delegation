---
name: remote-delegation
description: "Delegate reasoning-only tasks to other Hermes Agent installs over Tailscale via their native API Server. Workers run with zero toolsets; they return text only."
version: 0.1.0
author: fareedfauzi (community)
license: MIT
metadata:
  hermes:
    tags: [delegation, remote, tailscale, api-server, multi-agent]
    homepage: https://github.com/fareedfauzi/hermes-remote-delegation
---

# Remote delegation (reasoning-only)

Use this skill when the user asks you to hand a thinking task (analysis, drafting,
review, summarisation, planning) to another Hermes Agent they run on a different
machine. The worker answers with text. It does not run tools, touch its filesystem,
or execute commands.

## Commands

All commands use the CLI in this skill directory:

```bash
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py list
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py health [agent]
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py run <agent> "<task>" [--timeout 600]
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py run <agent> "<task>" --no-wait
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py status <local-id|run-id>
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py cancel <local-id|run-id>
```

Exit codes: `0` completed, `1` run failed/cancelled/interrupted, `2` config or worker
error, `3` still running when the wait timed out (use `status` later).

## Procedure

1. Run `list` to see which workers are enabled. Only use enabled workers.
2. Run `health <agent>`. If it warns that toolsets are enabled, do not run the task there.
3. Run `run <agent> "<task>"`. Pass a self-contained task: include all context the worker needs,
   because it has no access to this conversation or to your files.
4. If the wait times out, check with `status <local-id>` rather than submitting again.
   To retry a submission safely after a network error, pass the same `--idempotency-key`.
5. Report the worker's text to the user and say which machine produced it.

## Rules

- Never send secrets, tokens, credentials or private files in a task.
- Never ask a worker to run commands, read files, or use tools. The worker refuses
  this policy by design: `run` checks that its toolsets are empty before submitting.
- Never print or log the worker's API key. Keys come from environment variables.
- Do not enable or edit workers in `agents.yaml` unless the user asks you to.
