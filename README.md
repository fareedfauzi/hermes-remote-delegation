# hermes-remote-delegation

A small, community **Hermes Agent skill** that lets one Hermes install hand
**reasoning-only** tasks to another Hermes install on a different machine, over
Tailscale, using the worker's native Hermes API Server.

It is a skill, not a plugin, server, or orchestrator. It has no database, no
background daemon, and no message broker.

> **Status: experimental (0.1.0).** Tested against a local mock of the Hermes API
> Server endpoints. It has not been run against a live Hermes gateway in this
> repository's CI. Check the troubleshooting guide before relying on it.

```mermaid
sequenceDiagram
    participant M as Master Hermes (you)
    participant W as Worker Hermes (other machine)
    M->>W: GET /v1/capabilities, GET /v1/toolsets (over Tailscale HTTPS)
    W-->>M: toolsets = [] (reasoning-only), run_submission = true
    M->>W: POST /v1/runs  (Idempotency-Key, input = task text)
    W-->>M: 202 {run_id, status, replayed}
    loop until terminal state
        M->>W: GET /v1/runs/{run_id}
        W-->>M: {status: running | completed | failed | ...}
    end
    W-->>M: output (text only)
```

## Contents

1. [What it does (and does not do)](#what-it-does-and-does-not-do)
2. [Prerequisites](#1-prerequisites)
3. [Prepare the worker](#2-prepare-the-worker)
4. [Expose the worker over Tailscale HTTPS](#3-expose-the-worker-over-tailscale-https)
5. [Install the skill on the master](#4-install-the-skill-on-the-master)
6. [Register the worker](#5-register-the-worker)
7. [Verify](#6-verify)
8. [Run a delegated task](#7-run-a-delegated-task)
9. [Check, cancel, and retry](#8-check-cancel-and-retry)
10. [Uninstall](#9-uninstall)
11. [Troubleshooting](docs/troubleshooting.md)

## What it does (and does not do)

| Does | Does not |
| --- | --- |
| Sends text tasks to an enabled worker's `/v1/runs` | Let the worker run tools, commands, or file operations |
| Checks the worker's live `/v1/toolsets` and refuses to run if any toolset is enabled | Discover workers automatically |
| Reads a per-worker Bearer key from an environment variable | Store or print API keys |
| Refuses plain HTTP except for `localhost` | Use Tailscale Funnel or any public exposure |
| Uses `Idempotency-Key` so a retried submission returns the same run | Replace Hermes' own session or memory handling |

## 1. Prerequisites

- Two or more Hermes Agent installs. Each one is independent, with its own profile and model setup.
- Python 3 on the master (tested with 3.14). The CLI is stdlib-only. PyYAML is optional; without it the registry must be JSON.
- Tailscale on both machines, joined to the same tailnet.
- Hermes' built-in API Server enabled on each worker, with a strong key (at least 16 characters; Hermes refuses weak or placeholder keys at startup).

## 2. Prepare the worker

On **each worker** (the machine that will do the thinking). The worker installer does steps 1 and 2 for you. It does not restart Hermes.

1. Run the worker installer from this repository's `worker/` folder:

   - Linux or macOS: `./worker/install-worker.sh`
   - Windows (cmd or PowerShell): `worker\install-worker.bat`

   It uses `HERMES_HOME` if set, otherwise `~/.hermes` (Linux/macOS) or `%LOCALAPPDATA%\hermes` (Windows). It then does two things:
   - **`config.yaml`**: sets `platform_toolsets.api_server: []`, so the API server exposes no toolsets. Other platforms and comments are kept.
   - **`.env`**: keeps an existing `API_SERVER_KEY` of at least 16 characters. A missing, short, or placeholder key is replaced with a freshly generated one. The key is written only to `.env` and is never printed.

   Both files are backed up as `*.bak-<timestamp>` before any change. Add `--dry-run` to see what would change without writing anything. Running it again changes nothing.

   If it refuses (for example, `platform_toolsets` is written inline), it changes nothing and tells you what to edit by hand.

2. Restart the Hermes gateway so it reads the new `.env` and `config.yaml`.

   An explicit empty list is saved as a choice, so Hermes does not fall back to its default toolsets. However, Hermes can still re-add some non-configurable platform toolsets to an empty list. Do not assume the config line alone is enough: `delegate.py health` (step 6) reads the worker's live `/v1/toolsets` and is the actual check.
3. Confirm the API server is listening locally:

   ```bash
   curl -s http://127.0.0.1:8642/health
   ```

   You should see `{"status": "ok", "platform": "hermes-agent", ...}`. The default port is 8642; change it with `API_SERVER_PORT`.

## 3. Expose the worker over Tailscale HTTPS

Use `tailscale serve` to publish the worker's local API to your tailnet only. Do **not** use `tailscale funnel`, which would make it public.

```bash
tailscale serve --bg --https=443 http://127.0.0.1:8642
tailscale serve status
```

Your worker's URL is then `https://<machine>.<tailnet>.ts.net` (port 443, the default). Use that exact URL in the registry. Forwarding a port does not need root. If your tailnet's HTTPS certificates are not enabled, `tailscale serve` prompts you to enable them.

## 4. Install the skill on the master

```bash
git clone https://github.com/fareedfauzi/hermes-remote-delegation.git
cd hermes-remote-delegation
./install.sh
```

This copies the skill to `~/.hermes/skills/autonomous-ai-agents/remote-delegation/` and creates `~/.hermes/delegation/agents.yaml` (copied from the example, all workers disabled). Set `HERMES_HOME` to target a different profile. The installer does not need root, and it never reads or writes API keys.

## 5. Register the worker

Edit `~/.hermes/delegation/agents.yaml` (keep it `chmod 600`):

```yaml
agents:
  - name: worker-a
    url: https://worker-a.your-tailnet.ts.net
    key_env: HERMES_WORKER_A_API_KEY
    enabled: true
    timeout_seconds: 20
```

Then export the key in the master's environment. Do not write the value into the file:

```bash
export HERMES_WORKER_A_API_KEY='...the worker's API_SERVER_KEY...'
```

Workers are disabled until you set `enabled: true`. The CLI refuses to run a disabled worker.

## 6. Verify

```bash
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py list
python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py health worker-a
```

Expected `health` output:

```text
worker-a: health=ok idempotency=yes enabled_toolsets=none
```

If `health` shows `enabled_toolsets=[...]` or a `WARN`, go back to step 2 on the worker. `run` will refuse until the worker has no enabled toolsets.

## 7. Run a delegated task

```bash
D=~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py
python3 $D run worker-a "Review this function for off-by-one errors: ..." --timeout 600
```

The command submits the run, polls until it reaches a terminal state (`completed`, `failed`, `cancelled`, or `interrupted`), and prints the worker's text. Write tasks so they are self-contained. The worker does not see your conversation or files.

Exit codes: `0` completed, `1` run failed, cancelled, or interrupted, `2` configuration or worker error, `3` still running when the wait ended.

## 8. Check, cancel, and retry

```bash
python3 $D run worker-a "long task" --no-wait          # prints local_id and run_id, returns at once
python3 $D status <local_id>                           # poll later
python3 $D cancel <local_id>                           # ask the worker to stop
python3 $D run worker-a "same task" --idempotency-key job-42   # safe to retry after a network error
```

Local run records live in `~/.hermes/delegation/runs.json` (mode `600`, last 200 runs).

## 9. Uninstall

```bash
./install.sh --uninstall
```

This removes only the skill directory, and only if it has the marker file the installer created. It keeps `agents.yaml` and `runs.json`; delete them yourself if you no longer want them. Unset the key variable from your shell, and on each worker remove the mapping with `tailscale serve --https=443 http://127.0.0.1:8642 off`.

## Development

```bash
python3 -m unittest discover -s tests -v
```

The tests start a local mock of the Hermes API Server endpoints on `127.0.0.1`. They need no network access and no real Hermes install. The mock covers auth failures, redirects, reasoning-only refusal, idempotent replay and conflict, timeout, and cancel.

`worker/configure_worker.py` is the shared logic behind `install-worker.sh` and `install-worker.bat`. `tests/test_worker.py` covers its config and `.env` edits, dry run, backups, idempotence, and permissions. The `.bat` file has not been executed in this project's CI or on Windows; the `.sh` file is run in tests and by hand on Linux.

## Security

See the points in [step 2](#2-prepare-the-worker) and the rules in `SKILL.md`. In short: HTTPS with certificate verification, redirects are refused, plain HTTP only on localhost, keys only from environment variables, and no task text is logged beyond the local run record. Report security issues privately to the maintainer rather than in a public issue.

## Limitations

- Reasoning-only is enforced by configuration on the worker plus a check by the master before each run. The master cannot force a remote Hermes to disable its tools. `health` and `run` refuse only when the worker reports enabled toolsets, and Hermes may re-add platform toolsets to an empty list, so verify with `health` after any worker change.
- No streaming of progress. `run` polls the run status.
- No automatic worker discovery, retries of failed runs, or load balancing.
- Live cross-machine behaviour depends on your Hermes version. The endpoints used here were checked against the Hermes source (`gateway/platforms/api_server.py`, `api_server_runs.py`); behaviour may change between releases.

## License

MIT. See [LICENSE](LICENSE).
