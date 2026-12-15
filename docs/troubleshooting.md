# Troubleshooting

Run `delegate.py health` first. Most problems show up there.

| Symptom | Cause | Fix |
| --- | --- | --- |
| `registry not found` | No `agents.yaml` yet | Run `./install.sh`, then edit `~/.hermes/delegation/agents.yaml`. |
| `install PyYAML ... or use a JSON registry` | The YAML file was read without PyYAML | `pip install pyyaml`, or write the registry as JSON. |
| `url must start with https://` | Plain HTTP to a non-local host | Publish the worker with `tailscale serve --https=443` and use the `https://<machine>.<tailnet>.ts.net` URL. |
| `url must not contain credentials` / query | URL includes user info, `?`, or `#` | Use the bare base URL. |
| `redirect refused (HTTP 30x)` | The worker URL redirects | Use the exact final URL. The client never follows redirects. |
| `cannot reach worker` | Tailscale is down, the serve mapping is missing, or the gateway is not running | `tailscale status`, `tailscale serve status`, and check the worker gateway. |
| `request timed out` | Worker is slow or unreachable | Raise `timeout_seconds` (max 120) or check the worker. |
| `environment variable X is not set` | The key is not exported in this shell | `export X=...` in the master's environment. |
| `HTTP 401: authentication failed` | Wrong key for that worker | Match the worker's `API_SERVER_KEY` exactly; the CLI never prints it. |
| `HTTP 403` | Key lacks permission | Check the worker's API key configuration. |
| `refusing to run; worker has toolsets enabled` | A `reasoning` worker (the default) reports enabled toolsets, or Hermes re-added a platform toolset to the empty list | Set `platform_toolsets.api_server: []` on the worker, restart it, and check `health` again. To allow tools instead, set `mode: tools` and `allow_toolsets` on the master (README "Tools mode"). |
| `refusing to run; worker has toolsets not in allow_toolsets` | A `tools` worker exposes a toolset you did not allow | Remove it on the worker's `platform_toolsets.api_server`, or add it to `allow_toolsets` if you want it. |
| `allow_toolsets requires mode: tools` / `mode: tools needs a non-empty allow_toolsets` / `mode must be one of` | Invalid registry entry | Fix `mode` and `allow_toolsets` in `agents.yaml`; `reasoning` takes no allow list. |
| `tailscale not found` (discover) | Tailscale CLI not on `PATH` | Install Tailscale, or pass `--tailscale PATH` or set `TAILSCALE_BIN`. |
| `tailscale status --json failed` (discover) | Tailscale is stopped or logged out | Run `tailscale status`, then `tailscale up`. |
| `no Hermes API servers found` (discover) | No online peer serves the API over HTTPS | On each worker run `tailscale serve --bg --https=443 http://127.0.0.1:8642` and restart Hermes. |
| `worker does not advertise run submission` | Hermes version lacks `/v1/runs` | Upgrade the worker's Hermes. |
| `HTTP 409: idempotency key was already used` | Same `--idempotency-key` with a different task | Use a new key for a new task. |
| `HTTP 429` | Worker is at `max_concurrent_runs` | Wait and retry with the same `--idempotency-key`. |
| `still running` (exit 3) | Wait ended before the worker finished | `status <local_id>` later. Do not resubmit. |
| `no local run matches` | Unknown id | `runs.json` only holds runs started from this master. Use the full `run_id`, or check the worker. |
| `runs.json is corrupt` | Interrupted write or manual edit | Move the file aside. Local history resets; worker runs are unaffected. |
| `config.yaml: platform_toolsets is written inline` (worker installer) | The worker's config uses a flow-style `platform_toolsets: {...}` line | Edit it by hand to `platform_toolsets:` with a nested `api_server: []`, then rerun the installer. Nothing was changed. |
| `error: edited config.yaml would not parse` (worker installer) | Unusual YAML that the edit could not handle | Nothing was written. Edit `platform_toolsets.api_server` by hand. |
| `approvals is written inline` / `approvals appears more than once` (worker installer) | `approvals` section is not in the simple block form | Edit `config.yaml` by hand to `approvals:` with a nested `mode: off`, or re-run with `--safe`. Nothing was changed. |
| `Python 3 is required` (worker installer) | No `python3`/`python`/`py` on PATH | Install Python 3 and retry. |
| `LOCALAPPDATA is not set` (Windows worker installer) | Unusual Windows session | Set `HERMES_HOME` to your Hermes folder and retry. |
| `refusing to overwrite` / `refusing to remove` (installer) | The skill directory has no marker file | Something else lives there. Move it aside, then retry. |

## Checking the worker by hand

```bash
curl -s https://<worker>.ts.net/health
curl -s -H "Authorization: Bearer $HERMES_WORKER_A_API_KEY" https://<worker>.ts.net/v1/toolsets
```

Do not paste your key into a shared terminal, issue, or log.
