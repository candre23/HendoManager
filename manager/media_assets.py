"""Validated local thumbnail storage and legacy image references."""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata
from urllib.parse import urlsplit, unquote, quote
import uuid

from . import storage, configuration

VERSION = 8
MAX_IMAGE_DATA = 1_500_000
IMAGE_EXTENSIONS = {'.jpg','.jpeg','.png','.webp','.avif'}
DEFAULT_CONFIG = {'thumbnail_base_path': '/images/', 'thumbnail_size': 200, 'format': 'jpeg'}


def valid_filename(value: str, *, allow_empty: bool = True) -> str:
    """Return one plain filename. No slash, subdirectory, URL, control or drive path."""
    value = unicodedata.normalize('NFC', str(value or '').strip())
    if not value and allow_empty: return ''
    if not value or len(value) > 180 or value.startswith('.') or value.endswith(' '):
        raise ValueError('Thumbnail must be a filename (maximum 180 characters)')
    if any(ord(c) < 32 or ord(c) == 127 for c in value) or any(c in value for c in '\\/:<>|?*%"'):
        raise ValueError('Thumbnail must be a filename, not a URL or path')
    if Path(value).suffix.casefold() not in IMAGE_EXTENSIONS:
        raise ValueError('Thumbnail must be a .jpg, .jpeg, .png, .webp or .avif filename')
    return value


def legacy_image_filename(url,settings=None):
    """Only convert assets from the known HendoMusic web host media directory.

    External image URLs are deliberately left in legacy fields for later review.
    """
    try:
        parsed = urlsplit(str(url or '').strip())
        if parsed.scheme.lower() not in ('http','https') or not parsed.hostname: return ''
        host = parsed.hostname.casefold().removeprefix('www.')
        settings=configuration.defaults() if settings is None else settings
        if host not in {x.casefold().removeprefix('www.') for x in settings['legacy_image_hosts']}: return ''
        path = unquote(parsed.path)
        if not any(x.casefold() in path.lower() for x in settings['legacy_image_path_prefixes']): return ''
        return valid_filename(Path(path).name)
    except (ValueError,UnicodeError):
        return ''


def setup(root):
    root = Path(root).resolve(); path = root/'instance/db/hendomusic.sqlite3'
    if not path.is_file():raise FileNotFoundError(path)
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    backups = root/'instance/backups';backups.mkdir(parents=True,exist_ok=True)
    reports = root/'instance/reports';reports.mkdir(parents=True,exist_ok=True)
    before = backups/f'hendomusic_before_phase2h_{stamp}.sqlite3'
    after = backups/f'hendomusic_after_phase2h_{stamp}.sqlite3'
    with storage.open_database(path) as db:
        storage.integrity_check(db)
        storage.backup_database(db,before)
        applied = migrate(db,configuration.load(root))
        storage.integrity_check(db)
        storage.backup_database(db,after)
        result={'phase':'phase2h_metadata_images','schema_version':db.execute('PRAGMA user_version').fetchone()[0],
                'migration_applied':applied,'artist_thumbnails':db.execute("SELECT count(*) FROM artists WHERE image_filename!=''").fetchone()[0],
                'venue_thumbnails':db.execute("SELECT count(*) FROM venues WHERE image_filename!=''").fetchone()[0],
                'event_thumbnails':db.execute("SELECT count(*) FROM events WHERE artwork_filename!=''").fetchone()[0],
                'integrity':storage.integrity_check(db),'backup_before':str(before),'backup_after':str(after)}
    conf=root/'instance/config/site.json'
    conf.parent.mkdir(parents=True,exist_ok=True)
    if not conf.exists():conf.write_text(json.dumps(DEFAULT_CONFIG,indent=2)+'\n',encoding='utf8')
    (root/'instance/media/thumbnails').mkdir(parents=True,exist_ok=True)
    result['image_config']=str(conf)
    report=reports/f'phase2h_setup_{stamp}.json';report.write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    result['report_path']=str(report)
    return result


def migrate(db,settings=None):
    version=db.execute('PRAGMA user_version').fetchone()[0]
    if version in (VERSION,9,10,11,12,13):return False
    if version!=7:raise ValueError(f'Phase 2H requires schema 7, found {version}')
    if db.in_transaction:raise RuntimeError('Close any active transactions before migration')
    if db.execute('PRAGMA foreign_key_check').fetchall():raise RuntimeError('Existing foreign-key errors')
    with db:
        db.execute("ALTER TABLE artists ADD COLUMN image_filename TEXT NOT NULL DEFAULT ''")
        db.execute("ALTER TABLE venues ADD COLUMN image_filename TEXT NOT NULL DEFAULT ''")
        db.execute("ALTER TABLE events ADD COLUMN artwork_filename TEXT NOT NULL DEFAULT ''")
        db.execute('''CREATE TABLE managed_thumbnails (
          filename TEXT PRIMARY KEY,
          sha256 TEXT NOT NULL, bytes INTEGER NOT NULL,
          created_at_utc TEXT NOT NULL, origin TEXT NOT NULL DEFAULT 'browser_crop')''')
        db.execute('''CREATE TABLE workspace_artist_rejections (
          workspace_id INTEGER NOT NULL REFERENCES workspaces(id), name_key TEXT NOT NULL,
          artist_id TEXT NOT NULL REFERENCES artists(id), created_at_utc TEXT NOT NULL,
          PRIMARY KEY(workspace_id,name_key,artist_id))''')
        db.execute('''CREATE TABLE workspace_artist_match_batches (
          id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
          name_key TEXT NOT NULL, artist_id TEXT NOT NULL REFERENCES artists(id),
          actions_json TEXT NOT NULL, created_at_utc TEXT NOT NULL, undone_at_utc TEXT)''')
        for table,filename_col,legacy_col in (
            ('artists','image_filename','image_url'),('venues','image_filename','image_url'),
            ('events','artwork_filename','artwork_url')):
            for entity_id,url in db.execute(f'SELECT id,{legacy_col} FROM {table} WHERE {legacy_col} != \'\'').fetchall():
                filename=legacy_image_filename(url,settings)
                if filename:
                    db.execute(f'UPDATE {table} SET {filename_col}=? WHERE id=?',(filename,entity_id))
        db.execute('INSERT INTO schema_migrations(version,applied_at_utc,description) VALUES(?,?,?)',
                   (VERSION,storage.utc_now(),'File-based thumbnails, browser image editor and workspace artist match actions'))
        db.execute(f'PRAGMA user_version={VERSION}')
    storage.integrity_check(db)
    return True


def asset_path(root,filename):
    filename=valid_filename(filename,allow_empty=False)
    root=Path(root).resolve()
    directory = root / 'instance/media/thumbnails'
    path = directory / filename
    if path.is_file() and path.resolve().parent == directory.resolve():
        return path
    return None


def image_url(filename):
    return '/media/thumbnail/'+quote(valid_filename(filename,allow_empty=False),safe='')


def jpeg_dimensions(jpeg):
    """Extract SOF dimensions, rejecting non-JPEG and truncated/corrupt headers."""
    if len(jpeg)<100 or jpeg[:2]!=b'\xff\xd8' or jpeg[-2:]!=b'\xff\xd9':
        raise ValueError('Uploaded artwork is not a complete JPEG')
    pos=2
    while pos<len(jpeg)-4:
        if jpeg[pos]!=255:raise ValueError('Malformed JPEG marker')
        while pos<len(jpeg) and jpeg[pos]==255:pos+=1
        if pos>=len(jpeg):break
        marker=jpeg[pos];pos+=1
        if marker in (0xD8,0xD9,0x01) or 0xD0<=marker<=0xD7:continue
        if pos+2>len(jpeg):break
        seglen=int.from_bytes(jpeg[pos:pos+2],'big')
        if seglen<2 or pos+seglen>len(jpeg):break
        if marker in (0xC0,0xC1,0xC2,0xC3,0xC5,0xC6,0xC7,0xC9,0xCA,0xCB,0xCD,0xCE,0xCF):
            if seglen<7:break
            return (int.from_bytes(jpeg[pos+3:pos+5],'big'), int.from_bytes(jpeg[pos+5:pos+7],'big'))
        if marker==0xDA:break
        pos+=seglen
    raise ValueError('JPEG dimensions could not be verified')


def store_cropped_jpeg(root,payload,kind='image'):
    """Store browser-rendered 200x200 JPEG. Do not interpret arbitrary paths."""
    raw=str(payload or '')
    if not raw.startswith('data:image/jpeg;base64,'):raise ValueError('Artwork must be a cropped JPEG from the editor')
    encoded=raw[len('data:image/jpeg;base64,'):]
    if len(encoded)>MAX_IMAGE_DATA*4//3+8:raise ValueError('Image too large')
    try:binary=base64.b64decode(encoded,validate=True)
    except (binascii.Error,ValueError):raise ValueError('Invalid image data') from None
    if len(binary)>MAX_IMAGE_DATA:raise ValueError('Cropped image too large')
    width,height=jpeg_dimensions(binary)
    if (width,height)!=(200,200):raise ValueError('Cropped image must be exactly 200 x 200')
    kind=re.sub('[^a-z0-9]','',str(kind).casefold())[:12] or 'image'
    filename=f'hm_{kind}_{uuid.uuid4().hex[:16]}.jpg'
    dest=Path(root).resolve()/'instance/media/thumbnails'
    dest.mkdir(parents=True,exist_ok=True)
    temp=dest/(filename+'.tmp')
    try:
        with temp.open('xb') as out:
            out.write(binary);out.flush();os.fsync(out.fileno())
        os.replace(temp,dest/filename)
    finally:
        if temp.exists():temp.unlink()
    return {'filename':filename,'sha256':hashlib.sha256(binary).hexdigest(),'bytes':len(binary)}


def register_upload(db,uploaded):
    if uploaded:
        db.execute('INSERT OR IGNORE INTO managed_thumbnails(filename,sha256,bytes,created_at_utc) VALUES(?,?,?,?)',
                   (uploaded['filename'],uploaded['sha256'],uploaded['bytes'],storage.utc_now()))
