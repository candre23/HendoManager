"""Portable two-archive backups, validation and offline restore staging."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import sqlite3
import tempfile
import zipfile

from . import storage, site_settings

BACKUP_DIR = Path('instance/backups/complete')
CONFIG = Path('instance/config/backup.json')
PENDING = Path('instance/backups/pending-restore.json')
DATA_RE = re.compile(r'^hm-data-(\d{8}T\d{12}Z-[0-9a-f]{8})\.zip$')
IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.svg', '.webp', '.avif', '.ico', '.gif', '.bmp'}
VERSION = 1
LIMIT_ENTRIES = 200000


def _path(root, relative):
    return Path(root).resolve() / relative


def _hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as fp:
        for chunk in iter(lambda: fp.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _file_entries(root):
    """Yield only mutable settings, custom presentation and image resources."""
    root = Path(root).resolve()
    areas = ('instance/config', 'instance/site_theme', 'instance/media',
             'instance/agent_uploads', 'public_site')
    for relative in areas:
        directory = root / relative
        if not directory.exists():
            continue
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError('Backup source directory is not a regular directory: ' + relative)
        for base, dirs, files in os.walk(directory, followlinks=False):
            base = Path(base)
            if any((base / name).is_symlink() for name in dirs):
                raise ValueError('Backup contains a linked directory under ' + relative)
            for name in sorted(files):
                item = base / name
                if item.is_symlink() or not item.is_file():
                    raise ValueError('Backup contains an unsupported file under ' + relative)
                rel = item.relative_to(root).as_posix()
                # No credentials, even if someone copies secrets into a selected folder.
                if 'secrets' in item.relative_to(root).parts:
                    continue
                is_image = (item.suffix.lower() in IMAGE_EXTS or relative.startswith('OldSiteData/thumbnails'))
                yield item, rel, is_image
    plugin_root = root / 'plugins'
    if plugin_root.is_dir() and not plugin_root.is_symlink():
        for plugin in sorted(plugin_root.iterdir()):
            if plugin.is_symlink():
                raise ValueError('Plugin directory is a symbolic link')
            manifest = plugin / 'plugin.json'
            if plugin.is_dir() and manifest.exists():
                if not manifest.is_file() or manifest.is_symlink():
                    raise ValueError('Plugin manifest is not a regular file')
                yield manifest, manifest.relative_to(root).as_posix(), False
    special = root / 'instance/site_settings.json'
    if special.exists():
        if not special.is_file() or special.is_symlink():
            raise ValueError('Invalid website settings file')
        yield special, 'instance/site_settings.json', False


def _manifest(identity, kind, entries, **extra):
    return dict(format='hendomusic-backup', version=VERSION, backup_id=identity, kind=kind,
                files=entries, **extra)


def _zip_manifest(out, manifest):
    raw = (json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')
    out.writestr('backup-manifest.json', raw)


def _snapshot_db(root, destination):
    dbfile = _path(root, 'instance/db/hendomusic.sqlite3')
    if not dbfile.is_file() or dbfile.is_symlink():
        raise ValueError('Manager database is missing or invalid')
    with storage.open_database(dbfile) as db:
        storage.integrity_check(db)
        storage.backup_database(db, destination)
        return int(db.execute('PRAGMA user_version').fetchone()[0])


def create(root, progress=None):
    root = Path(root).resolve()
    folder = _path(root, BACKUP_DIR)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == 'posix': folder.chmod(0o700)
    identity = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '-' + secrets.token_hex(4)
    data = folder / ('hm-data-' + identity + '.zip')
    images = folder / ('hm-images-' + identity + '.zip')
    temporary_data = folder / ('.' + data.name + '.tmp')
    temporary_images = folder / ('.' + images.name + '.tmp')
    with tempfile.TemporaryDirectory(prefix='.hm-snapshot-', dir=folder) as stage:
        snapshot = Path(stage) / 'database.sqlite3'
        if progress: progress(phase='snapshotting database', current='SQLite database')
        schema = _snapshot_db(root, snapshot)
        entries = list(_file_entries(root))
        data_sources = [(snapshot, 'instance/db/hendomusic.sqlite3')]
        image_sources = []
        for source, relative, image in entries:
            (image_sources if image else data_sources).append((source, relative))
        try:
            if progress: progress(phase='archiving images', total=len(data_sources) + len(image_sources), done=0)
            image_records = []
            with zipfile.ZipFile(temporary_images, 'x', compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
                for item, relative in image_sources:
                    archive.write(item, relative, compress_type=zipfile.ZIP_STORED)
                    image_records.append(dict(path=relative, bytes=item.stat().st_size, sha256=_hash(item)))
                    if progress: progress(done=len(image_records), current=relative)
                _zip_manifest(archive, _manifest(identity, 'images', image_records))
            if os.name == 'posix': temporary_images.chmod(0o600)
            image_sha = _hash(temporary_images)
            data_records = []
            if progress: progress(phase='archiving database and settings')
            with zipfile.ZipFile(temporary_data, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
                for item, relative in data_sources:
                    archive.write(item, relative, compress_type=zipfile.ZIP_DEFLATED)
                    data_records.append(dict(path=relative, bytes=item.stat().st_size, sha256=_hash(item)))
                    if progress: progress(done=len(image_records) + len(data_records), current=relative)
                _zip_manifest(archive, _manifest(identity, 'data', data_records,
                       images_sha256=image_sha, schema_version=schema))
            if os.name == 'posix': temporary_data.chmod(0o600)
            os.replace(temporary_images, images)
            os.replace(temporary_data, data)
        finally:
            temporary_data.unlink(missing_ok=True)
            temporary_images.unlink(missing_ok=True)
    result = dict(id=identity, data=data.name, images=images.name,
                  data_bytes=data.stat().st_size, images_bytes=images.stat().st_size,
                  file_count=len(data_sources)+len(image_sources))
    try:
        from . import backup_retention
        backup_retention.cleanup(root, snapshots=False, protect_ids={identity})
    except (OSError, ValueError) as error:
        print('Backup retention warning:', error)
    return result


def pairs(root):
    folder = _path(root, BACKUP_DIR)
    if not folder.is_dir():
        return []
    result = []
    for path in folder.iterdir():
        match = DATA_RE.fullmatch(path.name)
        if not match or not path.is_file() or path.is_symlink():
            continue
        identity = match.group(1)
        images = folder / ('hm-images-' + identity + '.zip')
        if images.is_file() and not images.is_symlink():
            result.append(dict(id=identity, data=path.name, images=images.name,
                               data_bytes=path.stat().st_size, images_bytes=images.stat().st_size))
    return sorted(result, key=lambda item: item['id'], reverse=True)


def _members(path, kind, identity):
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) > LIMIT_ENTRIES:
            raise ValueError('Too many files in the backup')
        names = [x.filename for x in members]
        if len(names) != len(set(names)) or 'backup-manifest.json' not in names:
            raise ValueError('Backup contains duplicate entries or lacks a manifest')
        manifest_info = archive.getinfo('backup-manifest.json')
        if manifest_info.file_size > 20_000_000:
            raise ValueError('Backup manifest is unexpectedly large')
        record = json.loads(archive.read('backup-manifest.json'))
        if not isinstance(record, dict) or record.get('format') != 'hendomusic-backup' or record.get('version') != VERSION or record.get('backup_id') != identity or record.get('kind') != kind:
            raise ValueError('Backup pair metadata does not match')
        files = record.get('files')
        if not isinstance(files, list) or len(files) != len(members)-1:
            raise ValueError('Backup file index is invalid')
        indexed = {}
        for item in files:
            if not isinstance(item, dict):
                raise ValueError('Invalid backup member')
            name = item.get('path')
            if not isinstance(name, str) or name in indexed or not _safe_member(name, kind):
                raise ValueError('Backup has an unsafe or unexpected path')
            if type(item.get('bytes')) is not int or item['bytes'] < 0 or not re.fullmatch(r'[0-9a-f]{64}', str(item.get('sha256', ''))):
                raise ValueError('Backup member hash or size is invalid')
            indexed[name] = item
        if set(names) != set(indexed) | {'backup-manifest.json'}:
            raise ValueError('Backup contents differ from the manifest')
        if sum(x.file_size for x in members) > 100 * 1024**3:
            raise ValueError('Backup size exceeds the supported limit')
        for member in members:
            if member.filename == 'backup-manifest.json':
                continue
            if member.is_dir() or (member.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError('Backup contains a directory or link')
            metadata = indexed[member.filename]
            if member.file_size != metadata['bytes']:
                raise ValueError('Backup member has the wrong size')
            digest = hashlib.sha256()
            with archive.open(member, 'r') as stream:
                for chunk in iter(lambda: stream.read(1024*1024), b''):
                    digest.update(chunk)
            if digest.hexdigest() != metadata['sha256']:
                raise ValueError('Backup failed file verification')
        return record


def _safe_member(name, kind):
    if '\\' in name or not name or name.startswith('/') or '\x00' in name:
        return False
    if PurePosixPath(name).as_posix() != name:
        return False
    parts = PurePosixPath(name).parts
    if any(x in ('', '.', '..') or ':' in x for x in parts):
        return False
    if name == 'instance/db/hendomusic.sqlite3':
        return kind == 'data'
    if name == 'instance/site_settings.json':
        return kind == 'data'
    if len(parts)==3 and parts[0]=='plugins' and parts[2]=='plugin.json':
        return kind == 'data'
    roots = (('instance', 'config'), ('instance', 'site_theme'), ('instance', 'media'),
             ('instance', 'agent_uploads'), ('public_site',), ('OldSiteData', 'thumbnails'))
    if not any(parts[:len(p)] == p and len(parts)>len(p) for p in roots):
        return False
    if 'secrets' in parts or any(x.startswith('.') for x in parts):
        return False
    is_image = PurePosixPath(name).suffix.lower() in IMAGE_EXTS or parts[:2] == ('OldSiteData','thumbnails')
    return is_image if kind == 'images' else not is_image


def validate_pair_at(folder, identity):
    if not re.fullmatch(r'\d{8}T\d{12}Z-[0-9a-f]{8}', str(identity)):
        raise ValueError('Invalid backup identifier')
    folder = Path(folder)
    data = folder / ('hm-data-' + identity + '.zip')
    images = folder / ('hm-images-' + identity + '.zip')
    if not data.is_file() or not images.is_file() or data.is_symlink() or images.is_symlink():
        raise ValueError('The selected backup pair is missing')
    metadata = _members(data, 'data', identity)
    _members(images, 'images', identity)
    if _hash(images) != metadata.get('images_sha256'):
        raise ValueError('The image archive does not match the database archive')
    if metadata.get('schema_version') != 13:
        raise ValueError('Backup database schema is not supported by this Manager release')
    if not any(x['path']=='instance/db/hendomusic.sqlite3' for x in metadata['files']):
        raise ValueError('Database is absent from this backup')
    return metadata


def validate_pair(root, identity):
    return validate_pair_at(_path(root, BACKUP_DIR), identity)


def pending(root):
    file = _path(root, PENDING)
    if not file.exists():
        return None
    return json.loads(file.read_text('utf-8'))


def stage_restore(root, identity):
    root = Path(root).resolve()
    validate_pair(root, identity)
    if pending(root):
        raise ValueError('A restore is already staged. Cancel it first.')
    marker = _path(root, PENDING)
    site_settings._atomic_write(marker, (json.dumps(dict(backup_id=identity)) + '\n').encode('utf-8'))
    return identity


def cancel_restore(root):
    _path(root, PENDING).unlink(missing_ok=True)


def apply_pending(root):
    """Run before starting the WebUI, with the agent API stopped."""
    root = Path(root).resolve()
    request = pending(root)
    if not request:
        return None
    identity = request['backup_id']
    validate_pair(root, identity)
    folder = _path(root, BACKUP_DIR)
    db_target = _path(root, 'instance/db/hendomusic.sqlite3')
    # A recovery snapshot is created before any restored data is installed.
    safety = create(root)
    stage = folder / ('.restore-' + secrets.token_hex(8))
    stage.mkdir(mode=0o700)
    try:
        for kind in ('images', 'data'):
            with zipfile.ZipFile(folder / ('hm-' + kind + '-' + identity + '.zip')) as archive:
                for info in archive.infolist():
                    if info.filename == 'backup-manifest.json':
                        continue
                    target = stage / info.filename
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(info) as stream, target.open('xb') as output:
                        shutil.copyfileobj(stream, output, 1024 * 1024)
        incoming = stage / 'instance/db/hendomusic.sqlite3'
        with sqlite3.connect(f'file:{incoming.as_posix()}?mode=ro', uri=True) as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('Restored database failed integrity check')
        # Other SQLite connections must be stopped before replacing the database.
        with sqlite3.connect(str(db_target), timeout=1) as active:
            active.execute('BEGIN EXCLUSIVE')
            active.execute('ROLLBACK')
        # Remove stale SQLite sidecars before placing the restored database.
        with sqlite3.connect(str(db_target), timeout=3) as live:
            live.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        for suffix in ('-wal', '-shm'):
            Path(str(db_target) + suffix).unlink(missing_ok=True)
        files = sorted(x for x in stage.rglob('*') if x.is_file())
        files.sort(key=lambda x: x.relative_to(stage).as_posix() == 'instance/db/hendomusic.sqlite3')
        for source in files:
            rel = source.relative_to(stage)
            dest = root / rel
            if any(path.is_symlink() for path in [dest, *dest.parents] if path != root and (path == dest or root in path.parents)):
                raise ValueError('Restore destination contains a symbolic link: ' + rel.as_posix())
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, dest)
        cancel_restore(root)
        result = dict(restored=identity, emergency_backup=safety['id'],
                      completed_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds'))
        try:
            site_settings._atomic_write(root/'instance/reports/last-restore.json',
                                        (json.dumps(result,indent=2)+'\n').encode('utf-8'))
        except OSError:
            pass
        return result
    finally:
        shutil.rmtree(stage, ignore_errors=True)
