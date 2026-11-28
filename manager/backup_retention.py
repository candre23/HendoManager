"""Retention policies for automatic SQLite snapshots and complete backup pairs."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import threading

SETTINGS = Path('instance/config/backup-retention.json')
DEFAULTS = {'snapshot_days': 14, 'snapshot_minimum': 10, 'local_pairs': 3}
_LIMITS = {'snapshot_days': (1, 3650), 'snapshot_minimum': (1, 1000), 'local_pairs': (1, 100)}
_LOCK = threading.RLock()


def _integer(name, value):
    if isinstance(value, bool):
        raise ValueError('Invalid retention setting: ' + name)
    try:
        integer = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError('Invalid retention setting: ' + name) from error
    if str(value).strip() != str(integer):
        raise ValueError('Invalid retention setting: ' + name)
    minimum, maximum = _LIMITS[name]
    if not minimum <= integer <= maximum:
        raise ValueError(f'{name} must be between {minimum} and {maximum}')
    return integer


def config(root):
    path = Path(root).resolve() / SETTINGS
    if not path.exists():
        return DEFAULTS.copy()
    if path.is_symlink() or not path.is_file():
        raise ValueError('Invalid retention settings file')
    try:
        settings = json.loads(path.read_text('utf-8'))
    except (OSError, ValueError) as error:
        raise ValueError('Cannot read backup retention settings') from error
    if not isinstance(settings, dict):
        raise ValueError('Invalid backup retention settings')
    return {key: _integer(key, settings.get(key, default)) for key, default in DEFAULTS.items()}


def save(root, snapshot_days, snapshot_minimum, local_pairs):
    root = Path(root).resolve()
    values = {key: _integer(key, value) for key, value in (
        ('snapshot_days', snapshot_days),
        ('snapshot_minimum', snapshot_minimum),
        ('local_pairs', local_pairs),
    )}
    path = root / SETTINGS
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError('Invalid retention settings file')
    temporary = path.with_name('.' + path.name + '.' + os.urandom(6).hex() + '.tmp')
    try:
        with temporary.open('x', encoding='utf-8') as output:
            json.dump(values, output, indent=2)
            output.write('\n')
        if os.name == 'posix':
            temporary.chmod(0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return values


def _snapshot_candidates(root, settings, now):
    directory = root / 'instance/backups'
    if not directory.is_dir() or directory.is_symlink():
        return []
    snapshots = []
    for path in directory.glob('hendomusic_*.sqlite3'):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        snapshots.append((path, stat.st_mtime, stat.st_size))
    snapshots.sort(key=lambda item: (item[1], item[0].name), reverse=True)
    cutoff = now.timestamp() - settings['snapshot_days'] * 86400
    return [(p, size) for p, modified, size in snapshots[settings['snapshot_minimum']:] if modified < cutoff]


def _pair_candidates(root, settings, protect_ids=()):
    from . import backup_store
    folder = root / backup_store.BACKUP_DIR
    if folder.parent.is_symlink() or folder.is_symlink() or not folder.is_dir():
        return []
    items = backup_store.pairs(root)
    protected = set(protect_ids)
    pending = backup_store.pending(root)
    if isinstance(pending, dict):
        protected.add(pending.get('backup_id'))
    return [
        (folder / item['data'], folder / item['images'], item['data_bytes'] + item['images_bytes'])
        for item in items[settings['local_pairs']:]
        if item['id'] not in protected
    ]


def plan(root, *, snapshots=True, local_pairs=True, now=None, protect_ids=()):
    root = Path(root).resolve()
    settings = config(root)
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        raise ValueError('Backup retention requires a timezone-aware clock')
    old_sqlite = _snapshot_candidates(root, settings, now) if snapshots else []
    old_pairs = _pair_candidates(root, settings, protect_ids) if local_pairs else []
    return dict(settings=settings,
                snapshot_files=[p.name for p, _ in old_sqlite],
                snapshot_count=len(old_sqlite), snapshot_bytes=sum(size for _, size in old_sqlite),
                pair_ids=[data.name[len('hm-data-'):-4] for data, _, _ in old_pairs],
                pair_count=len(old_pairs), pair_bytes=sum(size for _, _, size in old_pairs),
                total_bytes=sum(size for _, size in old_sqlite) + sum(size for _, _, size in old_pairs))


def cleanup(root, *, snapshots=True, local_pairs=True, protect_ids=()):
    root = Path(root).resolve()
    with _LOCK:
        report = plan(root, snapshots=snapshots, local_pairs=local_pairs, protect_ids=protect_ids)
        snapshot_dir = root / 'instance/backups'
        complete_dir = snapshot_dir / 'complete'
        snapshots_removed = 0
        pairs_removed = 0
        freed = 0
        # Recalculate eligibility immediately before deletion; names are never
        # taken from a browser request or an external file.
        settings = config(root)
        old_sqlite = _snapshot_candidates(root, settings, dt.datetime.now(dt.timezone.utc)) if snapshots else []
        old_pairs = _pair_candidates(root, settings, protect_ids) if local_pairs else []
        for path, _ in old_sqlite:
            if path.parent != snapshot_dir or path.is_symlink():
                continue
            try:
                size = path.stat().st_size
                path.unlink()
                snapshots_removed += 1
                freed += size
            except FileNotFoundError:
                continue
        for data, images, _ in old_pairs:
            if data.parent != complete_dir or images.parent != complete_dir:
                continue
            if data.is_symlink() or images.is_symlink():
                continue
            if not (data.is_file() and images.is_file()):
                continue
            for path in (data, images):
                try:
                    size = path.stat().st_size
                    path.unlink()
                    freed += size
                except FileNotFoundError:
                    continue
            pairs_removed += 1
        return dict(snapshot_files_removed=snapshots_removed,
                    pairs_removed=pairs_removed, bytes_freed=freed,
                    preview=report)
