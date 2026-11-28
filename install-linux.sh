#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
PYTHON="${PYTHON:-python3}"
if ! "$PYTHON" -c 'import sys; assert sys.version_info >= (3,11)' 2>/dev/null; then
    echo 'Python 3.11 or later is required.' >&2
    exit 1
fi
if [[ ! -x .venv/bin/python ]]; then
    if ! "$PYTHON" -m venv .venv; then
        echo 'Unable to create venv. Install the python3-venv OS package and retry.' >&2
        exit 1
    fi
fi
.venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt
.venv/bin/python -m manager init-install --project-root "$ROOT"
.venv/bin/python -m manager setup-plugin --project-root "$ROOT" --plugin facebook-text
printf '\nInstallation complete. Run: ./start-manager.sh\n'
echo 'Agent API is opt-in: ./start-agent-api.sh'
