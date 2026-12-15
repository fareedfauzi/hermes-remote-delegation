#!/usr/bin/env bash
# Install or remove the remote-delegation skill for a Hermes Agent profile.
#   ./install.sh              install (idempotent; backs up a previous install)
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
if [ ! -e "$CONFIG_DIR/agents.yaml" ]; then
  cp -- "$SRC_DIR/agents.example.yaml" "$CONFIG_DIR/agents.yaml"
  chmod 600 "$CONFIG_DIR/agents.yaml"
  echo "created $CONFIG_DIR/agents.yaml from the example (all workers disabled)"
else
  echo "kept existing $CONFIG_DIR/agents.yaml"
fi

python3 -m py_compile "$SKILL_DIR/delegate.py"
echo "installed skill to $SKILL_DIR"
echo "next: edit $CONFIG_DIR/agents.yaml, export the key variables, then run:"
echo "  python3 $SKILL_DIR/delegate.py list"
