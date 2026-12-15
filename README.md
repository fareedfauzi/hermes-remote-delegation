# hermes-remote-delegation

Send a task from one [Hermes Agent](https://github.com/NousResearch/hermes-agent) install to another one on a different machine, over Tailscale.

> **Experimental (0.1.0).** Tested against a mock of the Hermes API Server, not a live gateway yet. Read [troubleshooting](docs/troubleshooting.md) first if something fails.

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

## Quick tutorial

You need two machines on the same Tailscale network, each with Hermes installed. The **worker** does the work; the **master** sends tasks.

### 1. Set up the worker

Run this on the worker machine, from this repo's `worker/` folder:

```bash
./install-worker.sh        # Linux / macOS
worker\install-worker.bat  # Windows
```

It turns on Hermes' API server and generates a key (never printed). It also sets `approvals.mode: off` so tasks run without prompts. Use `--safe` to skip that.

Then restart Hermes:

```bash
hermes gateway run --replace
```

### 2. Share the worker over Tailscale

On the worker:

```bash
tailscale serve --bg --https=443 http://127.0.0.1:8642
```

Your worker URL is `https://<machine>.<tailnet>.ts.net`. Do not use `tailscale funnel`; it makes the worker public.

### 3. Install on the master

```bash
git clone https://github.com/fareedfauzi/hermes-remote-delegation.git
cd hermes-remote-delegation
./install.sh
```

The installer asks for your worker's **name** and **URL** and saves them to `~/.hermes/delegation/agents.yaml`. It never asks for the key. Skip the prompt by pressing Enter, and edit `agents.yaml` by hand later (see `agents.example.yaml`).

### 4. Add the key

Set the key in your shell. The key is on the **worker** machine, in its Hermes `.env` file:

- Linux / macOS: `~/.hermes/.env`
- Windows: `%LOCALAPPDATA%\hermes\.env`
- If you set `HERMES_HOME`, the file is `.env` inside that folder.

Open the file, find the line starting with `API_SERVER_KEY=`, and copy the value after the `=` (no quotes). Then, on the master:

```bash
export HERMES_WORKER_A_API_KEY='paste-key-here'
```

### 5. Check it works

```bash
D=~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py
python3 $D health worker-a
```

You should see `health=ok`. Then send a task:

```bash
python3 $D run worker-a "Summarise what a TCP three-way handshake is."
```

The command waits for the answer and prints it. Each task must be self-contained, because the worker cannot see your chat.

### Fire and forget

```bash
python3 $D run worker-a "long analysis task" --no-wait   # returns a local_id immediately
python3 $D status <local_id>                             # check later
```

## Finding workers automatically

```bash
python3 $D discover
```

This lists Hermes servers on your online Tailscale devices. It sends no key and enables nothing. Copy the snippet you want into `agents.yaml`.

## Letting a worker run tools

By default a worker only answers; it cannot run commands or touch files. To allow tools, change both sides:

1. **Worker** `config.yaml`:
   ```yaml
   platform_toolsets:
     api_server: [terminal, file]
   ```
   Then restart with `hermes gateway run --replace`. Edit this by hand; re-running the installer resets it.
2. **Master** `agents.yaml`, add `mode: tools` and the same list in `allow_toolsets: [terminal, file]`.

`run` refuses if the worker has any toolset not on your list. Tools run with the worker user's permissions, so only do this on machines you control.

## Commands

| Command | What it does |
| --- | --- |
| `list` | Show workers |
| `health <name>` | Check a worker and its toolsets |
| `run <name> "task"` | Send a task and wait |
| `status <local_id>` | Check a run |
| `cancel <local_id>` | Stop a run |
| `discover` | Find Hermes servers on your tailnet |

Add `--idempotency-key <key>` to `run` to retry safely after a network error.

## Uninstall

```bash
./install.sh --uninstall
```

This removes the skill only. Your `agents.yaml` and run history stay. On the worker, stop sharing with `tailscale serve --https=443 http://127.0.0.1:8642 off`.

## More

- [Troubleshooting](docs/troubleshooting.md)
- Skill rules for Hermes: [SKILL.md](SKILL.md)
- Run the tests: `python3 -m unittest discover -s tests -v` (no network or Hermes install needed)

MIT licence, see [LICENSE](LICENSE).
