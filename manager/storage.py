"""The single authorized SQLite access layer for the Manager core.

Phase 1 stores *versions* of legacy sources and parsed staging rows.
Canonical identities will be added by later managed migrations.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1
SCHEMA_SQL = '''
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at_utc TEXT NOT NULL,
    description TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS import_batches (
    id INTEGER PRIMARY KEY,
    created_at_utc TEXT NOT NULL,
    source_root TEXT NOT NULL,
    file_count INTEGER NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    archive_path TEXT NOT NULL,
    result_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS legacy_sources (
    id INTEGER PRIMARY KEY,
    relative_path TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('csv', 'text')),
    content_sha256 TEXT NOT NULL,
    content_bytes BLOB NOT NULL,
    encoding TEXT,
    imported_at_utc TEXT NOT NULL,
    UNIQUE (relative_path, content_sha256)
);
CREATE TABLE IF NOT EXISTS legacy_csv_rows (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES legacy_sources(id) ON DELETE RESTRICT,
    row_ordinal INTEGER NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    fields_json TEXT NOT NULL,
    is_header INTEGER NOT NULL DEFAULT 0 CHECK(is_header IN (0,1)),
    repeated_header INTEGER NOT NULL DEFAULT 0 CHECK(repeated_header IN (0,1)),
    UNIQUE(source_id, row_ordinal)
);
CREATE INDEX IF NOT EXISTS idx_legacy_csv_rows_source ON legacy_csv_rows(source_id);
CREATE TABLE IF NOT EXISTS legacy_media_files (
    id INTEGER PRIMARY KEY,
    relative_path TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    file_bytes INTEGER NOT NULL,
    extension TEXT NOT NULL,
    indexed_at_utc TEXT NOT NULL,
    UNIQUE(relative_path, content_sha256)
);
CREATE TABLE IF NOT EXISTS batch_files (
    batch_id INTEGER NOT NULL REFERENCES import_batches(id) ON DELETE RESTRICT,
    relative_path TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY(batch_id, relative_path)
);
'''

def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')


def open_database(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=30)
    db.execute('PRAGMA foreign_keys=ON')
    mode = db.execute('PRAGMA journal_mode=WAL').fetchone()[0]
    if mode.lower() != 'wal':
        raise RuntimeError('Database cannot enter WAL mode')
    db.execute('PRAGMA synchronous=FULL')
    db.execute('PRAGMA busy_timeout=30000')
    return db


def initialize_schema(db: sqlite3.Connection) -> None:
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if version > 13:
        raise RuntimeError(f'Database schema {version} is newer than this Manager (supports up to 13).')
    if version < SCHEMA_VERSION:
        with db:
            db.executescript(SCHEMA_SQL)
            db.execute('INSERT OR IGNORE INTO schema_migrations(version,applied_at_utc,description) VALUES (?,?,?)',
                       (1, utc_now(), 'Lossless legacy staging, source snapshots, media index'))
            db.execute(f'PRAGMA user_version={SCHEMA_VERSION}')


def integrity_check(db: sqlite3.Connection) -> str:
    result = db.execute('PRAGMA integrity_check').fetchone()[0]
    if result != 'ok':
        raise RuntimeError(f'SQLite integrity check failed: {result}')
    return result


def insert_source(db: sqlite3.Connection, rel: str, kind: str, raw: bytes, sha: str, encoding: str | None) -> tuple[int, bool]:
    row = db.execute('SELECT id FROM legacy_sources WHERE relative_path=? AND content_sha256=?', (rel, sha)).fetchone()
    if row: return int(row[0]), False
    cur = db.execute('INSERT INTO legacy_sources(relative_path,kind,content_sha256,content_bytes,encoding,imported_at_utc) VALUES (?,?,?,?,?,?)',
                     (rel,kind,sha,raw,encoding,utc_now()))
    return int(cur.lastrowid), True


def insert_csv_rows(db: sqlite3.Connection, source_id: int, rows: list[tuple[int,int,int,str,int,int]]) -> None:
    db.executemany('''INSERT INTO legacy_csv_rows(source_id,row_ordinal,start_line,end_line,fields_json,is_header,repeated_header)
                      VALUES (?,?,?,?,?,?,?)''', [(source_id,*r) for r in rows])


def insert_media(db: sqlite3.Connection, rel: str, sha: str, nbytes: int, ext: str) -> bool:
    cur=db.execute('INSERT OR IGNORE INTO legacy_media_files(relative_path,content_sha256,file_bytes,extension,indexed_at_utc) VALUES (?,?,?,?,?)',
                   (rel,sha,nbytes,ext,utc_now()))
    return cur.rowcount > 0


def insert_batch(db: sqlite3.Connection, root: Path, count: int, manifest_sha: str, archive_path: Path, result_json: str, files: list[tuple[str,str,str]]) -> int:
    cur=db.execute('INSERT INTO import_batches(created_at_utc,source_root,file_count,manifest_sha256,archive_path,result_json) VALUES(?,?,?,?,?,?)',
                   (utc_now(),str(root),count,manifest_sha,str(archive_path),result_json))
    batch=int(cur.lastrowid)
    db.executemany('INSERT INTO batch_files(batch_id,relative_path,content_sha256,kind) VALUES(?,?,?,?)',
                   [(batch,*row) for row in files])
    return batch


def backup_database(db: sqlite3.Connection, path: Path) -> None:
    path.parent.mkdir(parents=True,exist_ok=True)
    with contextlib.closing(sqlite3.connect(str(path))) as target:
        db.backup(target)
        if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('Database backup integrity check failed')
    if path.parent.name == 'backups' and path.parent.parent.name == 'instance' and path.name.startswith('hendomusic_'):
        try:
            from . import backup_retention
            backup_retention.cleanup(path.parent.parent.parent, local_pairs=False)
        except (OSError, ValueError) as error:
            print('Backup retention warning:', error)
