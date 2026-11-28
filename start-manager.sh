#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
if [[ ! -x .venv/bin/python ]]; then echo 'Run bash install-linux.sh first.' >&2; exit 1; fi
exec .venv/bin/python -m manager serve-phase2 --project-root "$ROOT" --port 8765
