"""Local-only password-authenticated SFTP publishing of generated public packages."""
from __future__ import annotations

import base64
import ctypes
import errno
import hashlib
import hmac
import json
import os
from pathlib import Path
import posixpath
import re
import secrets
import socket
import stat
import threading
from contextlib import contextmanager
import datetime as dt

from . import site_settings, static_publisher

LOCK = threading.Lock()
PUBLIC_FILES = ('favicon.png', 'site.css', 'site.js', 'site-settings.json',
                'site-settings.js', 'events-data.js', 'index.html', 'events.json')
IMAGE_TYPES = {'.jpg', '.jpeg', '.png', '.webp', '.avif', '.svg'}
DEFAULT = dict(host='', port=22, username='', remote_dir='', fingerprint='', password_blob='')


def _path(root):
    return Path(root) / 'instance' / 'secrets' / 'sftp_publish.json'


def _dpapi(data, decrypt=False):
    """Windows current-user DPAPI; never silently fall back to plaintext."""
    if os.name != 'nt':
        raise ValueError('Saved SFTP passwords require Windows DPAPI. Run setup on the Windows Manager host.')
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_ubyte))]
    source = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    inp = Blob(len(data), source)
    out = Blob()
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    try:
        if not fn(ctypes.byref(inp), None, None, None, None, 1, ctypes.byref(out)):
            raise ValueError('Windows could not access the saved SFTP password. Enter it again under the Manager Windows account.')
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        if out.pbData:
            if decrypt:
                ctypes.memset(out.pbData, 0, out.cbData)
            kernel.LocalFree(out.pbData)
        ctypes.memset(source, 0, len(data))


def _linux_cipher(root):
    """Protect local credentials with an owner-only installation key on POSIX."""
    if os.name != 'posix' or root is None:
        raise ValueError('This SFTP password belongs to a different operating system. Re-enter it.')
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise ValueError('SFTP credential encryption requires the cryptography package.') from None
    directory = Path(root).resolve() / 'instance' / 'secrets'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.is_symlink():
        raise ValueError('SFTP secrets directory must not be a symbolic link.')
    directory.chmod(0o700)
    path = directory / 'sftp_fernet.key'
    if not path.exists():
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, 'wb') as file:
                file.write(Fernet.generate_key() + b'\n')
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise ValueError('SFTP key must be a regular file accessible only to the Manager account (chmod 600).')
    return Fernet(path.read_bytes().strip())


def _protect(password, root=None):
    if os.name == 'nt':
        return base64.b64encode(_dpapi(password.encode('utf-8'))).decode('ascii')
    return 'fernet:' + _linux_cipher(root).encrypt(password.encode('utf-8')).decode('ascii')


def _unprotect(blob, root=None):
    if not blob:
        raise ValueError('Enter and save an SFTP password first.')
    try:
        if blob.startswith('fernet:'):
            return _linux_cipher(root).decrypt(blob[7:].encode('ascii')).decode('utf-8')
        if os.name == 'nt':
            return _dpapi(base64.b64decode(blob, validate=True), True).decode('utf-8')
    except Exception:
        raise ValueError('Saved SFTP password unavailable. Re-enter it in SFTP settings.') from None
    raise ValueError('This SFTP password was saved on Windows. Re-enter it on this Linux installation.')


def load(root):
    path = _path(root)
    if not path.exists():
        return {**DEFAULT, '_secret_root': str(Path(root).resolve())}
    try:
        data = json.loads(path.read_text('utf-8'))
        if not isinstance(data, dict):
            raise ValueError()
        return {**{key: data.get(key, value) for key, value in DEFAULT.items()}, '_secret_root': str(Path(root).resolve())}
    except (OSError, ValueError):
        raise ValueError('SFTP settings cannot be read. Repair or remove the local SFTP configuration file.') from None


def _validate(host, port, username, remote_dir, fingerprint):
    host, username, remote_dir, fingerprint = (str(x).strip() for x in (host, username, remote_dir, fingerprint))
    if not host or len(host) > 253 or not re.fullmatch(r'[A-Za-z0-9._:-]+', host):
        raise ValueError('Enter a hostname or IP address, without sftp:// or a path.')
    try:
        port = int(port)
        if not 1 <= port <= 65535:
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError('SFTP port must be between 1 and 65535.') from None
    if not username or len(username) > 255 or any(ord(x) < 32 for x in username):
        raise ValueError('Enter a valid SFTP username.')
    if not remote_dir or len(remote_dir) > 1024 or '\\' in remote_dir or any(ord(x) < 32 for x in remote_dir) or '..' in remote_dir.split('/'):
        raise ValueError('Enter the existing remote website directory, for example /public_html or .')
    if fingerprint and not re.fullmatch(r'SHA256:[A-Za-z0-9+/]{43}', fingerprint):
        raise ValueError('Enter an OpenSSH SHA256 host fingerprint (SHA256: followed by 43 characters).')
    return dict(host=host, port=port, username=username, remote_dir=remote_dir, fingerprint=fingerprint)


def save(root, *, host, port, username, remote_dir, fingerprint, password='', clear_password=False):
    new = _validate(host, port, username, remote_dir, fingerprint)
    with LOCK:
        old = load(root)
        # Never reuse credentials for a different server or account.
        same_account = all(new[k] == old[k] for k in ('host', 'port', 'username'))
        if clear_password:
            blob = ''
        elif password:
            if len(password) > 4096:
                raise ValueError('SFTP password is too long.')
            blob = _protect(password, root)
        else:
            blob = old['password_blob'] if same_account else ''
        new['password_blob'] = blob
        site_settings._atomic_write(_path(root), (json.dumps(new, indent=2)+'\n').encode('utf-8'))
        if os.name == 'posix':
            _path(root).chmod(0o600)
    return new


def revision(config):
    return hashlib.sha256(json.dumps({k:v for k,v in config.items() if k != '_secret_root'}, sort_keys=True).encode()).hexdigest()


def ready(config):
    return all(config.get(k) for k in ('host', 'username', 'remote_dir', 'fingerprint', 'password_blob'))


def _paramiko():
    try:
        import paramiko
        return paramiko
    except ImportError:
        raise ValueError('SFTP dependency not installed. Run: py -m pip install paramiko') from None


def _fingerprint(key):
    return 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')


@contextmanager
def _transport(config):
    pm = _paramiko()
    sock = socket.create_connection((config['host'], config['port']), timeout=12)
    transport = None
    try:
        transport = pm.Transport(sock)
        transport.banner_timeout = 15
        transport.auth_timeout = 15
        transport.channel_timeout = 20
        transport.start_client(timeout=20)
        yield transport
    finally:
        try:
            if transport is not None:
                transport.close()
        finally:
            sock.close()


def inspect_fingerprint(config):
    if not config.get('host'):
        raise ValueError('Save the hostname and port first.')
    with _transport(config) as transport:
        return _fingerprint(transport.get_remote_server_key())


@contextmanager
def connect(config):
    if not ready(config):
        raise ValueError('Save the hostname, username, remote directory, password and verified host fingerprint first.')
    pm = _paramiko()
    with _transport(config) as transport:
        actual = _fingerprint(transport.get_remote_server_key())
        if not hmac.compare_digest(actual, config['fingerprint']):
            raise ValueError('SFTP server fingerprint does not match the saved fingerprint. No credentials or files were sent. Verify the server identity before updating settings.')
        password = _unprotect(config['password_blob'], config.get('_secret_root'))
        try:
            transport.auth_password(config['username'], password)
        finally:
            del password
        if not transport.is_authenticated():
            raise ValueError('SFTP authentication failed. Check username and password.')
        channel = transport.open_session(timeout=20)
        try:
            channel.settimeout(30)
            channel.invoke_subsystem('sftp')
            with pm.SFTPClient(channel) as client:
                root = client.normalize(config['remote_dir'])
                if not stat.S_ISDIR(client.stat(root).st_mode):
                    raise ValueError('Remote website directory is not a directory.')
                yield client, root
        finally:
            channel.close()


def _missing(err):
    return isinstance(err, FileNotFoundError) or getattr(err, 'errno', None) == errno.ENOENT


def _lstat(client, name):
    try:
        return client.lstat(name)
    except OSError as err:
        if _missing(err):
            return None
        raise


def _remove_temp(client, name):
    try:
        client.remove(name)
    except Exception:
        pass


def test_connection(config):
    """Test destination write permissions without altering any existing file."""
    with connect(config) as (client, root):
        name = posixpath.join(root, '.hm-test-' + secrets.token_hex(16))
        created = False
        try:
            with client.open(name, 'wx') as fp:
                created = True
                fp.write(b'HendoMusic SFTP connection test\n')
        finally:
            if created:
                client.remove(name)
        return root


def package(root, workspace, name=None):
    folder = static_publisher.latest_publication(root)
    if folder is None or (name is not None and folder.name != name):
        raise ValueError('The latest package has changed or does not exist. Generate or reload the package first.')
    try:
        data = json.loads((folder/'events.json').read_text('utf-8'))
        if data['workspace_id'] != int(workspace):
            raise ValueError('Latest package belongs to a different workspace. Generate this week’s package first.')
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        raise ValueError('Generated package is incomplete. Rebuild it first.') from None
    return folder, data


def public_files(folder):
    """Allowlist only public assets. Never traverse DBs, reports, ZIPs or secrets."""
    folder = Path(folder).resolve()
    img = folder/'images'
    if img.is_symlink() or not img.is_dir():
        raise ValueError('Package images folder is missing or invalid. Rebuild it.')
    for name in ('hendomusic-logo.png', 'placeholder.svg'):
        if not (img/name).is_file():
            raise ValueError('Package missing images/'+name+'. Rebuild it first.')
    files = []
    for p in sorted(img.iterdir()):
        if p.suffix.lower() not in IMAGE_TYPES:
            continue
        if p.is_symlink() or not p.is_file() or not re.fullmatch(r'[A-Za-z0-9_. -]+', p.name) or p.name.startswith('.'):
            raise ValueError('Invalid image in generated package: '+p.name)
        files.append((p, 'images/'+p.name))
    for filename in PUBLIC_FILES:
        p = folder/filename
        if not p.is_file() or p.is_symlink():
            raise ValueError('Package missing '+filename+'. Rebuild it first.')
        files.append((p, filename))
    return files


def _digest(fp, progress=None):
    result = hashlib.sha256()
    checked = 0
    for chunk in iter(lambda: fp.read(256*1024), b''):
        result.update(chunk)
        checked += len(chunk)
        if progress:
            progress(checked)
    return result.digest()


def _same(client, local, remote, info, check_progress=None):
    if info is None:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('Remote destination is not a regular file: '+posixpath.basename(remote))
    if info.st_size != local.stat().st_size:
        return False
    with local.open('rb') as source, client.open(remote, 'rb') as target:
        return _digest(source) == _digest(target, progress=check_progress)


def _replace(client, local, remote, existing, progress=None, transfer_progress=None, verify_progress=None):
    temp = remote + '.hm-upload-' + secrets.token_hex(12)
    backup = remote + '.hm-backup-' + secrets.token_hex(12)
    try:
        options = {'confirm': True}
        if transfer_progress is not None:
            options['callback'] = transfer_progress
        client.put(str(local), temp, **options)
        if progress: progress('verifying')
        with local.open('rb') as source, client.open(temp, 'rb') as dest:
            if _digest(source) != _digest(dest, progress=verify_progress):
                raise ValueError('Uploaded file verification failed: '+local.name)
        if existing is None:
            client.rename(temp, remote)
        else:
            try:
                client.posix_rename(temp, remote)
            except OSError as err:
                # Some SFTP servers do not implement the OpenSSH extension.
                # Only use ordinary rename/restore on explicit unsupported status.
                if 'unsupported' not in str(err).lower() and 'not supported' not in str(err).lower() and getattr(err, 'errno', None) not in (errno.ENOSYS, errno.EOPNOTSUPP):
                    raise
                client.rename(remote, backup)
                try:
                    client.rename(temp, remote)
                except Exception:
                    try:
                        client.rename(backup, remote)
                    except Exception:
                        raise ValueError('Could not restore '+remote+'; previous file is at '+backup) from None
                    raise
                client.remove(backup)
    finally:
        _remove_temp(client, temp)


def upload(root, workspace, name, expected_revision, progress=None):
    """Upload images and assets first, events.json last. No remote pruning."""
    def report(**update):
        if progress: progress(**update)
    if not LOCK.acquire(blocking=False):
        raise ValueError('Another SFTP operation is in progress.')
    try:
        report(phase="preparing")
        config = load(root)
        if not hmac.compare_digest(revision(config), expected_revision):
            raise ValueError('SFTP destination settings have changed. Reload before uploading.')
        folder, data = package(root, workspace, name)
        files = public_files(folder)
        uploaded, skipped = [], []
        report(phase="connecting", total=len(files))
        with connect(config) as (client, remote_root):
            image_dir = posixpath.join(remote_root, 'images')
            info = _lstat(client, image_dir)
            if info is None:
                client.mkdir(image_dir)
            elif not stat.S_ISDIR(info.st_mode):
                raise ValueError('Remote images path is not a regular directory.')
            for local, relative in files:
                remote = posixpath.join(remote_root, relative)
                report(phase="checking", current=relative)
                try:
                    existing = _lstat(client, remote)
                    if _same(client, local, remote, existing):
                        skipped.append(relative)
                        report(phase="checked", uploaded=len(uploaded), skipped=len(skipped), outcome="skipped", filename=relative)
                        continue
                    report(phase="uploading")
                    _replace(client, local, remote, existing, lambda phase: report(phase=phase))
                except Exception as err:
                    raise ValueError('Upload stopped at '+relative+' after '+str(len(uploaded))+' files were updated. Earlier files may already be live. '+safe_error(err, config)+' Retry the same package after fixing the issue.') from None
                uploaded.append(relative)
                report(phase="checked", uploaded=len(uploaded), skipped=len(skipped), outcome="uploaded", filename=relative)
        report(phase="finishing", current="")
        return dict(package=folder.name, workspace_id=data['workspace_id'], destination=remote_root,
                    uploaded=uploaded, skipped=skipped, completed_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds'))
    finally:
        LOCK.release()


def safe_error(err, config=None):
    """Never display arbitrary SSH exception text that might carry credentials."""
    if isinstance(err, ValueError):
        return str(err)
    name = type(err).__name__
    if name in ('AuthenticationException', 'BadAuthenticationType'):
        return 'SFTP authentication failed. Check the username, password and supported authentication method.'
    if isinstance(err, PermissionError):
        return 'Permission denied. Check the remote path and SFTP account permissions.'
    if isinstance(err, FileNotFoundError):
        return 'Remote path or file not found. Check the website directory.'
    if isinstance(err, (TimeoutError, socket.timeout)):
        return 'SFTP connection or transfer timed out.'
    return 'SFTP operation failed ('+name+'). Check the host, port, path, network and server permissions.'
