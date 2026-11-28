"""Reversible retirement of obsolete legacy lineup records."""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3

from . import storage

VERSION = 9
STATUS_ACTIVE = 'active'
STATUS_RETIRED = 'legacy_lineup'
DISCARD_REASON = 'discarded obsolete legacy event/lineup from active catalog'


def migrate(db: sqlite3.Connection) -> bool:
    version=db.execute('PRAGMA user_version').fetchone()[0]
    if version in (VERSION,10,11,12,13): return False
    if version!=8: raise ValueError(f'Phase 2I requires schema 8, found {version}')
    if db.in_transaction: raise RuntimeError('Migration requires no pending transaction')
    storage.integrity_check(db)
    with db:
        db.execute("ALTER TABLE artists ADD COLUMN catalog_status TEXT NOT NULL DEFAULT 'active' CHECK (catalog_status IN ('active','legacy_lineup'))")
        db.execute('CREATE INDEX idx_artist_catalog_status ON artists(catalog_status)')
        db.execute('''CREATE TABLE legacy_artist_catalog_actions (
          id INTEGER PRIMARY KEY, artist_id TEXT NOT NULL REFERENCES artists(id) ON DELETE RESTRICT,
          action TEXT NOT NULL CHECK(action IN ('retire','restore')),
          old_status TEXT NOT NULL, new_status TEXT NOT NULL,
          reason TEXT NOT NULL DEFAULT '', actor TEXT NOT NULL,
          created_at_utc TEXT NOT NULL)''')
        db.execute('INSERT INTO schema_migrations(version,applied_at_utc,description) VALUES (?,?,?)',
                   (VERSION,storage.utc_now(),'Reversible legacy lineup retirement, filtering from artist suggestions'))
        db.execute('PRAGMA user_version=9')
    storage.integrity_check(db)
    return True


def setup(project_root):
    root=Path(project_root).resolve(); dbpath=root/'instance/db/hendomusic.sqlite3'
    if not dbpath.is_file(): raise FileNotFoundError(dbpath)
    backupdir=root/'instance/backups'; backupdir.mkdir(parents=True,exist_ok=True)
    reports=root/'instance/reports'; reports.mkdir(parents=True,exist_ok=True)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    with storage.open_database(dbpath) as db:
        storage.integrity_check(db)
        before=backupdir/f'hendomusic_before_phase2i_{stamp}.sqlite3';storage.backup_database(db,before)
        applied=migrate(db)
        after=backupdir/f'hendomusic_after_phase2i_{stamp}.sqlite3';storage.backup_database(db,after)
        result={'phase':'phase2i_legacy_lineups','schema_version':db.execute('PRAGMA user_version').fetchone()[0],
                'migration_applied':applied,'retired_legacy_rows':db.execute("SELECT count(*) FROM artists WHERE catalog_status='legacy_lineup'").fetchone()[0],
                'database_integrity':storage.integrity_check(db),'backup_before':str(before),'backup_after':str(after)}
    path=reports/f'phase2i_setup_{stamp}.json';path.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    return {**result,'report_path':str(path)}


def _set_catalog_status(db,artist_id,expected,new,reason,actor):
    if db.execute('PRAGMA user_version').fetchone()[0]<9: raise ValueError('Run Phase 2I setup first')
    artist=db.execute('SELECT legacy_row_id,original_name,catalog_status FROM artists WHERE id=?',(artist_id,)).fetchone()
    if not artist: raise ValueError('Artist record no longer exists')
    if artist[0] is None: raise ValueError('Only imported legacy CSV artist entries can be retired this way')
    if artist[2]!=expected: raise ValueError('Record status changed; reload the page')
    stamp=storage.utc_now()
    with db:
        updated=db.execute('UPDATE artists SET catalog_status=? WHERE id=? AND catalog_status=?',(new,artist_id,expected))
        if updated.rowcount!=1: raise ValueError('Record changed concurrently')
        action=db.execute('''INSERT INTO legacy_artist_catalog_actions
            (artist_id,action,old_status,new_status,reason,actor,created_at_utc)
            VALUES(?,?,?,?,?,?,?)''',(artist_id,'retire' if new==STATUS_RETIRED else 'restore',expected,new,reason,actor,stamp)).lastrowid
    refs=db.execute('SELECT count(*) FROM event_acts WHERE artist_id=?',(artist_id,)).fetchone()[0]
    return {'artist_id':artist_id,'name':artist[1],'status':new,'historical_event_act_references':refs,'action_id':action}


def retire(db,artist_id,actor='local_user'):
    return _set_catalog_status(db,artist_id,STATUS_ACTIVE,STATUS_RETIRED,
                               'legacy combined-bill or event title, not one performer',actor)


def restore(db,artist_id,actor='local_user'):
    return _set_catalog_status(db,artist_id,STATUS_RETIRED,STATUS_ACTIVE,'restore to artist matching',actor)


def retired_list(db,limit=500,search=""):
    return db.execute('''SELECT a.id,a.original_name,a.website_url,a.legacy_row_id,
        (SELECT count(*) FROM event_acts ea WHERE ea.artist_id=a.id) AS used_count
        FROM artists a WHERE a.catalog_status='legacy_lineup' AND instr(lower(a.original_name),lower(?))>0
        ORDER BY a.original_name COLLATE NOCASE LIMIT ?''',(search,limit)).fetchall()


def discard_blocker(db, artist_id, today=None):
    """A catalog discard is not permission to change a live event or other artist."""
    row = db.execute('SELECT legacy_row_id,catalog_status FROM artists WHERE id=?',(artist_id,)).fetchone()
    if not row or row[0] is None or row[1] != STATUS_ACTIVE:
        return 'Only active imported CSV entries can be discarded.'
    day = (today or date.today()).isoformat()
    if db.execute('''SELECT 1 FROM event_acts ea JOIN events e ON e.id=ea.event_id
                     WHERE ea.artist_id=? AND e.event_date>=? LIMIT 1''',(artist_id,day)).fetchone():
        return 'Linked to an event today or later. Re-match that event before discarding.'
    if db.execute('''SELECT 1 FROM artist_identity_redirects r JOIN artists a ON a.id=r.source_artist_id
                     WHERE r.canonical_artist_id=? AND a.catalog_status='active' LIMIT 1''',(artist_id,)).fetchone():
        return 'Other active artist records redirect here. Resolve those identities first.'
    return ''


def discard(db, artist_id, suggestion_id, actor='local_user'):
    """One-click, reversible removal of exactly one side of a legacy proposal.

    Keep source evidence, historical event references and shared artwork. Do
    not create aliases, split lineups, or copy metadata into the other artist.
    """
    if db.in_transaction:
        raise ValueError('Finish the pending transaction before discarding')
    with db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute("SELECT 1 FROM match_suggestions WHERE id=? AND entity_type='artist' AND (left_id=? OR right_id=?)",(suggestion_id,artist_id,artist_id)).fetchone():
            raise ValueError('Selected entry is not part of this artist proposal; reload.')
        blocker = discard_blocker(db,artist_id)
        if blocker:
            raise ValueError(blocker)
        return _set_catalog_status(db,artist_id,STATUS_ACTIVE,STATUS_RETIRED,DISCARD_REASON,actor)
