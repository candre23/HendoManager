"""Safe, atomic, host-independent site settings and announcement flyer storage.

The static publisher reads this file; the public site never sees Manager paths.
No SQLite schema changes required. Settings are data, not executable markup.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit

MAX_BODY = 1800
FILE_RE = re.compile(r'^announcement_[0-9a-f]{20}\.jpg$')
EMPTY = {'announcement': {'enabled': False, 'text': '', 'url': '', 'image_filename': ''}}


def _settings_file(root):
    return Path(root) / 'instance' / 'site_settings.json'


def safe_http_url(value):
    value = str(value or '').strip()
    if not value:
        return ''
    try:
        parts = urlsplit(value)
        if parts.scheme not in ('https', 'http') or not parts.netloc or parts.username or parts.password:
            raise ValueError('Announcement link must be an http(s) website')
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError('Invalid control character in announcement link')
    except (ValueError, UnicodeError) as err:
        raise ValueError('Announcement link must be a valid http(s) URL') from err
    return value


def load(root):
    location = _settings_file(root)
    if not location.exists():
        return json.loads(json.dumps(EMPTY))
    data = json.loads(location.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('Site settings file is invalid')
    item = data.get('announcement', {})
    if not isinstance(item, dict):
        raise ValueError('Site announcement settings are invalid')
    text = str(item.get('text') or '')[:MAX_BODY]
    image = str(item.get('image_filename') or '')
    if image and not FILE_RE.fullmatch(image):
        image = ''
    return {'announcement': {'enabled': bool(item.get('enabled')), 'text': text,
            'url': safe_http_url(item.get('url')), 'image_filename': image}}


def _atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name('.' + path.name + '.' + secrets.token_hex(8) + '.tmp')
    try:
        with tmp.open('xb') as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def image_path(root, filename):
    if not FILE_RE.fullmatch(str(filename or '')):
        return None
    location = Path(root) / 'instance' / 'media' / 'announcements' / filename
    return location if location.is_file() else None


def store_flyer(root, data_url):
    if not data_url.startswith('data:image/jpeg;base64,'):
        raise ValueError('Please choose a valid image file')
    encoded = data_url.split(',', 1)[1]
    if len(encoded) > 2_800_000:
        raise ValueError('The announcement image is too large (maximum 2 MB JPEG)')
    try:
        data = base64.b64decode(encoded, validate=True)
    except binascii.Error as err:
        raise ValueError('The image upload is not valid base64 data') from err
    if len(data) < 100 or len(data) > 2_000_000 or not data.startswith(b'\xff\xd8\xff') or not data.endswith(b'\xff\xd9'):
        raise ValueError('Invalid or oversized JPEG image')
    filename = 'announcement_' + hashlib.sha256(data).hexdigest()[:20] + '.jpg'
    dest = Path(root) / 'instance' / 'media' / 'announcements' / filename
    if not dest.exists():
        _atomic_write(dest, data)
    return filename


def save(root, *, enabled, text, url, image_data='', remove_image=False):
    text = str(text or '').replace('\r\n', '\n').strip()
    if len(text) > MAX_BODY:
        raise ValueError(f'Announcement message cannot exceed {MAX_BODY} characters')
    url = safe_http_url(url)
    previous = load(root)['announcement']
    image = '' if remove_image else previous['image_filename']
    if image_data:
        image = store_flyer(root, image_data)
    if enabled and not (text or image):
        raise ValueError('Enter announcement text or upload a flyer before enabling it')
    item = {'announcement': {'enabled': bool(enabled), 'text': text,
                             'url': url, 'image_filename': image}}
    target = _settings_file(root)
    _atomic_write(target, (json.dumps(item, indent=2, ensure_ascii=False) + '\n').encode('utf-8'))
    return item
