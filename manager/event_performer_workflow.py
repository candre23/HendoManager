"""Managed performer links, venue creation and reversible event corrections."""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import uuid
from pathlib import Path

from . import storage
from .event_extension import next_artist_review_action_id
from .canonical import normalize_name, name_for_matching
from .event_extension import validated_url
from .event_reconciliation import _require_event

VERSION = 6

SQL = [
'''CREATE TABLE artist_review_actions (
 id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
 event_id TEXT NOT NULL REFERENCES events(id), act_id TEXT NOT NULL REFERENCES event_acts(id),
 prior_artist_id TEXT, artist_id TEXT NOT NULL REFERENCES artists(id),
 prior_revision INTEGER NOT NULL, updated_revision INTEGER NOT NULL,
 inserted_alias_id INTEGER, previous_alias_id INTEGER, previous_alias_status TEXT,
 actor TEXT NOT NULL, created_at_utc TEXT NOT NULL, undone_at_utc TEXT)''',
'''CREATE TABLE event_time_actions (
 id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
 event_id TEXT NOT NULL REFERENCES events(id), old_start TEXT, old_end TEXT,
 new_start TEXT, new_end TEXT, prior_revision INTEGER NOT NULL, updated_revision INTEGER NOT NULL,
 actor TEXT NOT NULL, created_at_utc TEXT NOT NULL, undone_at_utc TEXT)''',
'''CREATE TABLE venue_creation_actions (
 id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
 event_id TEXT NOT NULL REFERENCES events(id), venue_id TEXT NOT NULL,
 prior_revision INTEGER NOT NULL, updated_revision INTEGER NOT NULL,
 actor TEXT NOT NULL, created_at_utc TEXT NOT NULL, undone_at_utc TEXT)''',
]


def migrate(db):
    """Rebuild venues to permit genuinely new records without fake legacy IDs.

    SQLite table rebuild uses a single transaction with foreign key checks before
    commit.  FK enforcement is temporarily disabled *only for this migration*.
    """
    v=db.execute('PRAGMA user_version').fetchone()[0]
    if v in (VERSION,7,8,9,10,11,12,13):return False
    if v!=5:raise ValueError(f'Phase 2F requires schema 5, found {v}')
    if db.in_transaction:raise RuntimeError('Migration requires no active transaction')
    storage.integrity_check(db)
    if db.execute('PRAGMA foreign_key_check').fetchall():raise RuntimeError('Existing foreign key violations')
    db.execute('PRAGMA foreign_keys=OFF')
    if db.execute('PRAGMA foreign_keys').fetchone()[0]!=0:
        raise RuntimeError('Cannot pause foreign key enforcement for migration')
    try:
        db.execute('BEGIN IMMEDIATE')
        db.execute('''CREATE TABLE venues_phase2f (
          id TEXT PRIMARY KEY,
          legacy_row_id INTEGER UNIQUE REFERENCES legacy_csv_rows(id) ON DELETE RESTRICT,
          source_name TEXT NOT NULL, display_name TEXT NOT NULL,
          website_url TEXT NOT NULL DEFAULT '', maps_url TEXT NOT NULL DEFAULT '',
          town TEXT NOT NULL DEFAULT '', image_url TEXT NOT NULL DEFAULT '',
          research_status TEXT NOT NULL DEFAULT 'unreviewed' CHECK(research_status IN
          ('unreviewed','confirmed','no_reliable_information_found','not_applicable','intentionally_skipped')),
          created_at_utc TEXT NOT NULL)''')
        db.execute('''INSERT INTO venues_phase2f
          (id,legacy_row_id,source_name,display_name,website_url,maps_url,town,image_url,research_status,created_at_utc)
          SELECT id,legacy_row_id,source_name,display_name,website_url,maps_url,town,image_url,research_status,created_at_utc FROM venues''')
        db.execute('DROP TABLE venues')
        db.execute('ALTER TABLE venues_phase2f RENAME TO venues')
        db.execute('CREATE INDEX idx_venues_source ON venues(source_name COLLATE NOCASE)')
        for sql in SQL:db.execute(sql)
        failures=db.execute('PRAGMA foreign_key_check').fetchall()
        if failures:raise RuntimeError(f'Foreign key violations after table rebuild: {failures[:3]}')
        db.execute('INSERT INTO schema_migrations(version,applied_at_utc,description) VALUES(?,?,?)',
                   (VERSION,storage.utc_now(),'Native venue creation, performer matching, AM/PM correction and undo'))
        db.execute('PRAGMA user_version=6')
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.execute('PRAGMA foreign_keys=ON')
    if db.execute('PRAGMA foreign_keys').fetchone()[0]!=1:raise RuntimeError('Cannot reenable foreign keys')
    storage.integrity_check(db)
    return True


def setup(root):
    root=Path(root).resolve()
    database=root/'instance/db/hendomusic.sqlite3'
    if not database.is_file():raise FileNotFoundError(database)
    backup=root/'instance/backups'; backup.mkdir(parents=True,exist_ok=True)
    reports=root/'instance/reports'; reports.mkdir(parents=True,exist_ok=True)
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    with storage.open_database(database) as db:
        before=backup/f'hendomusic_before_phase2f_{stamp}.sqlite3'
        after=backup/f'hendomusic_after_phase2f_{stamp}.sqlite3'
        storage.integrity_check(db)
        storage.backup_database(db,before)
        changed=migrate(db)
        storage.backup_database(db,after)
        result={'phase':'phase2f_review_shortcuts','schema_version':db.execute('PRAGMA user_version').fetchone()[0],
                'migration_applied':changed, 'venues':db.execute('SELECT count(*) FROM venues').fetchone()[0],
                'artists':db.execute('SELECT count(*) FROM artists').fetchone()[0],
                'events':db.execute('SELECT count(*) FROM events').fetchone()[0],
                'foreign_key_violations':len(db.execute('PRAGMA foreign_key_check').fetchall()),
                'integrity':storage.integrity_check(db),'backup_before':str(before),'backup_after':str(after)}
    report=reports/f'phase2f_setup_{stamp}.json'
    report.write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    result['report_path']=str(report)
    return result


def _text(value,label,limit,required=True):
    value=str(value or '').strip()
    if (required and not value) or len(value)>limit or '\x00' in value:
        raise ValueError(f'{label} must be {"1 to " if required else "at most "}{limit} characters')
    return value


def _event(db,wid,eid):
    return _require_event(db,wid,eid)


def create_venue(db,wid,eid,display_name,town='',website='',maps='',image='',actor='local_user'):
    display_name=_text(display_name,'Venue name',200)
    town=_text(town,'Town',100,False)
    website=validated_url(website,'Venue website')
    maps=validated_url(maps,'Map link')
    image=validated_url(image,'Venue image')
    with db:
        ev=_event(db,wid,eid)
        if ev['venue_id']:raise ValueError('This event already has a catalog venue. Match or edit it instead.')
        raw=_text(ev['venue_name'],'Advertised venue',200)
        # Do not permit trivial duplicates of catalog names, even with new capitalization.
        key=normalize_name(display_name)
        advertised_key=normalize_name(raw)
        for vid,source,display in db.execute('SELECT id,source_name,display_name FROM venues'):
            existing_keys={normalize_name(source),normalize_name(display)}
            if key in existing_keys or advertised_key in existing_keys:
                raise ValueError('A venue with this name already exists. Use Match venue instead.')
        if db.execute('''SELECT 1 FROM venue_aliases
            WHERE normalized_text IN (?,?) AND review_status='confirmed' LIMIT 1''',
            (key,advertised_key)).fetchone():
            raise ValueError('This name is already a confirmed venue alias. Use Match venue instead.')
        vid=str(uuid.uuid4());now=storage.utc_now()
        db.execute('''INSERT INTO venues (id,legacy_row_id,source_name,display_name,website_url,maps_url,town,image_url,research_status,created_at_utc)
                      VALUES (?,NULL,?,?,?,?,?,?,?,?)''',
                   (vid,raw,display_name,website,maps,town,image,'confirmed',now))
        for alias in dict.fromkeys((raw,display_name)):
            norm=normalize_name(alias)
            if not norm:continue
            db.execute('INSERT OR IGNORE INTO venue_aliases(venue_id,alias_text,normalized_text,review_status,origin) VALUES(?,?,?,?,?)',
                       (vid,alias,norm,'confirmed','manager_created'))
        row=db.execute('UPDATE events SET venue_id=?,revision=revision+1,updated_at_utc=? WHERE id=? AND revision=?',
                       (vid,now,eid,ev['revision']))
        if row.rowcount!=1:raise ValueError('Event changed; reload and retry')
        db.execute('UPDATE observation_resolutions SET venue_id=? WHERE event_id=?',(vid,eid))
        aid=db.execute('''INSERT INTO venue_creation_actions
           (workspace_id,event_id,venue_id,prior_revision,updated_revision,actor,created_at_utc)
           VALUES(?,?,?,?,?,?,?)''',(wid,eid,vid,ev['revision'],ev['revision']+1,actor,now)).lastrowid
    return {'venue_id':vid,'action_id':aid}


def undo_create_venue(db,action_id):
    with db:
        row=db.execute('SELECT event_id,venue_id,updated_revision,undone_at_utc FROM venue_creation_actions WHERE id=?',(action_id,)).fetchone()
        if not row:raise ValueError('Venue creation action not found')
        eid,vid,rev,undone=row
        if undone:raise ValueError('Already undone')
        current=db.execute('SELECT venue_id,revision FROM events WHERE id=?',(eid,)).fetchone()
        if current!=(vid,rev):raise ValueError('Venue was edited; cannot safely undo')
        if db.execute('SELECT COUNT(*) FROM events WHERE venue_id=?',(vid,)).fetchone()[0]!=1:
            raise ValueError('Venue is used by other events. Redirect it using Match venue instead.')
        if db.execute('SELECT 1 FROM venue_review_actions WHERE canonical_venue_id=? AND undone_at_utc IS NULL',(vid,)).fetchone():
            raise ValueError('A later venue match depends on this venue')
        db.execute('UPDATE events SET venue_id=NULL,revision=revision+1,updated_at_utc=? WHERE id=?',(storage.utc_now(),eid))
        db.execute('UPDATE observation_resolutions SET venue_id=NULL WHERE event_id=?',(eid,))
        db.execute('DELETE FROM venue_aliases WHERE venue_id=?',(vid,))
        db.execute('DELETE FROM venues WHERE id=?',(vid,))
        db.execute('UPDATE venue_creation_actions SET undone_at_utc=? WHERE id=?',(storage.utc_now(),action_id))
    return {'action_id':action_id,'event_id':eid}


def link_artist(db,wid,eid,act_id,artist_id,actor='local_user',*,remember_alias=True):
    from .finalize_legacy import redirects,resolve
    mapping=redirects(db,'artist');artist_id=resolve(mapping,artist_id)
    with db:
        ev=_event(db,wid,eid)
        row=db.execute('SELECT advertised_name,artist_id FROM event_acts WHERE id=? AND event_id=?',(act_id,eid)).fetchone()
        if not row:raise ValueError('Selected performer is no longer on this event')
        advertised,prior=row
        if prior==artist_id:return {'changed':False,'event_id':eid}
        artist=db.execute('SELECT original_name FROM artists WHERE id=?',(artist_id,)).fetchone()
        if not artist:raise ValueError('Selected artist no longer exists')
        if not advertised.strip():raise ValueError('Performer name is empty')
        key=normalize_name(advertised)
        if not key:raise ValueError('Invalid performer name')
        verified=db.execute("SELECT artist_id FROM artist_aliases WHERE normalized_text=? AND review_status='confirmed'",(key,)).fetchall()
        if remember_alias and any(resolve(mapping,a[0])!=resolve(mapping,artist_id) for a in verified):
            raise ValueError('This performer name is already confirmed for another artist. Resolve that identity first.')
        alias=db.execute('SELECT id,review_status FROM artist_aliases WHERE artist_id=? AND normalized_text=?',(artist_id,key)).fetchone() if remember_alias else None
        prior_status=alias[1] if alias else None
        inserted=None
        if alias:
            db.execute("UPDATE artist_aliases SET review_status='confirmed' WHERE id=?",(alias[0],))
        elif remember_alias:
            inserted=db.execute('''INSERT INTO artist_aliases(artist_id,alias_text,normalized_text,review_status,origin)
              VALUES(?,?,?,?,?)''',(artist_id,advertised,key,'confirmed','manager_review')).lastrowid
        now=storage.utc_now()
        db.execute('UPDATE event_acts SET artist_id=? WHERE id=?',(artist_id,act_id))
        result=db.execute('UPDATE events SET revision=revision+1,updated_at_utc=? WHERE id=? AND revision=?',
                          (now,eid,ev['revision']))
        if result.rowcount!=1:raise ValueError('Event changed; reload and retry')
        action=db.execute('''INSERT INTO artist_review_actions(id,workspace_id,event_id,act_id,prior_artist_id,artist_id,
             prior_revision,updated_revision,inserted_alias_id,previous_alias_id,previous_alias_status,actor,created_at_utc)
             VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',(next_artist_review_action_id(db),wid,eid,act_id,prior,artist_id,ev['revision'],ev['revision']+1,
                  inserted,alias[0] if alias else None,prior_status,actor if remember_alias else actor+':without_alias',now)).lastrowid
    return {'changed':True,'action_id':action,'event_id':eid,'artist_id':artist_id}


def undo_artist(db,action_id):
    with db:
        row=db.execute('''SELECT event_id,act_id,prior_artist_id,artist_id,updated_revision,
             inserted_alias_id,previous_alias_id,previous_alias_status,undone_at_utc
             FROM artist_review_actions WHERE id=?''',(action_id,)).fetchone()
        if not row:raise ValueError('Artist match action not found')
        eid,act,prior,artist,rev,inserted,existing,priorstatus,undone=row
        if undone:raise ValueError('Already undone')
        current=db.execute('SELECT revision FROM events WHERE id=?',(eid,)).fetchone()
        linked=db.execute('SELECT artist_id FROM event_acts WHERE id=? AND event_id=?',(act,eid)).fetchone()
        if not current or current[0]!=rev or not linked or linked[0]!=artist:
            raise ValueError('Event or performer was edited after matching; cannot safely undo')
        db.execute('UPDATE event_acts SET artist_id=? WHERE id=?',(prior,act))
        db.execute('UPDATE events SET revision=revision+1,updated_at_utc=? WHERE id=?',(storage.utc_now(),eid))
        if inserted:db.execute('DELETE FROM artist_aliases WHERE id=?',(inserted,))
        elif existing:db.execute('UPDATE artist_aliases SET review_status=? WHERE id=?',(priorstatus,existing))
        db.execute('UPDATE artist_review_actions SET undone_at_utc=? WHERE id=?',(storage.utc_now(),action_id))
    return {'action_id':action_id,'event_id':eid}


def preview_daypart(start,end):
    if not start or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',start):
        raise ValueError('This event has no valid start time')
    hour=int(start[:2]);minute=int(start[3:])
    if hour<20:raise ValueError('Automatic daytime correction is only available for a night-time start (8 PM or later)')
    start_m=hour*60+minute
    new_start=(start_m+720)%1440
    new_end=None
    if end:
        if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',end):raise ValueError('Invalid end time')
        hh,mm=map(int,end.split(':'));end_m=hh*60+mm
        duration=(end_m-start_m)%1440
        if not 0<duration<=600:
            raise ValueError('Unclear event duration; adjust the times in the event editor instead')
        new_end=(new_start+duration)%1440
    return (f'{new_start//60:02d}:{new_start%60:02d}',
            f'{new_end//60:02d}:{new_end%60:02d}' if new_end is not None else None)


def fix_daypart(db,wid,eid,expected_revision,actor='local_user'):
    with db:
        ev=_event(db,wid,eid)
        if ev['revision']!=expected_revision:raise ValueError('Event changed since the page loaded; refresh first')
        times=db.execute('SELECT start_time,end_time FROM events WHERE id=?',(eid,)).fetchone()
        new_start,new_end=preview_daypart(*times)
        now=storage.utc_now()
        result=db.execute('UPDATE events SET start_time=?,end_time=?,revision=revision+1,updated_at_utc=? WHERE id=? AND revision=?',
                          (new_start,new_end,now,eid,expected_revision))
        if result.rowcount!=1:raise ValueError('Concurrent event edit; refresh first')
        action=db.execute('''INSERT INTO event_time_actions(workspace_id,event_id,old_start,old_end,new_start,new_end,
                       prior_revision,updated_revision,actor,created_at_utc)
                       VALUES(?,?,?,?,?,?,?,?,?,?)''',
                       (wid,eid,*times,new_start,new_end,expected_revision,expected_revision+1,actor,now)).lastrowid
    return {'event_id':eid,'new_start':new_start,'new_end':new_end,'action_id':action}


def undo_time(db,action_id):
    with db:
        row=db.execute('SELECT event_id,old_start,old_end,new_start,new_end,updated_revision,undone_at_utc FROM event_time_actions WHERE id=?',(action_id,)).fetchone()
        if not row:raise ValueError('Time correction not found')
        eid,old_start,old_end,new_start,new_end,rev,undone=row
        if undone:raise ValueError('Already undone')
        current=db.execute('SELECT start_time,end_time,revision FROM events WHERE id=?',(eid,)).fetchone()
        if current!=(new_start,new_end,rev):raise ValueError('Event changed since correction; cannot safely undo')
        db.execute('UPDATE events SET start_time=?,end_time=?,revision=revision+1,updated_at_utc=? WHERE id=?',
                   (old_start,old_end,storage.utc_now(),eid))
        db.execute('UPDATE event_time_actions SET undone_at_utc=? WHERE id=?',(storage.utc_now(),action_id))
    return {'action_id':action_id,'event_id':eid}
