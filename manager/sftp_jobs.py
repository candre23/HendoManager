"""In-memory progress for the local WebUI's one-at-a-time SFTP uploads."""
from __future__ import annotations
import copy
from pathlib import Path
import threading
from . import sftp_publish

_LOCK = threading.Lock()
_JOB = {'state': 'idle'}
_ROOT = None


def snapshot(root, workspace):
    with _LOCK:
        if _ROOT != Path(root).resolve():
            return {'state': 'idle'}
        if _JOB.get('workspace') != int(workspace):
            return {'state': 'busy' if _JOB['state'] == 'running' else 'idle'}
        return copy.deepcopy(_JOB)


def start(root, workspace, package, revision):
    global _ROOT
    if not package or not revision:
        raise ValueError('Reload the publishing page before uploading.')
    root = Path(root).resolve()
    with _LOCK:
        if _JOB['state'] == 'running' or sftp_publish.LOCK.locked():
            raise ValueError('Another SFTP operation is in progress.')
        _ROOT = root
        _JOB.clear()
        _JOB.update(state='running', workspace=int(workspace), package=package,
                    phase='preparing', total=0, uploaded=0, skipped=0,
                    current='', recent=[], error='')
        initial = copy.deepcopy(_JOB)
    worker = threading.Thread(target=_run, args=(root, workspace, package, revision),
                              name='hendomusic-sftp-upload', daemon=True)
    try:
        worker.start()
    except Exception:
        with _LOCK:
            _JOB.update(state='failed', error='Could not start the upload worker.')
        raise
    return initial


def _run(root, workspace, package, revision):
    def progress(**update):
        with _LOCK:
            outcome = update.pop('outcome', None)
            filename = update.pop('filename', None)
            _JOB.update(update)
            if outcome:
                _JOB['recent'].append({'outcome': outcome, 'filename': filename})
                del _JOB['recent'][:-12]
    try:
        result = sftp_publish.upload(root, workspace, package, revision, progress=progress)
        with _LOCK:
            _JOB.update(state='completed', phase='completed', current='',
                        uploaded=len(result['uploaded']), skipped=len(result['skipped']))
    except Exception as err:
        with _LOCK:
            _JOB.update(state='failed', error=sftp_publish.safe_error(err), phase='failed')
