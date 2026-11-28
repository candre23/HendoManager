"""SFTP transfer and retention for complete backup pairs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import posixpath
import re
import secrets
import stat
import time

from . import backup_store, sftp_publish, site_settings

CONFIG = Path('instance/config/backup.json')
FOLDER_RE = re.compile(r'^backups_[A-Za-z0-9_-]{12}$')
DEFAULT_RETENTION = 1


def config(root):
    target = Path(root).resolve() / CONFIG
    if target.exists():
        item = json.loads(target.read_text('utf-8'))
        if not isinstance(item, dict) or not FOLDER_RE.fullmatch(str(item.get('folder', ''))):
            raise ValueError('Backup cloud settings are invalid')
        retention = item.get('retention')
        if type(retention) is not int or not 1 <= retention <= 50:
            raise ValueError('Backup retention must be between 1 and 50')
        parent=_validate_parent(item.get('parent',''))
        return dict(folder=item['folder'], retention=retention, parent=parent)
    created = dict(folder='backups_' + secrets.token_urlsafe(9), retention=DEFAULT_RETENTION, parent='')
    site_settings._atomic_write(target, (json.dumps(created, indent=2)+'\n').encode('utf-8'))
    return created


def _validate_parent(parent):
    parent=str(parent or '').strip()
    if parent and (not parent.startswith('/') or '\\' in parent or '..' in parent.split('/') or len(parent)>1024 or any(ord(c)<32 for c in parent)):
        raise ValueError('Private SFTP parent must be an absolute path without .. or backslashes')
    return parent.rstrip('/') if parent!='/' else '/'


def save(root, folder, retention, parent=''):
    folder = str(folder).strip()
    if not FOLDER_RE.fullmatch(folder):
        raise ValueError('Backup folder must be backups_ followed by twelve letters, numbers, _ or -')
    try:
        retention = int(retention)
    except (TypeError, ValueError):
        raise ValueError('Retention must be a whole number') from None
    if not 1 <= retention <= 50:
        raise ValueError('Retention must be between 1 and 50')
    data = dict(folder=folder, retention=retention, parent=_validate_parent(parent))
    site_settings._atomic_write(Path(root).resolve() / CONFIG, (json.dumps(data, indent=2)+'\n').encode('utf-8'))
    return data


def _remote(client, website_root, folder, create=False, parent=''):
    # Use a sibling of the web document root, never a child of it.
    parent = parent or posixpath.dirname(website_root.rstrip('/'))
    if not parent or parent == website_root:
        raise ValueError('Cannot establish a private SFTP directory outside the website root.')
    target = posixpath.join(parent, folder)
    if website_root == '/' or target.startswith(website_root.rstrip('/') + '/'):
        raise ValueError('Backup directory cannot be inside the public website.')
    info = sftp_publish._lstat(client, target)
    if info is None:
        if not create:
            return target, False
        client.mkdir(target, mode=0o700)
        info = sftp_publish._lstat(client, target)
    if not info or not stat.S_ISDIR(info.st_mode):
        raise ValueError('Remote backup destination is not a directory')
    resolved = client.normalize(target)
    if resolved == website_root or resolved.startswith(website_root.rstrip('/') + '/'):
        raise ValueError('Backup folder resolves inside the public website root')
    if (info.st_mode & 0o077):
        # Servers may have an existing folder created permissively; tighten it.
        client.chmod(target, 0o700)
        info = client.lstat(target)
        if info.st_mode & 0o077:
            raise ValueError('Remote backup folder permissions are too permissive')
    return target, True


def _pairs(client, directory):
    names = {item.filename for item in client.listdir_attr(directory) if stat.S_ISREG(item.st_mode)}
    found = []
    for name in names:
        match = backup_store.DATA_RE.fullmatch(name)
        if match:
            identity = match.group(1)
            image = 'hm-images-' + identity + '.zip'
            if image in names:
                found.append(identity)
    return sorted(found, reverse=True)


def _ready(root):
    settings = sftp_publish.load(root)
    if not sftp_publish.ready(settings):
        raise ValueError('Configure and test SFTP publishing before using cloud backups')
    return settings, config(root)


def list_remote(root, progress=None):
    if progress:
        progress(phase='connecting', current='', done=0, total=1)
    settings, cfg = _ready(root)
    with sftp_publish.LOCK:
        with sftp_publish.connect(settings) as (client, website):
            if progress:
                progress(phase='listing', current='', done=0, total=1)
            directory, exists = _remote(client, website, cfg['folder'], parent=cfg['parent'])
            return _pairs(client, directory) if exists else []


def upload_latest(root, progress=None):
    if progress:
        progress(phase='checking local backup', current='', done=0, total=2)
    settings, cfg = _ready(root)
    options = backup_store.pairs(root)
    if not options:
        raise ValueError('Create a local backup pair first')
    item = options[0]
    backup_store.validate_pair(root, item['id'])
    folder = Path(root).resolve() / backup_store.BACKUP_DIR
    archives = [(item[kind], folder / item[kind]) for kind in ('images', 'data')]
    sizes = [path.stat().st_size for _, path in archives]
    byte_total = sum(sizes)
    work_total = 2 * byte_total  # Upload, then read the remote file back for verification.
    sent_total = 0
    completed_bytes = 0

    def report(phase, index, name='', file_done=0, work_done=None, speed=0, sent=None):
        if progress:
            progress(phase=phase, current=name, done=index, total=len(archives),
                     work_done=(2 * completed_bytes if work_done is None else work_done),
                     work_total=work_total, bytes_total=byte_total,
                     bytes_transferred=sent_total if sent is None else sent,
                     file_done=file_done, file_total=sizes[index] if index < len(sizes) else 0,
                     speed_bps=int(speed))

    report('connecting', 0)
    with sftp_publish.LOCK:
        with sftp_publish.connect(settings) as (client, website):
            directory, _ = _remote(client, website, cfg['folder'], create=True, parent=cfg['parent'])
            for index, (name, source) in enumerate(archives):
                size = sizes[index]
                destination = posixpath.join(directory, name)
                report('checking remote', index, name)
                existing = sftp_publish._lstat(client, destination)
                check_start = time.monotonic()

                def checked(read, idx=index, filename=name, started=check_start):
                    report('checking remote', idx, filename, file_done=read,
                           speed=read / max(time.monotonic() - started, 0.001))

                if not sftp_publish._same(client, source, destination, existing,
                                          check_progress=checked):
                    send_start = time.monotonic()

                    def sent(amount, _file_size, idx=index, filename=name, started=send_start):
                        report('uploading', idx, filename, file_done=amount,
                               work_done=2 * completed_bytes + amount,
                               speed=amount / max(time.monotonic() - started, 0.001),
                               sent=sent_total + amount)

                    verify_start = [None]

                    def verification(read, idx=index, filename=name):
                        if verify_start[0] is None:
                            verify_start[0] = time.monotonic()
                        report('verifying upload', idx, filename, file_done=read,
                               work_done=2 * completed_bytes + size + read,
                               speed=read / max(time.monotonic() - verify_start[0], 0.001),
                               sent=sent_total + size)

                    sftp_publish._replace(client, source, destination, existing,
                                          transfer_progress=sent, verify_progress=verification)
                    sent_total += size
                completed_bytes += size
                report('file complete', index + 1, name, file_done=size)
            report('applying retention', len(archives))
            remote = _pairs(client, directory)
            if item['id'] not in remote:
                raise ValueError('Uploaded backup pair could not be verified')
            for old in remote[cfg['retention']:]:
                for name in ('hm-data-' + old + '.zip', 'hm-images-' + old + '.zip'):
                    client.remove(posixpath.join(directory, name))
            report('uploaded', len(archives))
            return dict(uploaded=item['id'], retained=_pairs(client, directory), destination=directory)


def download(root, identity, progress=None):
    if not re.fullmatch(r'\d{8}T\d{12}Z-[0-9a-f]{8}', str(identity)):
        raise ValueError('Invalid cloud backup selection')
    settings, cfg = _ready(root)
    target = Path(root).resolve() / backup_store.BACKUP_DIR
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == 'posix':
        target.chmod(0o700)
    temps = []
    try:
        if progress:
            progress(phase='connecting', current='', done=0, total=2)
        with sftp_publish.LOCK:
            with sftp_publish.connect(settings) as (client, website):
                directory, exists = _remote(client, website, cfg['folder'], parent=cfg['parent'])
                if not exists or identity not in _pairs(client, directory):
                    raise ValueError('Cloud backup pair is not available')
                names = ['hm-' + kind + '-' + identity + '.zip' for kind in ('images', 'data')]
                sizes = [client.stat(posixpath.join(directory, name)).st_size for name in names]
                total_size = sum(sizes)
                completed = 0
                for idx, name in enumerate(names):
                    temp = target / ('.' + name + '.' + secrets.token_hex(8) + '.tmp')
                    temps.append((temp, target / name))
                    started = time.monotonic()
                    if progress:
                        progress(phase='downloading', current=name, done=idx, total=2,
                                 bytes_total=total_size, bytes_transferred=completed,
                                 work_done=completed, work_total=total_size,
                                 file_done=0, file_total=sizes[idx], speed_bps=0)

                    def receive(amount, _file_size, index=idx, filename=name, base=completed, begin=started):
                        if progress:
                            progress(phase='downloading', current=filename, done=index, total=2,
                                     bytes_total=total_size, bytes_transferred=base + amount,
                                     work_done=base + amount, work_total=total_size,
                                     file_done=amount, file_total=sizes[index],
                                     speed_bps=int(amount / max(time.monotonic() - begin, 0.001)))

                    client.get(posixpath.join(directory, name), str(temp), callback=receive)
                    completed += sizes[idx]
                    if os.name == 'posix':
                        temp.chmod(0o600)
        if progress:
            progress(phase='validating download', current='', done=2, total=2,
                     work_done=total_size, work_total=total_size, bytes_total=total_size,
                     bytes_transferred=completed, file_done=0, file_total=0, speed_bps=0)
        # Validate the complete downloaded pair before replacing local backups.
        temporary = target / ('.download-' + secrets.token_hex(8))
        temporary.mkdir()
        try:
            for source, dest in temps:
                os.replace(source, temporary / dest.name)
            backup_store.validate_pair_at(temporary, identity)
            for _source, dest in temps:
                os.replace(temporary / dest.name, dest)
        finally:
            try:
                temporary.rmdir()
            except OSError:
                pass
        if progress:
            progress(phase='downloaded', current='', done=2, total=2)
        return dict(downloaded=identity)
    finally:
        for source, _ in temps:
            source.unlink(missing_ok=True)
