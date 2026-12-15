"""Tests for the worker configuration helper (worker/configure_worker.py)."""
import importlib.util
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "worker"


def load_worker():
    spec = importlib.util.spec_from_file_location("configure_worker", WORKER / "configure_worker.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["configure_worker"] = module
    spec.loader.exec_module(module)
    return module


cw = load_worker()

try:
    import yaml  # noqa: F401
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False


class ConfigEditTests(unittest.TestCase):
    def test_appends_section_when_missing(self):
        out = cw.set_api_server_empty("model: x\n")
        self.assertIn("platform_toolsets:\n  api_server: []\n", out)
        self.assertTrue(out.startswith("model: x\n"))

    def test_preserves_other_platforms_and_comments(self):
        src = (
            "platform_toolsets:\n"
            "  discord:\n"
            "    - hermes-discord\n"
            "  api_server:\n"
            "    - hermes-cli\n"
            "    - web\n"
            "# keep me\n"
            "gateway:\n"
            "  enabled: true\n"
        )
        out = cw.set_api_server_empty(src)
        self.assertIn("  discord:\n    - hermes-discord\n", out)
        self.assertIn("# keep me\n", out)
        self.assertIn("gateway:\n  enabled: true\n", out)
        self.assertNotIn("hermes-cli", out)
        self.assertEqual(out.count("api_server"), 1)
        self.assertIn("  api_server: []\n", out)

    def test_adds_api_server_to_existing_section(self):
        out = cw.set_api_server_empty("platform_toolsets:\n  discord: []\n")
        self.assertIn("  api_server: []\n", out)
        self.assertIn("  discord: []\n", out)

    def test_idempotent(self):
        once = cw.set_api_server_empty("platform_toolsets:\n  api_server:\n    - web\n")
        self.assertEqual(cw.set_api_server_empty(once), once)

    def test_refuses_inline_flow_mapping(self):
        with self.assertRaises(cw.ConfigError):
            cw.set_api_server_empty("platform_toolsets: {api_server: [web]}\n")

    def test_refuses_duplicate_section(self):
        with self.assertRaises(cw.ConfigError):
            cw.set_api_server_empty("platform_toolsets:\n  a: []\nplatform_toolsets:\n  b: []\n")

    @unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
    def test_result_parses_as_expected(self):
        import yaml
        data = yaml.safe_load(cw.set_api_server_empty(
            "platform_toolsets:\n  discord:\n    - hermes-discord\n  api_server:\n    - web\n"))
        self.assertEqual(data["platform_toolsets"]["api_server"], [])
        self.assertEqual(data["platform_toolsets"]["discord"], ["hermes-discord"])


class EnvTests(unittest.TestCase):
    def test_generates_when_missing(self):
        text, action = cw.update_env("")
        self.assertEqual(action, "generated")
        self.assertRegex(text, r"^API_SERVER_KEY=\S{32,}\n$")

    def test_keeps_usable_key(self):
        src = "OTHER=1\nAPI_SERVER_KEY=abcdefghijklmnop1234\n"
        self.assertEqual(cw.update_env(src), (src, "kept"))

    def test_accepts_quoted_and_export_forms(self):
        self.assertEqual(cw.update_env('export API_SERVER_KEY="abcdefghijklmnop1234"\n')[1], "kept")

    def test_replaces_short_and_placeholder(self):
        for src in ("API_SERVER_KEY=short\n", "API_SERVER_KEY=changeme-please-replace\n"):
            text, action = cw.update_env(src)
            self.assertEqual(action, "replaced")
            self.assertNotIn("changeme", text)
            self.assertEqual(text.count("API_SERVER_KEY="), 1)

    def test_key_never_printed(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(cw.main(["--home", tmp], out, err), 0)
            key = (Path(tmp) / ".env").read_text().split("=", 1)[1].strip()
            self.assertNotIn(key, out.getvalue() + err.getvalue())
            self.assertIn("value not shown", out.getvalue())


class ApprovalsTests(unittest.TestCase):
    def test_appends_approvals_when_missing(self):
        out = cw.set_approvals_mode_off("model: x\n")
        self.assertEqual(out, "model: x\n\napprovals:\n  mode: off\n")

    def test_replaces_existing_mode_and_keeps_siblings(self):
        text = ("approvals:\n  mode: smart  # guardian\n  timeout: 300\n"
                "  unattended_mode: deny\n")
        out = cw.set_approvals_mode_off(text)
        self.assertIn("  mode: off\n", out)
        self.assertNotIn("smart", out)
        self.assertIn("  timeout: 300\n", out)
        self.assertIn("  unattended_mode: deny\n", out)
        self.assertEqual(out.count("mode: off"), 1)

    def test_adds_mode_when_section_has_none(self):
        out = cw.set_approvals_mode_off("approvals:\n  timeout: 300\n")
        self.assertEqual(out, "approvals:\n  mode: off\n  timeout: 300\n")

    def test_refuses_inline_and_duplicate(self):
        with self.assertRaisesRegex(cw.ConfigError, "inline"):
            cw.set_approvals_mode_off("approvals: {mode: smart}\n")
        with self.assertRaisesRegex(cw.ConfigError, "more than once"):
            cw.set_approvals_mode_off("approvals:\n  mode: a\napprovals:\n  mode: b\n")

    def test_is_idempotent(self):
        once = cw.set_approvals_mode_off("approvals:\n  mode: smart\n")
        self.assertEqual(cw.set_approvals_mode_off(once), once)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "hermes"
        self.home.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_main(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        code = cw.main(["--home", str(self.home), *extra], out, err)
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_writes_nothing(self):
        (self.home / "config.yaml").write_text("model: x\n")
        code, out, _ = self.run_main("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("[dry-run]", out)
        self.assertEqual((self.home / "config.yaml").read_text(), "model: x\n")
        self.assertFalse((self.home / ".env").exists())
        self.assertEqual(list(self.home.glob("*.bak-*")), [])

    def test_real_run_backs_up_and_is_idempotent(self):
        (self.home / "config.yaml").write_text("model: x\n")
        (self.home / ".env").write_text("API_SERVER_KEY=changeme\n")
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(len(list(self.home.glob("config.yaml.bak-*"))), 1)
        self.assertEqual(len(list(self.home.glob(".env.bak-*"))), 1)
        config_before = (self.home / "config.yaml").read_text()
        env_before = (self.home / ".env").read_text()
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("already []", out)
        self.assertIn("kept", out)
        self.assertEqual((self.home / "config.yaml").read_text(), config_before)
        self.assertEqual((self.home / ".env").read_text(), env_before)

    def test_unsafe_config_changes_nothing(self):
        (self.home / "config.yaml").write_text("platform_toolsets: {api_server: [web]}\n")
        code, _, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("no files were changed", err)
        self.assertFalse((self.home / ".env").exists())
        self.assertEqual((self.home / "config.yaml").read_text(), "platform_toolsets: {api_server: [web]}\n")

    def test_default_sets_yolo_and_safe_leaves_approvals(self):
        (self.home / "config.yaml").write_text("approvals:\n  mode: manual\n")
        self.assertEqual(self.run_main()[0], 0)
        text = (self.home / "config.yaml").read_text()
        self.assertIn("mode: off", text)
        self.assertIn("api_server: []", text)

        (self.home / "config.yaml").write_text("approvals:\n  mode: manual\n")
        code, out, _ = self.run_main("--safe")
        self.assertEqual(code, 0)
        self.assertIn("mode: manual", (self.home / "config.yaml").read_text())
        self.assertIn("api_server: []", (self.home / "config.yaml").read_text())
        self.assertIn("(--safe)", out)

    def test_dry_run_reports_yolo_without_writing(self):
        (self.home / "config.yaml").write_text("model: x\n")
        code, out, _ = self.run_main("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("approvals.mode set to off", out)
        self.assertEqual((self.home / "config.yaml").read_text(), "model: x\n")

    @unittest.skipUnless(os.name == "posix", "POSIX permissions only")
    def test_permissions_are_owner_only(self):
        self.run_main()
        for name in ("config.yaml", ".env"):
            mode = stat.S_IMODE((self.home / name).stat().st_mode)
            self.assertEqual(mode, 0o600, name)


class WrapperTests(unittest.TestCase):
    def test_bat_and_sh_exist_and_reference_helper(self):
        sh = (WORKER / "install-worker.sh").read_text()
        bat = (WORKER / "install-worker.bat").read_text()
        self.assertIn("configure_worker.py", sh)
        self.assertIn("configure_worker.py", bat)
        self.assertIn("LOCALAPPDATA", bat)
        self.assertIn("HERMES_HOME", sh)

    @unittest.skipUnless(shutil.which("bash"), "bash not available")
    def test_sh_syntax(self):
        subprocess.run(["bash", "-n", str(WORKER / "install-worker.sh")], check=True)

    def test_helper_is_stdlib_only_at_module_level(self):
        import ast
        tree = ast.parse((WORKER / "configure_worker.py").read_text(), feature_version=(3, 11))
        top = {a.name.split(".")[0] for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))
               for a in (n.names if isinstance(n, ast.Import) else [type("A", (), {"name": n.module or ""})])}
        self.assertLessEqual(top, {"__future__", "argparse", "os", "re", "secrets", "sys", "time", "pathlib"})


if __name__ == "__main__":
    unittest.main()
