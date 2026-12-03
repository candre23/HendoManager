"""Tracks plugin environment setup jobs for the WebUI."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import threading
import time

from .plugin_runner import discover_plugins, setup_plugin

_LOCK = threading.Lock()
_JOBS = {}


def _root_key(root):
    return str(Path(root).resolve())


def _now():
    return datetime.now(timezone.utc).isoformat()


def snapshot(root):
    with _LOCK:
        job = _JOBS.get(_root_key(root))
        if not job:
            return {'state': 'idle', 'plugin_id': '', 'step': '', 'elapsed_seconds': 0}
        result = dict(job)
    if result['state'] == 'running':
        result['elapsed_seconds'] = int(time.monotonic() - result['started_monotonic'])
    result.pop('started_monotonic', None)
    return result


def start(root, plugin_id):
    root = Path(root).resolve()
    available = [p for p in discover_plugins(root) if p['id'] == plugin_id]
    if not available:
        raise ValueError('Plugin is not installed')
    if not available[0]['enabled']:
        raise ValueError('Enable the plugin before setting it up')
    key = _root_key(root)
    with _LOCK:
        previous = _JOBS.get(key)
        if previous and previous['state'] == 'running':
            raise ValueError('A plugin is already being set up. Wait for it to finish.')
        _JOBS[key] = {
            'state': 'running', 'plugin_id': plugin_id,
            'step': 'Starting setup', 'error': '', 'started_at': _now(),
            'started_monotonic': time.monotonic(), 'elapsed_seconds': 0,
        }

    def update(message):
        with _LOCK:
            _JOBS[key]['step'] = str(message)[:300]

    def work():
        try:
            setup_plugin(root, plugin_id, progress=update)
        except Exception as exc:
            with _LOCK:
                job = _JOBS[key]
                job['state'] = 'failed'
                job['step'] = 'Setup failed'
                job['error'] = str(exc)[-1200:]
                job['elapsed_seconds'] = int(time.monotonic() - job['started_monotonic'])
                job['finished_at'] = _now()
        else:
            with _LOCK:
                job = _JOBS[key]
                job['state'] = 'success'
                job['step'] = 'Plugin ready'
                job['elapsed_seconds'] = int(time.monotonic() - job['started_monotonic'])
                job['finished_at'] = _now()

    thread = threading.Thread(target=work, daemon=True, name='plugin-setup-'+plugin_id)
    thread.start()
    return snapshot(root)
