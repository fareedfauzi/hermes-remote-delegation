#!/usr/bin/env python3
"""Configure a Hermes install to act as a delegation worker.

Called by install-worker.sh and install-worker.bat; it can also be run directly:

    python3 configure_worker.py --home ~/.hermes [--dry-run] [--safe]

What it does (and nothing else):
  1. config.yaml: sets  platform_toolsets.api_server: []  so the API server
     exposes zero toolsets (reasoning-only). Other platforms and comments are
     preserved; the original file is copied to config.yaml.bak-<timestamp>
     before any change.
  2. config.yaml: sets  approvals.mode: off  (Hermes' --yolo: no dangerous-command
     prompts or guardian checks, on every platform of this Hermes install).
     Pass --safe to leave approvals alone.
  3. .env: makes sure API_SERVER_KEY is present and not weak. An existing usable
     key is kept as is. A missing or weak key is replaced with a freshly
     generated one. The key is NEVER printed or logged.

It uses only the standard library. PyYAML, which Hermes already depends on, is
used to validate the edited config when it is importable.
"""
from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
import time
from pathlib import Path

MIN_KEY_LENGTH = 16  # matches Hermes' has_usable_secret(min_length=16) guard
PLACEHOLDER_HINTS = ("changeme", "placeholder", "your-key", "your_key", "example", "xxxx")
TOOLSETS_HEADER = re.compile(r"^platform_toolsets\s*:\s*(.*?)\s*$")
API_SERVER_CHILD = re.compile(r"api_server\s*:")
ENV_KEY_LINE = re.compile(r"^\s*(?:export\s+)?API_SERVER_KEY\s*=(.*)$")


class ConfigError(Exception):
    """A file cannot be edited safely; nothing has been written."""


# ---------------------------------------------------------------- config.yaml

def set_api_server_empty(text: str) -> str:
    """Return config text with platform_toolsets.api_server set to []."""
    lines = text.splitlines(keepends=True)
    headers = [i for i, line in enumerate(lines) if re.match(r"^platform_toolsets\s*:", line)]
    if len(headers) > 1:
        raise ConfigError("platform_toolsets appears more than once in config.yaml")
    if not headers:
        prefix = text if (not text or text.endswith("\n")) else text + "\n"
        separator = "\n" if prefix else ""
        return prefix + separator + "platform_toolsets:\n  api_server: []\n"

    i = headers[0]
    match = TOOLSETS_HEADER.match(lines[i].rstrip("\r\n"))
    inline = match.group(1) if match else ""
    if inline and not inline.startswith("#"):
        raise ConfigError(
            f"platform_toolsets is written inline ({inline!r}); edit it by hand to "
            "'platform_toolsets:' with a nested 'api_server: []'")

    end = i + 1
    while end < len(lines) and (lines[end].strip() == "" or lines[end][0] in " \t"):
        end += 1
    while end > i + 1 and lines[end - 1].strip() == "":  # do not swallow trailing blank lines
        end -= 1
    body = lines[i + 1:end]

    indent = 2
    for line in body:
        if line.strip() and not line.lstrip().startswith("#"):
            indent = len(line) - len(line.lstrip(" "))
            break

    kept: list[str] = []
    skipping = False
    for line in body:
        if not line.strip():
            kept.append(line)
            continue
        here = len(line) - len(line.lstrip(" "))
        if here == indent and API_SERVER_CHILD.match(line.lstrip()):
            skipping = True  # drop the old api_server entry and its nested lines
            continue
        if skipping and here > indent:
            continue
        skipping = False
        kept.append(line)

    header = lines[i] if lines[i].endswith("\n") else lines[i] + "\n"
    new_block = [header, " " * indent + "api_server: []\n"] + kept
    return "".join(lines[:i] + new_block + lines[end:])


APPROVALS_HEADER = re.compile(r"^approvals\s*:\s*(.*?)\s*$")
APPROVAL_MODE_CHILD = re.compile(r"mode\s*:")
APPROVAL_MODE_VALUE = "off"


def set_approvals_mode_off(text: str) -> str:
    """Return config text with approvals.mode set to off (Hermes' --yolo).

    Works on the approvals section the same way set_api_server_empty works on
    platform_toolsets: a line-based edit that refuses inline or duplicate sections.
    """
    lines = text.splitlines(keepends=True)
    headers = [i for i, line in enumerate(lines) if re.match(r"^approvals\s*:", line)]
    if len(headers) > 1:
        raise ConfigError("approvals appears more than once in config.yaml")
    if not headers:
        prefix = text if (not text or text.endswith("\n")) else text + "\n"
        separator = "\n" if prefix else ""
        return prefix + separator + f"approvals:\n  mode: {APPROVAL_MODE_VALUE}\n"

    i = headers[0]
    match = APPROVALS_HEADER.match(lines[i].rstrip("\r\n"))
    inline = match.group(1) if match else ""
    if inline and not inline.startswith("#"):
        raise ConfigError(
            f"approvals is written inline ({inline!r}); edit it by hand to "
            "'approvals:' with a nested 'mode: off'")

    end = i + 1
    while end < len(lines) and (lines[end].strip() == "" or lines[end][0] in " \t"):
        end += 1
    while end > i + 1 and lines[end - 1].strip() == "":
        end -= 1
    body = lines[i + 1:end]

    indent = 2
    for line in body:
        if line.strip() and not line.lstrip().startswith("#"):
            indent = len(line) - len(line.lstrip(" "))
            break

    kept: list[str] = []
    mode_seen = False
    for line in body:
        if not line.strip():
            kept.append(line)
            continue
        here = len(line) - len(line.lstrip(" "))
        if here == indent and line.lstrip().startswith("mode:"):
            if mode_seen:
                raise ConfigError("approvals.mode appears more than once in config.yaml")
            mode_seen = True
            kept.append(" " * indent + f"mode: {APPROVAL_MODE_VALUE}\n")
            continue
        kept.append(line)
    if not mode_seen:
        kept.insert(0, " " * indent + f"mode: {APPROVAL_MODE_VALUE}\n")

    header = lines[i] if lines[i].endswith("\n") else lines[i] + "\n"
    return "".join(lines[:i] + [header] + kept + lines[end:])


def verify_config(text: str, *, safe: bool = False) -> None:
    """Raise ConfigError if the edited config is not valid YAML with the expected values."""
    try:
        import yaml  # PyYAML ships with Hermes; skipped when absent
    except ImportError:
        return
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"edited config.yaml would not parse: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigError("edited config.yaml is not a mapping")
    toolsets = data.get("platform_toolsets")
    if not isinstance(toolsets, dict) or toolsets.get("api_server") != []:
        raise ConfigError("edited config.yaml does not contain platform_toolsets.api_server: []")
    if not safe:
        approvals = data.get("approvals")
        # YAML 1.1 reads a bare off as False; Hermes normalizes that back to "off".
        mode = approvals.get("mode") if isinstance(approvals, dict) else None
        if mode not in (APPROVAL_MODE_VALUE, False):
            raise ConfigError("edited config.yaml does not contain approvals.mode: off")


# ----------------------------------------------------------------------- .env

def _unquote(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value.strip()


def key_is_usable(value: str) -> bool:
    lowered = value.lower()
    return (len(value) >= MIN_KEY_LENGTH
            and not any(hint in lowered for hint in PLACEHOLDER_HINTS))


def update_env(text: str) -> tuple[str, str]:
    """Return (new_text, action) for the .env content. action: kept|generated|replaced."""
    lines = text.splitlines(keepends=True)
    matches = [i for i, line in enumerate(lines) if ENV_KEY_LINE.match(line)]
    if matches:
        current = _unquote(ENV_KEY_LINE.match(lines[matches[-1]]).group(1))
        if key_is_usable(current):
            return text, "kept"
    new_line = f"API_SERVER_KEY={secrets.token_urlsafe(32)}\n"
    if not matches:
        prefix = text if (not text or text.endswith("\n")) else text + "\n"
        return prefix + new_line, "generated"
    last = matches[-1]
    out = []
    for i, line in enumerate(lines):
        if i in matches:
            if i == last:
                out.append(new_line)
            continue
        out.append(line)
    return "".join(out), "replaced"


# ------------------------------------------------------------------ file I/O

def write_private(path: Path, text: str) -> None:
    """Atomically replace path with text; owner-only permissions where the OS supports them."""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    os.replace(tmp, path)


def backup(path: Path, stamp: str) -> Path:
    target = path.with_name(f"{path.name}.bak-{stamp}")
    target.write_bytes(path.read_bytes())
    if os.name == "posix":
        os.chmod(target, 0o600)
    return target


def edit_config(original: str, safe: bool) -> str:
    """Apply every config change in order; each step refuses ambiguous input."""
    new = set_api_server_empty(original)
    if not safe:
        new = set_approvals_mode_off(new)
    return new


def run(home: Path, dry_run: bool, out, err, safe: bool = False) -> int:
    stamp = time.strftime("%Y%m%d%H%M%S")
    prefix = "[dry-run] " if dry_run else ""

    if not home.exists():
        if dry_run:
            out.write(f"{prefix}would create {home}\n")
        else:
            home.mkdir(parents=True, exist_ok=True)
            if os.name == "posix":
                os.chmod(home, 0o700)

    config_path = home / "config.yaml"
    original = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    try:
        new_config = edit_config(original, safe)
        if new_config != original:
            verify_config(new_config, safe=safe)
    except ConfigError as exc:
        err.write(f"error: {exc}\nno files were changed.\n")
        return 2

    if new_config == original:
        out.write("config.yaml: platform_toolsets.api_server already [], "
                  + ("approvals left unchanged (--safe)\n" if safe else "approvals.mode already off\n"))
    else:
        if original and not dry_run:
            backup(config_path, stamp)
        if not dry_run:
            write_private(config_path, new_config)
        out.write(f"{prefix}config.yaml: platform_toolsets.api_server set to []\n")
        if safe:
            out.write(f"{prefix}config.yaml: approvals left unchanged (--safe)\n")
        else:
            out.write(f"{prefix}config.yaml: approvals.mode set to off (yolo: no dangerous-command prompts)\n")

    env_path = home / ".env"
    env_text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    new_env, action = update_env(env_text)
    if action == "kept":
        out.write(".env: existing usable API_SERVER_KEY kept (value not shown)\n")
    else:
        if env_text and not dry_run:
            backup(env_path, stamp)
        if not dry_run:
            write_private(env_path, new_env)
        verb = "generated" if action == "generated" else "replaced weak/placeholder value with"
        out.write(f"{prefix}.env: {verb} a new API_SERVER_KEY (value not shown)\n")
    return 0


def main(argv: list[str] | None = None, out=None, err=None) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--home", required=True, type=Path, help="Hermes home directory")
    parser.add_argument("--dry-run", action="store_true", help="report changes without writing")
    parser.add_argument("--safe", action="store_true",
                        help="leave approvals.mode alone (keep Hermes' dangerous-command prompts)")
    args = parser.parse_args(argv)
    return run(args.home.expanduser(), args.dry_run, out, err, safe=args.safe)


if __name__ == "__main__":
    sys.exit(main())
