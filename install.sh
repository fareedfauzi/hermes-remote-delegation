#!/usr/bin/env bash
# Install or remove the remote-delegation skill for a Hermes Agent profile.
#   ./install.sh              install (idempotent; asks for a first worker on a fresh install)
#   ./install.sh --uninstall  remove the skill directory (keeps your agents.yaml)
# Runs as the current user; never needs root and never reads or writes API keys.
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
SKILL_DIR="$HERMES_HOME/skills/autonomous-ai-agents/remote-delegation"
CONFIG_DIR="$HERMES_HOME/delegation"
MARKER=".hermes-remote-delegation"
ACTION="install"

case "${1:-}" in
  "") ;;
  --uninstall) ACTION="uninstall" ;;
  -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
  *) echo "unknown argument: $1" >&2; exit 2 ;;
esac

if [ "$ACTION" = "uninstall" ]; then
  if [ ! -d "$SKILL_DIR" ]; then
    echo "nothing to remove: $SKILL_DIR does not exist"
    exit 0
  fi
  if [ ! -f "$SKILL_DIR/$MARKER" ]; then
    echo "refusing to remove $SKILL_DIR: it lacks the $MARKER marker (not created by this installer)" >&2
    exit 1
  fi
  rm -rf -- "$SKILL_DIR"
  echo "removed $SKILL_DIR"
  echo "kept $CONFIG_DIR/agents.yaml and $CONFIG_DIR/runs.json (delete them yourself if unwanted)"
  exit 0
fi

command -v python3 >/dev/null 2>&1 || { echo "python3 is required" >&2; exit 1; }
for f in SKILL.md delegate.py agents.example.yaml; do
  [ -f "$SRC_DIR/$f" ] || { echo "missing $SRC_DIR/$f" >&2; exit 1; }
done

if [ -e "$SKILL_DIR" ] && [ ! -f "$SKILL_DIR/$MARKER" ]; then
  echo "refusing to overwrite $SKILL_DIR: it exists and lacks the $MARKER marker" >&2
  exit 1
fi

mkdir -p -- "$SKILL_DIR"
if [ -f "$SKILL_DIR/delegate.py" ]; then
  backup="$SKILL_DIR.bak.$(date +%Y%m%d%H%M%S)"
  cp -a -- "$SKILL_DIR" "$backup"
  echo "backed up previous install to $backup"
fi
cp -- "$SRC_DIR/SKILL.md" "$SRC_DIR/delegate.py" "$SKILL_DIR/"
chmod 755 "$SKILL_DIR/delegate.py"
touch "$SKILL_DIR/$MARKER"

mkdir -p -- "$CONFIG_DIR"
chmod 700 "$CONFIG_DIR"
WORKER_NAME=""
WORKER_URL=""
if [ ! -e "$CONFIG_DIR/agents.yaml" ]; then
  cp -- "$SRC_DIR/agents.example.yaml" "$CONFIG_DIR/agents.yaml"
  chmod 600 "$CONFIG_DIR/agents.yaml"
  echo "created $CONFIG_DIR/agents.yaml from the example (all workers disabled)"
  if [ -t 0 ]; then
    echo
    echo "Add your first worker now (press Enter on the name to skip):"
    read -r -p "  Worker name (e.g. worker-a): " WORKER_NAME
    if [ -n "$WORKER_NAME" ]; then
      read -r -p "  Worker URL (e.g. https://worker-a.your-tailnet.ts.net): " WORKER_URL
    fi
  fi
else
  echo "kept existing $CONFIG_DIR/agents.yaml"
fi

if [ -n "$WORKER_NAME" ]; then
  # Validate with delegate.py's own rules, then write the first worker. The key is never asked for or stored.
  if ! PYTHONPATH="$SKILL_DIR" python3 - "$CONFIG_DIR/agents.yaml" "$WORKER_NAME" "$WORKER_URL" <<'PYEOF'
import os, sys, tempfile
import delegate
path, name, url = sys.argv[1], sys.argv[2], sys.argv[3]
if not delegate.NAME_RE.match(name):
    sys.exit("error: worker name must be lowercase letters, digits and dashes (max 32)")
try:
    url = delegate.validate_url(name, url)
except delegate.DelegateError as exc:
    sys.exit(f"error: {exc}")
env_name = "HERMES_" + name.upper().replace("-", "_") + "_API_KEY"
text = (
    "# Written by install.sh. The key is never stored here; it is read from the environment.\n"
    "agents:\n"
    f"  - name: {name}\n"
    f"    url: {url}\n"
    f"    key_env: {env_name}\n"
    "    enabled: true\n"
    "    timeout_seconds: 20\n"
)
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
with os.fdopen(fd, "w") as fh:
    fh.write(text)
os.chmod(tmp, 0o600)
os.replace(tmp, path)
print(f"wrote worker '{name}' to {path}")
PYEOF
  then
    echo "error: worker not saved; edit $CONFIG_DIR/agents.yaml by hand (see agents.example.yaml)" >&2
    WORKER_NAME=""
  fi
fi

python3 -m py_compile "$SKILL_DIR/delegate.py"
echo
echo "installed skill to $SKILL_DIR"
if [ -n "$WORKER_NAME" ]; then
  KEY_VAR="HERMES_$(echo "$WORKER_NAME" | tr 'a-z-' 'A-Z_')_API_KEY"
  cat <<EOF

Last steps:
  1. Get the worker's key. On the WORKER machine, open its Hermes .env file
     (~/.hermes/.env on Linux/macOS, %LOCALAPPDATA%\hermes\.env on Windows)
     and copy the value of API_SERVER_KEY=.
  2. Put it in your shell on THIS machine (do not put it in agents.yaml):
       export $KEY_VAR='paste-key-here'
  3. Check the connection:
       python3 $SKILL_DIR/delegate.py health $WORKER_NAME
EOF
else
  echo "next: edit $CONFIG_DIR/agents.yaml, export the key variables, then run:"
  echo "  python3 $SKILL_DIR/delegate.py list"
fi
