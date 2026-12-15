"""Tests for delegate.py against a local mock of the Hermes API Server.

Run from the repository root:  python3 -m unittest discover -s tests -v
No network access and no real Hermes install are needed.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import socket
import stat
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("delegate", ROOT / "delegate.py")
delegate = importlib.util.module_from_spec(_spec)
sys.modules["delegate"] = delegate
_spec.loader.exec_module(delegate)

TOKEN = "test-token-0123456789abcdef"
KEY_ENV = "HERMES_MOCK_WORKER_API_KEY"


class MockState:
    def __init__(self):
        self.enabled_toolsets = []   # names the mock worker reports as enabled
        self.polls_before_done = 1
        self.runs = {}          # run_id -> dict(status, polls, input)
        self.idem = {}          # key -> (body_input, run_id)
        self.post_count = 0
        self.counter = 0
        self.lock = threading.Lock()


def make_handler(state: MockState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep test output quiet
            pass

        def _send(self, code, payload=None, headers=None):
            body = json.dumps(payload).encode() if payload is not None else b""
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _authed(self):
            return self.headers.get("Authorization") == f"Bearer {TOKEN}"

        def _read_json(self):
            length = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(length) or b"{}")

        def do_GET(self):
            if self.path == "/health":
                return self._send(200, {"status": "ok", "platform": "hermes-agent"})
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/health")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not self._authed():
                return self._send(401, {"error": {"message": "Invalid API key"}})
            if self.path == "/v1/capabilities":
                return self._send(200, {"features": {
                    "run_submission": True, "runs_idempotency": {"supported": True}}})
            if self.path == "/v1/toolsets":
                names = ["terminal", "file", "web"]
                data = [{"name": n, "enabled": n in state.enabled_toolsets, "tools": []} for n in names]
                return self._send(200, {"object": "list", "data": data})
            if self.path.startswith("/v1/runs/") and not self.path.endswith("/events"):
                run_id = self.path.rsplit("/", 1)[-1]
                with state.lock:
                    run = state.runs.get(run_id)
                    if run is None:
                        return self._send(404, {"error": {"message": "run not found"}})
                    run["polls"] += 1
                    if run["status"] == "running" and run["polls"] > state.polls_before_done:
                        run["status"] = "completed"
                        run["output"] = f"echo: {run['input']}"
                    return self._send(200, {"object": "hermes.run", "run_id": run_id,
                                            "status": run["status"], "output": run.get("output", "")})
            self._send(404, {"error": {"message": "no route"}})

        def do_POST(self):
            if not self._authed():
                return self._send(401, {"error": {"message": "Invalid API key"}})
            body = self._read_json()
            if self.path == "/v1/runs":
                with state.lock:
                    state.post_count += 1
                    key = self.headers.get("Idempotency-Key", "")
                    text = body.get("input", "")
                    if key and key in state.idem:
                        prev_input, prev_run = state.idem[key]
                        if prev_input != text:
                            return self._send(409, {"error": {"message": "key reused with other payload"}})
                        return self._send(202, {"run_id": prev_run, "status": "started", "replayed": True},
                                          {"Idempotency-Replayed": "true"})
                    state.counter += 1
                    run_id = f"run_{state.counter:04d}"
                    state.runs[run_id] = {"status": "running", "polls": 0, "input": text}
                    if key:
                        state.idem[key] = (text, run_id)
                    return self._send(202, {"run_id": run_id, "status": "started", "replayed": False})
            if self.path.endswith("/stop") and self.path.startswith("/v1/runs/"):
                run_id = self.path.split("/")[3]
                with state.lock:
                    if run_id not in state.runs:
                        return self._send(404, {"error": {"message": "run not found"}})
                    state.runs[run_id]["status"] = "cancelled"
                return self._send(200, {"run_id": run_id, "status": "stopping"})
            self._send(404, {"error": {"message": "no route"}})

    return Handler


class MockWorker:
    def __enter__(self):
        self.state = MockState()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.state))
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


class DelegateTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.env = mock.patch.dict(os.environ, {
            "HERMES_DELEGATION_HOME": str(self.home),
            KEY_ENV: TOKEN,
        })
        self.env.start()
        self.worker = MockWorker().__enter__()
        self.config = self.tmp / "agents.json"
        self.write_registry(enabled=True)

    def tearDown(self):
        self.worker.__exit__(None, None, None)
        self.env.stop()
        self._tmp.cleanup()

    def write_registry(self, enabled=True, url=None, key_env=KEY_ENV):
        entries = [{"name": "mock-worker", "url": url or self.worker.url,
                    "key_env": key_env, "enabled": enabled, "timeout_seconds": 5}]
        self.config.write_text(json.dumps({"agents": entries}))

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        code = delegate.main(["--config", str(self.config), *args], out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def no_sleep(self, _seconds):
        pass


class ValidationTests(unittest.TestCase):
    def test_accepts_https_and_localhost_http(self):
        self.assertEqual(delegate.validate_url("a", "https://box.ts.net:8642/"), "https://box.ts.net:8642")
        self.assertEqual(delegate.validate_url("a", "http://127.0.0.1:8642"), "http://127.0.0.1:8642")
        self.assertEqual(delegate.validate_url("a", "http://localhost:8642"), "http://localhost:8642")

    def test_rejects_unsafe_urls(self):
        bad = ["http://100.64.0.5:8642", "ftp://x.example", "https://user:pw@x.example",
               "https://x.example/?q=1", "https://x.example/#frag", "https:///nohost"]
        for url in bad:
            with self.subTest(url=url), self.assertRaises(delegate.DelegateError):
                delegate.validate_url("a", url)

    def test_registry_rejects_bad_names_and_key_env(self):
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "agents.json"
        cases = [
            {"name": "Bad_Name", "url": "https://x.example", "key_env": "X_KEY"},
            {"name": "ok", "url": "https://x.example", "key_env": "lower-case"},
        ]
        for entry in cases:
            path.write_text(json.dumps({"agents": [entry]}))
            with self.subTest(entry=entry), self.assertRaises(delegate.DelegateError):
                delegate.load_registry(path)

    def test_registry_rejects_duplicates_and_clamps_timeout(self):
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "agents.json"
        entry = {"name": "w", "url": "https://x.example", "key_env": "W_KEY"}
        path.write_text(json.dumps({"agents": [entry, entry]}))
        with self.assertRaises(delegate.DelegateError):
            delegate.load_registry(path)
        path.write_text(json.dumps({"agents": [{**entry, "timeout_seconds": 9999}]}))
        self.assertEqual(delegate.load_registry(path)["w"].timeout, 120)

    def test_workers_disabled_by_default_in_example(self):
        example = (ROOT / "agents.example.yaml").read_text()
        self.assertEqual(example.count("enabled: false"), 2)
        self.assertNotRegex(example, r"^\s*enabled:\s*true", msg="example must not enable workers")

    def test_validate_task_and_key(self):
        for bad in ["", "   ", "a\x00b", "x" * (delegate.MAX_TASK_BYTES + 1)]:
            with self.subTest(bad=bad[:10]), self.assertRaises(delegate.DelegateError):
                delegate.validate_task(bad)
        for bad in ["", "has space", "x" * 256]:
            with self.subTest(key=bad[:10]), self.assertRaises(delegate.DelegateError):
                delegate.validate_idempotency_key(bad)


class CliTests(DelegateTestCase):
    def test_list_shows_key_presence_not_value(self):
        code, out, _ = self.cli("list")
        self.assertEqual(code, 0)
        self.assertIn("mock-worker", out)
        self.assertIn("yes", out)
        self.assertNotIn(TOKEN, out)

    def test_health_reports_capabilities_without_leaking_token(self):
        code, out, err = self.cli("health")
        self.assertEqual(code, 0, err)
        self.assertIn("health=ok", out)
        self.assertIn("idempotency=yes", out)
        self.assertIn("enabled_toolsets=none", out)
        self.assertNotIn(TOKEN, out + err)

    def test_health_fails_closed_on_unreachable_worker(self):
        self.write_registry(url="http://127.0.0.1:1")
        code, out, _ = self.cli("health")
        self.assertEqual(code, 2)
        self.assertIn("FAILED", out)

    def test_run_completes_and_records_state(self):
        code, out, err = self.cli("run", "mock-worker", "say pong", "--timeout", "30")
        self.assertEqual(code, 0, err)
        self.assertIn("status=completed", out)
        self.assertIn("echo: say pong", out)
        self.assertNotIn(TOKEN, out + err)
        state_file = self.home / "runs.json"
        self.assertEqual(stat.S_IMODE(state_file.stat().st_mode), 0o600)
        runs = json.loads(state_file.read_text())["runs"]
        self.assertEqual(runs[-1]["status"], "completed")

    def test_disabled_worker_is_refused_before_any_request(self):
        self.write_registry(enabled=False)
        code, _, err = self.cli("run", "mock-worker", "hi")
        self.assertEqual(code, 2)
        self.assertIn("disabled", err)
        self.assertEqual(self.worker.state.post_count, 0)

    def test_enabled_toolsets_refuse_the_run(self):
        self.worker.state.enabled_toolsets = ["terminal"]
        code, _, err = self.cli("run", "mock-worker", "hi")
        self.assertEqual(code, 2)
        self.assertIn("toolsets enabled", err)
        self.assertIn("terminal", err)
        self.assertEqual(self.worker.state.post_count, 0)

    def test_wrong_token_names_env_var_not_value(self):
        with mock.patch.dict(os.environ, {KEY_ENV: "wrong-token-value-xxxxxxxx"}):
            code, out, err = self.cli("run", "mock-worker", "hi")
        self.assertEqual(code, 2)
        self.assertIn(KEY_ENV, err)
        self.assertIn("authentication failed", err)
        self.assertNotIn("wrong-token-value", out + err)

    def test_missing_key_env_is_an_error(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(KEY_ENV, None)
            code, _, err = self.cli("run", "mock-worker", "hi")
        self.assertEqual(code, 2)
        self.assertIn(f"{KEY_ENV} is not set", err)

    def test_redirects_are_refused(self):
        agent = delegate.Agent("mock-worker", self.worker.url, KEY_ENV, True, 5)
        with self.assertRaises(delegate.DelegateError) as ctx:
            delegate.request(agent, "GET", "/redirect", auth=False)
        self.assertIn("redirect refused", str(ctx.exception))

    def test_unreachable_worker_is_a_clean_error(self):
        self.write_registry(url="http://127.0.0.1:1")
        code, _, err = self.cli("run", "mock-worker", "hi")
        self.assertEqual(code, 2)
        self.assertIn("cannot reach worker", err)

    def test_no_wait_returns_run_id_and_status_later(self):
        code, out, _ = self.cli("run", "mock-worker", "later", "--no-wait")
        self.assertEqual(code, 0)
        local_id = out.split("local_id=")[1].split()[0]
        code, out, _ = self.cli("status", local_id)
        self.assertEqual(code, 0)
        self.assertIn("status=running", out)
        code, out, _ = self.cli("status", local_id)
        self.assertIn("status=completed", out)

    def test_idempotency_key_replays_same_run(self):
        code1, out1, _ = self.cli("run", "mock-worker", "same task", "--no-wait", "--idempotency-key", "job-42")
        code2, out2, _ = self.cli("run", "mock-worker", "same task", "--no-wait", "--idempotency-key", "job-42")
        self.assertEqual((code1, code2), (0, 0))
        run1 = out1.split("run_id=")[1].split()[0]
        run2 = out2.split("run_id=")[1].split()[0]
        self.assertEqual(run1, run2)
        self.assertIn("replayed", out2)
        self.assertEqual(self.worker.state.counter, 1)

    def test_idempotency_key_reuse_with_other_payload_conflicts(self):
        self.cli("run", "mock-worker", "first", "--no-wait", "--idempotency-key", "job-7")
        code, _, err = self.cli("run", "mock-worker", "different", "--no-wait", "--idempotency-key", "job-7")
        self.assertEqual(code, 2)
        self.assertIn("HTTP 409", err)

    def test_timeout_returns_exit_3_and_points_to_status(self):
        self.worker.state.polls_before_done = 10_000
        ticks = iter([0.0, 0.0, 100.0])
        out, err = io.StringIO(), io.StringIO()
        args = delegate.build_parser().parse_args(
            ["--config", str(self.config), "run", "mock-worker", "slow", "--timeout", "5"])
        with mock.patch.object(delegate, "POLL_INTERVAL", 0):
            code = delegate.cmd_run(delegate.load_registry(self.config), self.home, args, out,
                                    sleep=self.no_sleep, clock=lambda: next(ticks))
        self.assertEqual(code, delegate.EXIT_TIMEOUT)
        self.assertIn("still running", out.getvalue())

    def test_cancel_stops_a_run(self):
        self.worker.state.polls_before_done = 10_000
        _, out, _ = self.cli("run", "mock-worker", "long", "--no-wait")
        local_id = out.split("local_id=")[1].split()[0]
        code, out, err = self.cli("cancel", local_id)
        self.assertEqual(code, 0, err)
        self.assertIn("status=stopping", out)

    def test_status_unknown_or_ambiguous_id(self):
        code, _, err = self.cli("status", "nope")
        self.assertEqual(code, 2)
        self.assertIn("no local run", err)

    def test_corrupt_state_is_reported(self):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "runs.json").write_text("{not json")
        code, _, err = self.cli("status", "x")
        self.assertEqual(code, 2)
        self.assertIn("corrupt", err)

    def test_unknown_agent(self):
        code, _, err = self.cli("run", "ghost", "hi")
        self.assertEqual(code, 2)
        self.assertIn("unknown agent", err)


class PolicyTests(DelegateTestCase):
    def agent(self, **overrides):
        base = dict(name="w", url="https://w.example", key_env=KEY_ENV, enabled=True,
                    timeout=5, mode="reasoning", allow_toolsets=())
        base.update(overrides)
        return delegate.Agent(**base)

    def test_reasoning_mode_allows_only_zero_toolsets(self):
        self.assertIsNone(delegate.policy_violation(self.agent(), []))
        self.assertIn("toolsets enabled", delegate.policy_violation(self.agent(), ["terminal"]))

    def test_tools_mode_allows_listed_toolsets_only(self):
        agent = self.agent(mode="tools", allow_toolsets=("terminal", "file"))
        self.assertIsNone(delegate.policy_violation(agent, []))
        self.assertIsNone(delegate.policy_violation(agent, ["terminal", "file"]))
        problem = delegate.policy_violation(agent, ["terminal", "web"])
        self.assertIn("not in allow_toolsets: web", problem)

    def test_registry_mode_validation(self):
        cases = [
            ({"mode": "root"}, "mode must be one of"),
            ({"allow_toolsets": ["terminal"]}, "requires mode: tools"),
            ({"mode": "tools"}, "needs a non-empty allow_toolsets"),
            ({"mode": "tools", "allow_toolsets": ["Bad Name"]}, "invalid toolset name"),
            ({"mode": "tools", "allow_toolsets": "terminal"}, "must be a list"),
        ]
        for extra, msg in cases:
            with self.subTest(extra=extra):
                entry = {"name": "w", "url": "https://w.example", "key_env": KEY_ENV, "enabled": True}
                entry.update(extra)
                self.config.write_text(json.dumps({"agents": [entry]}))
                with self.assertRaisesRegex(delegate.DelegateError, msg):
                    delegate.load_registry(self.config)

    def test_tools_mode_run_succeeds_when_toolsets_are_allowed(self):
        entries = [{"name": "mock-worker", "url": self.worker.url, "key_env": KEY_ENV,
                    "enabled": True, "timeout_seconds": 5, "mode": "tools",
                    "allow_toolsets": ["terminal", "file"]}]
        self.config.write_text(json.dumps({"agents": entries}))
        self.worker.state.enabled_toolsets = ["terminal"]
        code, out, err = self.cli("run", "mock-worker", "list files", "--timeout", "30")
        self.assertEqual(code, 0, err)
        self.assertIn("status=completed", out)

    def test_tools_mode_run_refuses_unlisted_toolset(self):
        entries = [{"name": "mock-worker", "url": self.worker.url, "key_env": KEY_ENV,
                    "enabled": True, "timeout_seconds": 5, "mode": "tools",
                    "allow_toolsets": ["terminal"]}]
        self.config.write_text(json.dumps({"agents": entries}))
        self.worker.state.enabled_toolsets = ["terminal", "web"]
        code, _, err = self.cli("run", "mock-worker", "hi")
        self.assertEqual(code, 2)
        self.assertIn("not in allow_toolsets: web", err)
        self.assertEqual(self.worker.state.post_count, 0)


class DiscoveryTests(unittest.TestCase):
    STATUS = {
        "Self": {"DNSName": "master.tail1234.ts.net.", "HostName": "master", "Online": True},
        "Peer": {
            "p1": {"DNSName": "worker-a.tail1234.ts.net.", "HostName": "worker-a", "OS": "linux", "Online": True},
            "p2": {"DNSName": "worker-b.tail1234.ts.net.", "HostName": "worker-b", "OS": "windows", "Online": True},
            "p3": {"DNSName": "offline.tail1234.ts.net.", "HostName": "offline", "OS": "linux", "Online": False},
            "p4": {"DNSName": "plain-web.tail1234.ts.net.", "HostName": "plain-web", "OS": "linux", "Online": True},
        },
    }

    def probe(self, url):
        if url == "https://worker-a.tail1234.ts.net":
            return {"status": "ok", "platform": "hermes-agent", "version": "1.2.3"}
        if url == "https://worker-b.tail1234.ts.net":
            return {"status": "ok", "platform": "hermes-agent", "version": "1.2.4"}
        if url == "https://plain-web.tail1234.ts.net":
            return {"status": "ok", "platform": "something-else"}
        return None

    def test_finds_only_online_hermes_peers(self):
        seen = []

        def probe(url):
            seen.append(url)
            return self.probe(url)

        found = delegate.discover(self.STATUS, probe=probe)
        self.assertEqual([w["host"] for w in found], ["worker-a", "worker-b"])
        self.assertNotIn("https://offline.tail1234.ts.net", seen)  # offline peers never probed
        self.assertNotIn("https://master.tail1234.ts.net", seen)   # self is not a peer

    def test_probe_sends_no_key(self):
        with mock.patch.dict(os.environ, {KEY_ENV: TOKEN}):
            with mock.patch.object(delegate, "_OPENER") as opener:
                opener.open.side_effect = delegate.urllib.error.URLError("down")
                self.assertIsNone(delegate.probe_health("https://worker-a.tail1234.ts.net"))
                req = opener.open.call_args[0][0]
                self.assertIsNone(req.get_header("Authorization"))

    def test_cli_prints_candidates_disabled_with_snippet(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "tailscale"
            fake.write_text("#!/bin/sh\nprintf '%s' '" + json.dumps(self.STATUS) + "'\n")
            fake.chmod(0o755)
            out, err = io.StringIO(), io.StringIO()
            missing = Path(tmp) / "none.yaml"
            with mock.patch.object(delegate, "probe_health", side_effect=self.probe):
                code = delegate.main(["--config", str(missing), "discover", "--tailscale", str(fake)],
                                     out=out, err=err)
        text = out.getvalue()
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("worker-a", text)
        self.assertIn("enabled: false", text)
        self.assertIn("key_env: HERMES_WORKER_A_API_KEY", text)
        self.assertNotIn("plain-web", text)

    def test_missing_tailscale_is_a_clean_error(self):
        out, err = io.StringIO(), io.StringIO()
        code = delegate.main(["--config", "/nonexistent.yaml", "discover",
                              "--tailscale", "/nonexistent/tailscale"], out=out, err=err)
        self.assertEqual(code, 2)
        self.assertIn("tailscale not found", err.getvalue())


class SkillPackagingTests(unittest.TestCase):
    def test_core_files_exist_and_frontmatter_is_valid(self):
        for name in ("SKILL.md", "delegate.py", "agents.example.yaml"):
            self.assertTrue((ROOT / name).is_file(), name)
        text = (ROOT / "SKILL.md").read_text()
        self.assertTrue(text.startswith("---\nname: remote-delegation\n"))
        self.assertIn("python3 ~/.hermes/skills/autonomous-ai-agents/remote-delegation/delegate.py", text)

    def test_delegate_is_stdlib_only_at_import(self):
        source = (ROOT / "delegate.py").read_text()
        for line in source.splitlines():
            if line.startswith(("import ", "from ")) and "yaml" in line:
                self.fail(f"top-level yaml import: {line}")


if __name__ == "__main__":
    unittest.main()
