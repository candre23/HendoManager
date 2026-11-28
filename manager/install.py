"""Initialize a new Manager installation without legacy source files."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import json
import os
from pathlib import Path
import secrets

from . import (
    storage, canonical_schema, event_extension, workspace_event_schema,
    event_reconciliation, event_performer_workflow, catalog_metadata,
    media_assets, legacy_lineup_retirement, artist_review_workflow,
    performer_triage, agent_api, configuration,
)

DB_RELATIVE = Path('instance/db/hendomusic.sqlite3')


def ensure_layout(root):
    for directory in ('instance/config', 'instance/secrets', 'instance/media/thumbnails',
                      'instance/media/announcements', 'instance/reports', 'instance/backups',
                      'instance/publications', 'incoming'):
        path = root / directory
        path.mkdir(parents=True, exist_ok=True)
        if os.name == 'posix' and directory == 'instance/secrets':
            if path.is_symlink():
                raise ValueError('Secrets directory may not be a symbolic link.')
            path.chmod(0o700)
    configfile = root / 'instance/config/manager.json'
    if not configfile.exists():
        content = (Path(__file__).resolve().parent.parent / 'examples/manager.json').read_text(encoding='utf-8')
        descriptor = os.open(configfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as file:
            file.write(content)
    token = agent_api._token_file(root)
    if not token.exists():
        descriptor = os.open(token, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w', encoding='ascii') as file:
            file.write(secrets.token_urlsafe(48) + '\n')
    if os.name == 'posix':
        token.chmod(0o600)
    return configfile, token


def initialize(root: Path) -> dict:
    """Create a fully migrated empty database; never overwrite existing records."""
    root = Path(root).resolve()
    dbpath = root / DB_RELATIVE
    dbpath.parent.mkdir(parents=True, exist_ok=True)
    lock = dbpath.parent / '.initializing.lock'
    try:
        handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise RuntimeError('Another installation may be running. Check the initialization lock before retrying.') from None
    os.close(handle)
    temporary = dbpath.parent / ('.new-' + secrets.token_hex(12) + '.sqlite3')
    try:
        if dbpath.exists():
            with contextlib.closing(storage.open_database(dbpath)) as db:
                version = db.execute('PRAGMA user_version').fetchone()[0]
                if version != agent_api.VERSION:
                    raise RuntimeError(f'Existing database uses schema {version}; use the supported migration procedure instead of fresh initialization.')
                storage.integrity_check(db)
            configfile, token = ensure_layout(root)
            return {'status': 'already_initialized', 'schema_version': version, 'database': str(dbpath), 'config': str(configfile), 'agent_token': str(token)}

        with contextlib.closing(storage.open_database(temporary)) as db:
            storage.initialize_schema(db)
            migrations = (
                canonical_schema.apply_migration,
                event_extension.migrate,
                workspace_event_schema.migrate,
                event_reconciliation.migrate,
                event_performer_workflow.migrate,
                catalog_metadata.migrate,
                lambda database: media_assets.migrate(database, configuration.load(root)),
                legacy_lineup_retirement.migrate,
                artist_review_workflow.migrate,
                performer_triage.migrate,
                agent_api.migrate,
            )
            for migrate in migrations:
                migrate(db)
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version != agent_api.VERSION:
                raise RuntimeError(f'Incomplete database setup: schema {version}')
            storage.integrity_check(db)
            if db.execute('PRAGMA foreign_key_check').fetchall():
                raise RuntimeError('Fresh database has foreign-key errors')
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')

        # A hard link creates the destination exclusively, without replacing another process's database.
        os.link(temporary, dbpath)
        temporary.unlink()
        configfile, token = ensure_layout(root)
        marker = root / 'instance/reports/legacy-identity-finalized.json'
        if not marker.exists():
            marker.write_text(json.dumps({'mode': 'fresh_install',
                'completed_at': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}) + '\n',
                encoding='utf-8')
        return {'status': 'initialized', 'schema_version': version, 'database': str(dbpath),
                'config': str(configfile), 'agent_token': str(token)}
    finally:
        temporary.unlink(missing_ok=True)
        for extension in ('-wal', '-shm'):
            Path(str(temporary) + extension).unlink(missing_ok=True)
        lock.unlink(missing_ok=True)
