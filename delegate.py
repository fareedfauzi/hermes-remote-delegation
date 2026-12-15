#!/usr/bin/env python3
"""hermes-remote-delegation: send tasks to other Hermes Agent installs over Tailscale.

Talks to each worker's native Hermes API Server (/health, /v1/capabilities,
/v1/toolsets, /v1/runs, /v1/runs/{id}, /v1/runs/{id}/stop). Standard library only;
PyYAML is used for the registry when installed, and a JSON registry works without it.

Commands: list, health, run, status, cancel.  Exit codes: 0 ok, 1 run ended
failed/cancelled/interrupted, 2 usage/config/worker error, 3 run still running at timeout.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

TERMINAL_STATES = frozenset({"completed", "failed", "cancelled", "interrupted"})
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
TOOLSET_RE = re.compile(r"^[a-z][a-z_]{0,31}$")
MODES = ("reasoning", "tools")
DISCOVER_TIMEOUT = 5
MAX_TASK_BYTES = 16_000
MAX_RESPONSE_BYTES = 1_000_000
MAX_STATE_RUNS = 200
DEFAULT_TIMEOUT = 20
DEFAULT_WAIT = 600
POLL_INTERVAL = 2.0

EXIT_OK, EXIT_RUN_FAILED, EXIT_ERROR, EXIT_TIMEOUT = 0, 1, 2, 3


class DelegateError(Exception):
    """A user-facing failure. Messages never contain tokens."""


@dataclass(frozen=True)
class Agent:
    name: str
    url: str
    key_env: str
    enabled: bool
    timeout: int
    # "reasoning": the worker must expose zero toolsets (the default).
    # "tools": the worker may expose only the toolsets listed in allow_toolsets.
    mode: str = "reasoning"
    allow_toolsets: tuple = ()


@dataclass
class Response:
    status: int
    payload: Any
    headers: Any


# ---------------------------------------------------------------- registry

def home_dir() -> Path:
    override = os.environ.get("HERMES_DELEGATION_HOME")
    if override:
        return Path(override).expanduser()
    return Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser() / "delegation"


def default_config_path() -> Path:
    return Path(os.environ.get("HERMES_DELEGATION_CONFIG", str(home_dir() / "agents.yaml"))).expanduser()


def validate_url(name: str, url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("https", "http"):
        raise DelegateError(f"{name}: url must start with https:// (got {parts.scheme or 'no scheme'})")
    if not parts.hostname:
        raise DelegateError(f"{name}: url has no host")
    if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS:
        raise DelegateError(f"{name}: plain http is allowed only for localhost; use https (e.g. tailscale serve)")
    if parts.username or parts.password:
        raise DelegateError(f"{name}: url must not contain credentials")
    if parts.query or parts.fragment:
        raise DelegateError(f"{name}: url must not contain a query or fragment")
    return url.rstrip("/")


def _parse_registry_text(text: str, path: Path) -> Any:
    try:
        import yaml  # type: ignore
    except ImportError:
        yaml = None
    if yaml is not None:
        return yaml.safe_load(text)
    try:  # JSON is a YAML subset, so a JSON registry works without PyYAML.
        return json.loads(text)
    except ValueError as exc:
        raise DelegateError(f"{path}: install PyYAML (pip install pyyaml) or use a JSON registry") from exc


def load_registry(path: Path) -> dict[str, Agent]:
    if not path.exists():
        raise DelegateError(f"registry not found: {path} (copy agents.example.yaml there)")
    data = _parse_registry_text(path.read_text(encoding="utf-8"), path)
    entries = (data or {}).get("agents") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise DelegateError(f"{path}: expected a top-level 'agents' list")
    agents: dict[str, Agent] = {}
    for raw in entries:
        if not isinstance(raw, dict):
            raise DelegateError(f"{path}: every agent entry must be a mapping")
        name = str(raw.get("name", ""))
        if not NAME_RE.match(name):
            raise DelegateError(f"invalid agent name {name!r} (lowercase letters, digits, hyphens)")
        if name in agents:
            raise DelegateError(f"duplicate agent name {name!r}")
        key_env = str(raw.get("key_env", ""))
        if not re.match(r"^[A-Z_][A-Z0-9_]*$", key_env):
            raise DelegateError(f"{name}: key_env must name an environment variable (e.g. HERMES_{name.upper()}_API_KEY)")
        timeout = int(raw.get("timeout_seconds", DEFAULT_TIMEOUT))
        timeout = min(max(timeout, 1), 120)
        mode = str(raw.get("mode", "reasoning"))
        if mode not in MODES:
            raise DelegateError(f"{name}: mode must be one of {', '.join(MODES)} (got {mode!r})")
        allow_raw = raw.get("allow_toolsets") or []
        if not isinstance(allow_raw, list):
            raise DelegateError(f"{name}: allow_toolsets must be a list of toolset names")
        allow = tuple(str(t) for t in allow_raw)
        bad = [t for t in allow if not TOOLSET_RE.match(t)]
        if bad:
            raise DelegateError(f"{name}: invalid toolset name(s) in allow_toolsets: {bad}")
        if mode == "reasoning" and allow:
            raise DelegateError(f"{name}: allow_toolsets requires mode: tools (reasoning workers have none)")
        if mode == "tools" and not allow:
            raise DelegateError(f"{name}: mode: tools needs a non-empty allow_toolsets list")
        agents[name] = Agent(
            name=name,
            url=validate_url(name, str(raw.get("url", ""))),
            key_env=key_env,
            enabled=raw.get("enabled") is True,
            timeout=timeout,
            mode=mode,
            allow_toolsets=allow,
        )
    return agents


def get_agent(agents: dict[str, Agent], name: str) -> Agent:
    if name not in agents:
        raise DelegateError(f"unknown agent {name!r}; known: {', '.join(sorted(agents)) or 'none'}")
    return agents[name]


def require_enabled(agents: dict[str, Agent], name: str) -> Agent:
    agent = get_agent(agents, name)
    if not agent.enabled:
        raise DelegateError(f"{name} is disabled in the registry; set enabled: true to allow runs")
    return agent


def _token(agent: Agent) -> str:
    token = os.environ.get(agent.key_env, "")
    if not token:
        raise DelegateError(f"{agent.name}: environment variable {agent.key_env} is not set")
    return token


# ---------------------------------------------------------------- HTTP

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise DelegateError(f"redirect refused (HTTP {code}); configure the exact worker URL")


_OPENER = urllib.request.build_opener(
    _NoRedirect,
    urllib.request.HTTPSHandler(context=ssl.create_default_context()),  # verifies certificates
)


def _http_error_message(agent: Agent, status: int, payload: Any) -> str:
    detail = ""
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        detail = str(payload["error"].get("message", ""))[:200]
    hints = {
        401: f"authentication failed; check the key in {agent.key_env}",
        403: f"forbidden; the key in {agent.key_env} lacks permission",
        404: "not found on the worker",
        409: "idempotency key was already used with a different request",
        429: "worker is at its concurrency limit; retry later",
    }
    base = hints.get(status, "worker returned an error")
    return f"{agent.name}: HTTP {status}: {base}" + (f" ({detail})" if detail else "")


def request(agent: Agent, method: str, path: str, *, auth: bool = True,
            body: Optional[dict] = None, headers: Optional[dict] = None) -> Response:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = {"Accept": "application/json"}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    if auth:
        hdrs["Authorization"] = f"Bearer {_token(agent)}"
    hdrs.update(headers or {})
    req = urllib.request.Request(agent.url + path, data=data, method=method, headers=hdrs)
    try:
        with _OPENER.open(req, timeout=agent.timeout) as resp:
            status, raw, resp_headers = resp.status, resp.read(MAX_RESPONSE_BYTES + 1), resp.headers
    except urllib.error.HTTPError as exc:
        try:
            status, raw, resp_headers = exc.code, exc.read(MAX_RESPONSE_BYTES + 1), exc.headers
        finally:
            exc.close()
    except urllib.error.URLError as exc:
        raise DelegateError(f"{agent.name}: cannot reach worker ({exc.reason})") from None
    except TimeoutError:
        raise DelegateError(f"{agent.name}: request timed out after {agent.timeout}s") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise DelegateError(f"{agent.name}: response exceeds {MAX_RESPONSE_BYTES} bytes")
    try:
        payload = json.loads(raw.decode("utf-8") or "null")
    except ValueError:
        payload = None
    return Response(status, payload, resp_headers)


def _expect(agent: Agent, resp: Response, ok: tuple[int, ...]) -> Any:
    if resp.status not in ok:
        raise DelegateError(_http_error_message(agent, resp.status, resp.payload))
    return resp.payload


# ---------------------------------------------------------------- local run state

def _state_file(state_dir: Path) -> Path:
    return state_dir / "runs.json"


def load_state(state_dir: Path) -> list[dict]:
    path = _state_file(state_dir)
    if not path.exists():
        return []
    try:
        return list(json.loads(path.read_text(encoding="utf-8")).get("runs", []))
    except (ValueError, AttributeError):
        raise DelegateError(f"{path} is corrupt; move it aside to reset local run history") from None


def save_state(state_dir: Path, runs: list[dict]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(state_dir, 0o700)
    path = _state_file(state_dir)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"runs": runs[-MAX_STATE_RUNS:]}, fh, indent=2)
    os.replace(tmp, path)


def find_run(runs: list[dict], ident: str) -> dict:
    matches = [r for r in runs if r["id"] == ident or r["run_id"] == ident]
    if not matches:
        matches = [r for r in runs if r["id"].startswith(ident) or r["run_id"].startswith(ident)]
    if len(matches) != 1:
        raise DelegateError(f"{'no' if not matches else 'ambiguous'} local run matches {ident!r}")
    return matches[0]


# ---------------------------------------------------------------- validation

def validate_task(task: str) -> str:
    if not task or not task.strip():
        raise DelegateError("task is empty")
    if "\x00" in task:
        raise DelegateError("task contains a NUL byte")
    if len(task.encode("utf-8")) > MAX_TASK_BYTES:
        raise DelegateError(f"task exceeds {MAX_TASK_BYTES} bytes")
    return task


def validate_idempotency_key(key: str) -> str:
    if not 1 <= len(key) <= 255 or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise DelegateError("idempotency key must be 1-255 visible ASCII characters")
    return key


# ---------------------------------------------------------------- operations

def policy_violation(agent: Agent, enabled: list) -> Optional[str]:
    """Return why the worker's live toolsets break this agent's mode, or None if they comply."""
    names = [str(n) for n in enabled]
    if agent.mode == "reasoning":
        if names:
            return (f"refusing to run; worker has toolsets enabled: {', '.join(names)}. "
                    "Set platform_toolsets.api_server: [] on the worker and restart it, "
                    "or set mode: tools for this worker in the registry.")
        return None
    extra = [n for n in names if n not in agent.allow_toolsets]
    if extra:
        return (f"refusing to run; worker has toolsets not in allow_toolsets: {', '.join(extra)}. "
                "Remove them on the worker, or add them to allow_toolsets in the registry.")
    return None


def check_worker_policy(agent: Agent) -> None:
    """Fail closed unless the worker supports run submission and its live toolsets match the mode."""
    caps = _expect(agent, request(agent, "GET", "/v1/capabilities"), (200,))
    if not (isinstance(caps, dict) and caps.get("features", {}).get("run_submission") is True):
        raise DelegateError(f"{agent.name}: worker does not advertise run submission")
    toolsets = _expect(agent, request(agent, "GET", "/v1/toolsets"), (200,))
    enabled = [t.get("name") for t in (toolsets or {}).get("data", []) if t.get("enabled")]
    problem = policy_violation(agent, enabled)
    if problem:
        raise DelegateError(f"{agent.name}: {problem}")


def submit_run(agent: Agent, task: str, idem_key: str) -> tuple[str, bool]:
    resp = request(agent, "POST", "/v1/runs", body={"input": task},
                   headers={"Idempotency-Key": idem_key})
    payload = _expect(agent, resp, (200, 202))
    run_id = payload.get("run_id") if isinstance(payload, dict) else None
    if not isinstance(run_id, str) or not run_id:
        raise DelegateError(f"{agent.name}: worker response had no run_id")
    replayed = resp.headers.get("Idempotency-Replayed", "").lower() == "true"
    return run_id, replayed


def get_run(agent: Agent, run_id: str) -> dict:
    payload = _expect(agent, request(agent, "GET", f"/v1/runs/{urllib.parse.quote(run_id, safe='')}"), (200,))
    if not isinstance(payload, dict):
        raise DelegateError(f"{agent.name}: unexpected run status payload")
    return payload


def wait_for_run(agent: Agent, run_id: str, timeout: float,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> Optional[dict]:
    deadline = clock() + timeout
    while True:
        status = get_run(agent, run_id)
        if status.get("status") in TERMINAL_STATES:
            return status
        if clock() >= deadline:
            return None
        sleep(POLL_INTERVAL)


def cmd_list(agents: dict[str, Agent], out) -> int:
    print(f"{'NAME':<20} {'ENABLED':<8} {'MODE':<10} {'KEY SET':<8} URL", file=out)
    for agent in agents.values():
        print(f"{agent.name:<20} {str(agent.enabled).lower():<8} {agent.mode:<10} "
              f"{'yes' if os.environ.get(agent.key_env) else 'no':<8} {agent.url}", file=out)
    return EXIT_OK


def cmd_health(agents: dict[str, Agent], names: list[str], out) -> int:
    targets = [get_agent(agents, n) for n in names] if names else list(agents.values())
    failed = 0
    for agent in targets:
        try:
            health = _expect(agent, request(agent, "GET", "/health", auth=False), (200,))
            state = health.get("status") if isinstance(health, dict) else "unknown"
            line = f"{agent.name}: health={state}"
            if os.environ.get(agent.key_env):
                caps = _expect(agent, request(agent, "GET", "/v1/capabilities"), (200,))
                idem = caps.get("features", {}).get("runs_idempotency", {}).get("supported")
                toolsets = _expect(agent, request(agent, "GET", "/v1/toolsets"), (200,))
                enabled = [t.get("name") for t in toolsets.get("data", []) if t.get("enabled")]
                line += f" idempotency={'yes' if idem else 'no'} enabled_toolsets={enabled or 'none'}"
                problem = policy_violation(agent, enabled)
                if problem:
                    line += f"  WARN: runs will be refused ({problem.split(';')[0]})"
            else:
                line += f" (auth skipped: {agent.key_env} not set)"
            print(line, file=out)
        except DelegateError as exc:
            failed += 1
            print(f"{agent.name}: FAILED: {exc}", file=out)
    return EXIT_ERROR if failed else EXIT_OK


def cmd_run(agents: dict[str, Agent], state_dir: Path, args, out, *,
            sleep=time.sleep, clock=time.monotonic) -> int:
    agent = require_enabled(agents, args.agent)
    task = validate_task(args.task)
    idem_key = validate_idempotency_key(args.idempotency_key or uuid.uuid4().hex)
    check_worker_policy(agent)
    run_id, replayed = submit_run(agent, task, idem_key)
    record = {"id": uuid.uuid4().hex[:8], "agent": agent.name, "run_id": run_id,
              "idempotency_key": idem_key, "status": "started"}
    runs = load_state(state_dir)
    runs.append(record)
    save_state(state_dir, runs)
    print(f"local_id={record['id']} run_id={run_id} agent={agent.name}"
          + (" (replayed idempotent request)" if replayed else ""), file=out)
    if args.no_wait:
        print("submitted; check later with: delegate.py status " + record["id"], file=out)
        return EXIT_OK
    final = wait_for_run(agent, run_id, args.timeout, sleep=sleep, clock=clock)
    if final is None:
        print(f"still running after {args.timeout}s; check with: delegate.py status {record['id']}", file=out)
        return EXIT_TIMEOUT
    record["status"] = final.get("status", "unknown")
    save_state(state_dir, runs)
    print(f"status={record['status']}", file=out)
    output = final.get("output") or final.get("error") or ""
    if output:
        print(output, file=out)
    return EXIT_OK if record["status"] == "completed" else EXIT_RUN_FAILED


def cmd_status(agents: dict[str, Agent], state_dir: Path, args, out) -> int:
    runs = load_state(state_dir)
    record = find_run(runs, args.id)
    agent = get_agent(agents, record["agent"])
    final = get_run(agent, record["run_id"])
    record["status"] = final.get("status", "unknown")
    save_state(state_dir, runs)
    print(f"local_id={record['id']} agent={agent.name} status={record['status']}", file=out)
    output = final.get("output") or final.get("error") or ""
    if output:
        print(output, file=out)
    return EXIT_OK


def cmd_cancel(agents: dict[str, Agent], state_dir: Path, args, out) -> int:
    runs = load_state(state_dir)
    record = find_run(runs, args.id)
    agent = require_enabled(agents, record["agent"])
    payload = _expect(agent, request(agent, "POST",
                                     f"/v1/runs/{urllib.parse.quote(record['run_id'], safe='')}/stop"),
                      (200,))
    record["status"] = payload.get("status", "stopping") if isinstance(payload, dict) else "stopping"
    save_state(state_dir, runs)
    print(f"local_id={record['id']} agent={agent.name} status={record['status']}", file=out)
    return EXIT_OK


# ---------------------------------------------------------------- discovery

def tailscale_status(binary: str) -> dict:
    """Read `tailscale status --json`. Runs without a shell; reads only, changes nothing."""
    try:
        proc = subprocess.run([binary, "status", "--json"], capture_output=True, text=True,
                              timeout=30, check=False)
    except FileNotFoundError:
        raise DelegateError(f"tailscale not found ({binary}); install Tailscale or pass --tailscale PATH") from None
    except subprocess.TimeoutExpired:
        raise DelegateError("tailscale status timed out") from None
    if proc.returncode != 0:
        raise DelegateError("tailscale status --json failed; is Tailscale running and logged in?")
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        raise DelegateError("could not parse tailscale status --json output") from None
    if not isinstance(data, dict):
        raise DelegateError("unexpected tailscale status --json output")
    return data


def probe_health(url: str) -> Optional[dict]:
    """GET <url>/health without a key. Returns the payload only for a Hermes Agent API server."""
    probe = Agent("probe", url, "", False, DISCOVER_TIMEOUT)
    try:
        resp = request(probe, "GET", "/health", auth=False)
    except DelegateError:
        return None
    payload = resp.payload
    if resp.status == 200 and isinstance(payload, dict) and payload.get("platform") == "hermes-agent":
        return payload
    return None


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-")[:32].strip("-")
    return slug if NAME_RE.match(slug) else "worker"


def discover(status: dict, probe: Callable[[str], Optional[dict]] = probe_health) -> list[dict]:
    """Probe each online peer's HTTPS /health and return the Hermes workers found.

    Self and offline peers are skipped. Only https://<MagicDNS name> is probed, and no
    key is ever sent. Dropping a peer here does not change anything on the tailnet.
    """
    peers = status.get("Peer") or {}
    items = list(peers.values()) if isinstance(peers, dict) else list(peers)
    found = []
    for peer in items:
        if not isinstance(peer, dict) or peer.get("Online") is not True:
            continue
        dns = str(peer.get("DNSName") or "").rstrip(".")
        if not dns:
            continue
        url = f"https://{dns}"
        try:
            validate_url(dns, url)
        except DelegateError:
            continue
        health = probe(url)
        if not isinstance(health, dict) or health.get("platform") != "hermes-agent":
            continue  # only Hermes Agent API servers, never arbitrary HTTPS services
        host = str(peer.get("HostName") or dns)
        found.append({"host": host, "url": url, "os": str(peer.get("OS") or "-"),
                      "version": str(health.get("version") or "-")})
    return sorted(found, key=lambda w: w["host"].lower())


def cmd_discover(agents: dict[str, Agent], args, out, *, probe: Optional[Callable] = None) -> int:
    status = tailscale_status(args.tailscale)
    workers = discover(status, probe=probe or probe_health)
    registered = {a.url for a in agents.values()}
    if not workers:
        print("no Hermes API servers found on online tailnet peers.", file=out)
        print("(each worker must serve its API over HTTPS with: tailscale serve --bg --https=443 http://127.0.0.1:8642)",
              file=out)
        return EXIT_OK
    print(f"{'HOST':<28} {'OS':<10} {'VERSION':<12} {'REGISTERED':<11} URL", file=out)
    taken = set(agents)
    snippets = []
    for worker in workers:
        known = worker["url"] in registered
        print(f"{worker['host']:<28} {worker['os']:<10} {worker['version']:<12} "
              f"{'yes' if known else 'no':<11} {worker['url']}", file=out)
        if known:
            continue
        name = _slug(worker["host"])
        base, n = name, 2
        while name in taken:
            name = f"{base[:28]}-{n}"
            n += 1
        taken.add(name)
        env_name = "HERMES_" + re.sub(r"[^A-Z0-9]", "_", name.upper()) + "_API_KEY"
        snippets.append(f"  - name: {name}\n    url: {worker['url']}\n    key_env: {env_name}\n"
                        "    enabled: false          # set true after: delegate.py health " + name)
    if snippets:
        print("\nAdd to your registry (disabled until you review and enable each one):\nagents:", file=out)
        print("\n".join(snippets), file=out)
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="delegate.py", description=__doc__.split("\n")[0])
    parser.add_argument("--config", type=Path, default=None, help="registry path (default: ~/.hermes/delegation/agents.yaml)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="show registered workers")
    p_health = sub.add_parser("health", help="check workers")
    p_health.add_argument("agents", nargs="*")
    p_discover = sub.add_parser("discover", help="find Hermes workers on your tailnet (read-only)")
    p_discover.add_argument("--tailscale", default=os.environ.get("TAILSCALE_BIN", "tailscale"),
                            help="path to the tailscale CLI (default: tailscale on PATH)")
    p_run = sub.add_parser("run", help="run a task on a worker")
    p_run.add_argument("agent")
    p_run.add_argument("task")
    p_run.add_argument("--timeout", type=int, default=DEFAULT_WAIT, help="seconds to wait (default 600)")
    p_run.add_argument("--no-wait", action="store_true", help="submit and return the run id")
    p_run.add_argument("--idempotency-key", default=None, help="reuse to safely retry a submission")
    p_status = sub.add_parser("status", help="show a run")
    p_status.add_argument("id", help="local id or run id")
    p_cancel = sub.add_parser("cancel", help="stop a run")
    p_cancel.add_argument("id", help="local id or run id")
    return parser


def main(argv: Optional[list[str]] = None, out=sys.stdout, err=sys.stderr) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = args.config or default_config_path()
        if args.command == "discover" and not Path(config).exists():
            agents = {}  # discovery works before any registry exists
        else:
            agents = load_registry(Path(config))
        state_dir = home_dir()
        if args.command == "discover":
            return cmd_discover(agents, args, out)
        if args.command == "list":
            return cmd_list(agents, out)
        if args.command == "health":
            return cmd_health(agents, args.agents, out)
        if args.command == "run":
            if args.timeout < 1:
                raise DelegateError("--timeout must be at least 1")
            return cmd_run(agents, state_dir, args, out)
        if args.command == "status":
            return cmd_status(agents, state_dir, args, out)
        if args.command == "cancel":
            return cmd_cancel(agents, state_dir, args, out)
    except DelegateError as exc:
        print(f"error: {exc}", file=err)
        return EXIT_ERROR
    return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
