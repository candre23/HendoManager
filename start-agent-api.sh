#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
if [[ ! -x .venv/bin/python ]]; then echo 'Run bash install-linux.sh first.' >&2; exit 1; fi
# Localhost-only by default. Exposing this service requires a trusted network and firewall.
exec .venv/bin/python -m manager serve-agent-api --project-root "$ROOT" --host 127.0.0.1 --port 8766
