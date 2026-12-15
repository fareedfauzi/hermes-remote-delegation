#!/usr/bin/env bash
# Configure this machine's Hermes as a delegation worker (Linux/macOS).
# Usage: ./install-worker.sh [--dry-run] [--safe]
# Edits config.yaml (platform_toolsets.api_server: [], approvals.mode: off) and makes
# sure .env holds a usable API_SERVER_KEY. --safe keeps approvals unchanged.
# Backs up anything it changes. Never prints the key.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -n "${HERMES_HOME:-}" ]; then
  hermes_home="$HERMES_HOME"
else
  hermes_home="$HOME/.hermes"
fi

py=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then py="$candidate"; break; fi
done
if [ -z "$py" ]; then
  echo "error: Python 3 is required but was not found on PATH." >&2
  exit 2
fi

echo "Hermes home: $hermes_home"
exec "$py" "$here/configure_worker.py" --home "$hermes_home" "$@"
