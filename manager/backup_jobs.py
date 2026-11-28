"""Single background backup operation with browser-readable progress."""
from __future__ import annotations
import copy
from pathlib import Path
import threading

from . import backup_store, backup_cloud

_LOCK = threading.Lock()
_ROOT = None
_STATUS = dict(state='idle', operation='')


def snapshot(root):
    with _LOCK:
        return copy.deepcopy(_STATUS) if _ROOT == Path(root).resolve() else dict(state='idle')


def start(root, operation, identity=''):
    global _ROOT
    if operation not in ('create', 'cloud-upload', 'cloud-list', 'cloud-download'):
        raise ValueError('Unknown backup operation')
    root = Path(root).resolve()
    with _LOCK:
        if _STATUS['state'] == 'running':
            raise ValueError('A backup operation is already running')
        _ROOT = root
        _STATUS.clear()
        _STATUS.update(state='running', operation=operation, phase='starting',
                       current='', done=0, total=0, error='', result=None)
    thread = threading.Thread(target=_run, args=(root, operation, identity), daemon=True, name='hm-backup')
    try:
        thread.start()
    except Exception:
        with _LOCK:
            _STATUS.update(state='failed', error='Could not start backup operation')
        raise
    return snapshot(root)


def _run(root, operation, identity):
    def progress(**status):
        with _LOCK:
            _STATUS.update(status)
    try:
        if operation == 'create':
            result = backup_store.create(root, progress)
        elif operation == 'cloud-upload':
            result = backup_cloud.upload_latest(root, progress)
        elif operation == 'cloud-list':
            result = {'remote_pairs': backup_cloud.list_remote(root, progress)}
        else:
            result = backup_cloud.download(root, identity, progress)
        with _LOCK:
            _STATUS.update(state='completed', phase='completed', result=result, current='',
                           done=max(_STATUS.get('total', 0), _STATUS.get('done', 0), 1),
                           total=max(_STATUS.get('total', 0), 1), speed_bps=0)
    except Exception as err:
        with _LOCK:
            # No arbitrary SSH error strings are exposed to browsers.
            message = (sftp_safe_error(err) if operation.startswith('cloud') else str(err) if isinstance(err, ValueError) else 'Backup operation failed')
            _STATUS.update(state='failed', phase='failed', error=message)


def sftp_safe_error(err):
    from . import sftp_publish
    return sftp_publish.safe_error(err)
