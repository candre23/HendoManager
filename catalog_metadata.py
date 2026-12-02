"""Catalog metadata editing and conservative identity suggestions."""
from __future__ import annotations

from collections import defaultdict
import datetime as dt
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit, unquote, parse_qs
import uuid

from . import storage, configuration
from .canonical import normalize_name, name_for_matching, classify_artist
from .event_extension import validated_url
from .event_reconciliation import workspace

VERSION=7
STATUS=('unreviewed','confirmed','no_reliable_information_found','not_applicable','intentionally_skipped')
ARTIST_FIELDS=('display_name','website_url','image_url','style_text','research_status')
VENUE_FIELDS=('display_name','website_url','maps_url','town','image_url','research_status')
EVENT_FIELDS=('event_url','artwork_url','description','image_preference')
NON_PERFORMER=re.compile(r'(?i)(?:\b(?:with|featuring|feat\.?|support(?:ed)? by|plus|live music|festival|fest|concert series|fundraiser|presents|masterworks|showcase|show at|performance|singer songwriters)\b|\bw/|//|\s/\s|\s\+\s|\s&\s|\b(?:mon|tues|wed|thurs|fri|sat|sun)day\b|\bSOLD OUT\b)')
GENERIC_HOSTS={'facebook.com','instagram.com','youtube.com','youtu.be','open.spotify.com','spotify.com','linktr.ee','bandcamp.com','soundcloud.com','tiktok.com','x.com','twitter.com', 'google.com'}


def migrate(db):
    version=db.execute('PRAGMA user_version').fetchone()[0]
    if version in (7,8,9,10,11,12,13):return False
    if version!=6:raise ValueError(f'Phase 2G requires schema 6, found {version}')
    if db.in_transaction:raise RuntimeError('Migration needs no active transaction')
    storage.integrity_check(db)
    if db.execute('PRAGMA foreign_key_check').fetchall():raise RuntimeError('Existing foreign key violations')
    db.execute('PRAGMA foreign_keys=OFF')
    try:
        db.execute('BEGIN IMMEDIATE')
        db.execute('''CREATE TABLE artists_phase2g (
          id TEXT PRIMARY KEY,
          legacy_row_id INTEGER UNIQUE REFERENCES legacy_csv_rows(id) ON DELETE RESTRICT,
          original_name TEXT NOT NULL, display_name TEXT NOT NULL DEFAULT '',
          website_url TEXT NOT NULL DEFAULT '', image_url TEXT NOT NULL DEFAULT '',
          style_text TEXT NOT NULL DEFAULT '', kind_hint TEXT NOT NULL
             CHECK(kind_hint IN ('likely_artist','possible_event','multi_act','generic','unknown')),
          research_status TEXT NOT NULL DEFAULT 'unreviewed'
             CHECK(research_status IN ('unreviewed','confirmed','no_reliable_information_found','not_applicable','intentionally_skipped')),
          created_at_utc TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
          updated_at_utc TEXT)''')
        db.execute('''INSERT INTO artists_phase2g
          (id,legacy_row_id,original_name,display_name,website_url,image_url,style_text,kind_hint,research_status,created_at_utc)
          SELECT id,legacy_row_id,original_name,display_name,website_url,image_url,style_text,kind_hint,research_status,created_at_utc FROM artists''')
        db.execute('DROP TABLE artists')
        db.execute('ALTER TABLE artists_phase2g RENAME TO artists')
        db.execute('CREATE INDEX idx_artists_name ON artists(original_name COLLATE NOCASE)')
        db.execute('CREATE INDEX idx_artists_kind ON artists(kind_hint)')
        db.execute('ALTER TABLE venues ADD COLUMN revision INTEGER NOT NULL DEFAULT 0')
        db.execute('ALTER TABLE venues ADD COLUMN updated_at_utc TEXT')
        db.execute('''CREATE TABLE catalog_metadata_edits (
          id INTEGER PRIMARY KEY, entity_type TEXT NOT NULL CHECK(entity_type IN ('artist','venue','event')),
          entity_id TEXT NOT NULL, before_json TEXT NOT NULL, after_json TEXT NOT NULL,
          revision_before INTEGER NOT NULL, revision_after INTEGER NOT NULL,
          actor TEXT NOT NULL, created_at_utc TEXT NOT NULL, undone_at_utc TEXT)''')
        db.execute('''CREATE TABLE metadata_workspace_skips (
          workspace_id INTEGER NOT NULL REFERENCES workspaces(id), category TEXT NOT NULL,
          item_key TEXT NOT NULL, reason TEXT NOT NULL, created_at_utc TEXT NOT NULL,
          PRIMARY KEY(workspace_id,category,item_key))''')
        db.execute('''CREATE TABLE artist_identity_redirects (
          source_artist_id TEXT PRIMARY KEY REFERENCES artists(id),
          canonical_artist_id TEXT NOT NULL REFERENCES artists(id),
          source_url_key TEXT NOT NULL, batch_id INTEGER NOT NULL,
          created_at_utc TEXT NOT NULL,
          CHECK(source_artist_id != canonical_artist_id))''')
        db.execute('CREATE INDEX idx_artist_redirect_target ON artist_identity_redirects(canonical_artist_id)')
        db.execute('''CREATE TABLE artist_website_associations (
          artist_id TEXT PRIMARY KEY REFERENCES artists(id), website_key TEXT NOT NULL,
          batch_id INTEGER NOT NULL, created_at_utc TEXT NOT NULL)''')
        db.execute('''CREATE TABLE artist_identity_batches (
          id INTEGER PRIMARY KEY, created_at_utc TEXT NOT NULL,
          changes_json TEXT NOT NULL, undone_at_utc TEXT)''')
        db.execute('''CREATE TABLE workspace_metadata_creations (
          id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
          entity_type TEXT NOT NULL CHECK(entity_type IN ('artist','venue')),
          entity_id TEXT NOT NULL, affected_json TEXT NOT NULL,
          created_at_utc TEXT NOT NULL, undone_at_utc TEXT)''')
        bad=db.execute('PRAGMA foreign_key_check').fetchall()
        if bad:raise RuntimeError(f'Foreign key errors after artist migration: {bad[:5]}')
        db.execute('INSERT INTO schema_migrations(version,applied_at_utc,description) VALUES(?,?,?)',
                   (7,storage.utc_now(),'Workspace metadata preparation, native artists, conservative URL identity links'))
        db.execute('PRAGMA user_version=7')
        db.commit()
    except Exception:
        db.rollback();raise
    finally:
        db.execute('PRAGMA foreign_keys=ON')
    if db.execute('PRAGMA foreign_keys').fetchone()[0]!=1:raise RuntimeError('Foreign key enforcement not restored')
    storage.integrity_check(db)
    return True


def setup(root):
    root=Path(root).resolve();path=root/'instance/db/hendomusic.sqlite3'
    if not path.is_file():raise FileNotFoundError(path)
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    backups=root/'instance/backups';backups.mkdir(parents=True,exist_ok=True)
    reports=root/'instance/reports';reports.mkdir(parents=True,exist_ok=True)
    before=backups/f'hendomusic_before_phase2g_{stamp}.sqlite3'
    after=backups/f'hendomusic_after_phase2g_{stamp}.sqlite3'
    with storage.open_database(path) as db:
        storage.integrity_check(db);storage.backup_database(db,before)
        applied=migrate(db)
        storage.integrity_check(db);storage.backup_database(db,after)
        result={'phase':'phase2g_metadata','schema_version':db.execute('PRAGMA user_version').fetchone()[0],
                'migration_applied':applied,'artists':db.execute('SELECT count(*) FROM artists').fetchone()[0],
                'venues':db.execute('SELECT count(*) FROM venues').fetchone()[0],
                'linked_url_aliases':db.execute('SELECT count(*) FROM artist_identity_redirects').fetchone()[0],
                'integrity':storage.integrity_check(db),'backup_before':str(before),'backup_after':str(after)}
    report=reports/f'phase2g_setup_{stamp}.json';report.write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    result['report_path']=str(report)
    return result


def _text(value,field,length,required=False):
    val=str(value or '').strip()
    if '\x00' in val or len(val)>length or (required and not val):
        raise ValueError(f'{field} must be {"nonempty and " if required else ""}at most {length} characters')
    return val


def _status(status):
    status=_text(status,'Research status',50,True)
    if status not in STATUS:raise ValueError('Invalid research status')
    return status


def _catalog_row(db,kind,entity_id):
    if kind not in ('artist','venue'):raise ValueError('Invalid catalog type')
    columns=ARTIST_FIELDS if kind=='artist' else VENUE_FIELDS
    row=db.execute(f'SELECT {",".join(columns)},revision FROM {"artists" if kind=="artist" else "venues"} WHERE id=?',(entity_id,)).fetchone()
    if not row:raise ValueError(f'Unknown {kind}')
    return dict(zip((*columns,'revision'),row))


def save_catalog(db,kind,entity_id,revision,data,actor='local_user'):
    columns=ARTIST_FIELDS if kind=='artist' else VENUE_FIELDS
    cleaned={}
    for col in columns:
        val=data.get(col,'')
        if col=='research_status':val=_status(val)
        elif col.endswith('_url'):val=validated_url(val,col)
        else:val=_text(val,col,200 if col=='display_name' else 100 if col=='town' else 200)
        cleaned[col]=val
    if not cleaned['display_name']:raise ValueError('Display name cannot be empty')
    with db:
        old=_catalog_row(db,kind,entity_id)
        if old['revision']!=revision:raise ValueError('Catalog entry changed; reload the page')
        now=storage.utc_now();table='artists' if kind=='artist' else 'venues'
        if all(old[k]==cleaned[k] for k in columns):return {'changed':False}
        setters=','.join(f'{k}=?' for k in columns)
        cur=db.execute(f'UPDATE {table} SET {setters},revision=revision+1,updated_at_utc=? WHERE id=? AND revision=?',
                       (*cleaned.values(),now,entity_id,revision))
        if cur.rowcount!=1:raise ValueError('Concurrent catalog edit; reload')
        action=db.execute('''INSERT INTO catalog_metadata_edits
          (entity_type,entity_id,before_json,after_json,revision_before,revision_after,actor,created_at_utc)
          VALUES(?,?,?,?,?,?,?,?)''',(kind,entity_id,json.dumps({k:old[k] for k in columns}),
          json.dumps(cleaned),revision,revision+1,actor,now)).lastrowid
    return {'changed':True,'action_id':action}


def save_event_extras(db,wid,eid,revision,data,actor='local_user'):
    cleaned={'event_url':validated_url(data.get('event_url'),'Event website'),
             'artwork_url':validated_url(data.get('artwork_url'),'Event artwork'),
             'description':_text(data.get('description'),'Description',5000),
             'image_preference':_text(data.get('image_preference','auto'),'Image preference',30,True)}
    if cleaned['image_preference'] not in ('auto','event','artist','venue','none'):
        raise ValueError('Invalid image preference')
    with db:
        if not db.execute("SELECT 1 FROM workspace_events WHERE workspace_id=? AND event_id=? AND review_state!='excluded'",(wid,eid)).fetchone():
            raise ValueError('Event not in active workspace')
        row=db.execute('SELECT event_url,artwork_url,description,image_preference,revision FROM events WHERE id=?',(eid,)).fetchone()
        if not row:raise ValueError('Event missing')
        old=dict(zip((*EVENT_FIELDS,'revision'),row))
        if old['revision']!=revision:raise ValueError('Event changed; reload')
        if all((old.get(k) or '')==(cleaned[k] or '') for k in EVENT_FIELDS):return {'changed':False}
        now=storage.utc_now()
        cur=db.execute('''UPDATE events SET event_url=?,artwork_url=?,description=?,image_preference=?,
                      revision=revision+1,updated_at_utc=? WHERE id=? AND revision=?''',
                       (*cleaned.values(),now,eid,revision))
        if cur.rowcount!=1:raise ValueError('Concurrent event change')
        action=db.execute('''INSERT INTO catalog_metadata_edits(entity_type,entity_id,before_json,after_json,
                    revision_before,revision_after,actor,created_at_utc) VALUES(?,?,?,?,?,?,?,?)''',
                    ('event',eid,json.dumps({k:old[k] for k in EVENT_FIELDS}),json.dumps(cleaned),revision,revision+1,actor,now)).lastrowid
    return {'changed':True,'action_id':action}


def undo_metadata(db,action_id):
    with db:
        action=db.execute('''SELECT entity_type,entity_id,before_json,after_json,revision_after,undone_at_utc
                          FROM catalog_metadata_edits WHERE id=?''',(action_id,)).fetchone()
        if not action:raise ValueError('Metadata edit not found')
        kind,eid,before,after,rev,undone=action
        if undone:raise ValueError('Already undone')
        table={'artist':'artists','venue':'venues','event':'events'}[kind]
        before=json.loads(before);after=json.loads(after)
        # Use fields stored with the edit, so schema-7 and schema-8 undo
        # operations both restore the complete original metadata, including
        # image filename changes.
        allowed=set(ARTIST_FIELDS if kind=='artist' else VENUE_FIELDS if kind=='venue' else EVENT_FIELDS)|{'image_filename','artwork_filename'}
        columns=tuple(before)
        if not columns or set(columns)!=set(after) or not set(columns).issubset(allowed):
            raise ValueError('Invalid metadata history fields')
        row=db.execute(f'SELECT {",".join(columns)},revision FROM {table} WHERE id=?',(eid,)).fetchone()
        if not row or row[-1]!=rev or any((row[i] or '')!=(after[c] or '') for i,c in enumerate(columns)):
            raise ValueError('Record changed after edit; cannot safely undo')
        setters=','.join(f'{k}=?' for k in columns)
        db.execute(f'UPDATE {table} SET {setters},revision=revision+1,updated_at_utc=? WHERE id=?',
                   (*[before[k] for k in columns],storage.utc_now(),eid))
        db.execute('UPDATE catalog_metadata_edits SET undone_at_utc=? WHERE id=?',(storage.utc_now(),action_id))
    return {'undone':True,'action_id':action_id}


def workspace_rows(db,wid):
    """Current active events, no absorbed or excluded records."""
    workspace(db,wid)
    return db.execute('''SELECT e.id,e.title,e.event_date,e.advertised_venue,e.venue_id,
         e.event_type_json,e.event_url,e.artwork_url,e.description,e.image_preference,e.revision
       FROM workspace_events we JOIN events e ON e.id=we.event_id
       WHERE we.workspace_id=? AND we.review_state!='excluded' AND NOT EXISTS
           (SELECT 1 FROM event_reconciliations m WHERE m.absorbed_event_id=e.id AND m.reversed_at_utc IS NULL)
       ORDER BY e.event_date,e.start_time,e.title''',(wid,)).fetchall()


def workspace_catalog(db,wid,include_all=False):
    evs=workspace_rows(db,wid);ids=[e[0] for e in evs];active=set(ids)
    unlinked_acts=defaultdict(list);unlinked_venues=defaultdict(list)
    linked_artists={};linked_venues={};special=[]
    redirects=dict(db.execute('SELECT source_artist_id,canonical_artist_id FROM artist_identity_redirects'))
    from .finalize_legacy import redirects as identity_redirects, resolve
    venue_redirects=identity_redirects(db,'venue')
    for ev in evs:
        eid,title,date,advertised,venue_id,tags,event_url,artwork,description,preference,rev=ev
        if venue_id:
            linked_venues.setdefault(resolve(venue_redirects,venue_id),[]).append((eid,title,date))
        else:
            key=normalize_name(advertised or '')
            if key:unlinked_venues[key].append((eid,title,date,advertised))
        try:kind=json.loads(tags or '[]')
        except (ValueError,TypeError):kind=[]
        if (any(t in ('festival','multi_act','generic','special') for t in kind) or
            re.search(r'\b(?:festival|fest|fair|benefit)\b',title,re.I)) and not (event_url and artwork):
            special.append(ev)
    if ids:
        marks=','.join('?' for _ in ids)
        for act_id,eid,position,name,aid in db.execute(f'''SELECT a.id,a.event_id,a.position,a.advertised_name,a.artist_id
                                    FROM event_acts a WHERE a.event_id IN ({marks}) ORDER BY a.event_id,a.position''',ids):
            if aid:
                aid=resolve(redirects,aid)
                linked_artists.setdefault(aid,[]).append((eid,name))
            else:
                key=normalize_name(name)
                if key:unlinked_acts[key].append((act_id,eid,name))
    skipped={(typ,key) for typ,key in db.execute('SELECT category,item_key FROM metadata_workspace_skips WHERE workspace_id=?',(wid,))}
    unlinked_acts={key:items for key,items in unlinked_acts.items() if ('artist',key) not in skipped}
    unlinked_venues={key:items for key,items in unlinked_venues.items() if ('venue',key) not in skipped}
    special=[ev for ev in special if ('event',ev[0]) not in skipped]
    from .existing_artist_triage import queued_ids
    queued=queued_ids(db)
    artist_items=[]
    for aid,examples in linked_artists.items():
        # Archived CSV lineups are not outstanding artist research, even when
        # viewing an older workspace with historical event references.
        if not include_all and db.execute('PRAGMA user_version').fetchone()[0]>=9:
            if db.execute("SELECT catalog_status FROM artists WHERE id=?",(aid,)).fetchone()==('legacy_lineup',):
                continue
        item=_catalog_row(db,'artist',aid)
        # The original CSV had many legitimate partial records. Only make
        # completely unresearched records prominent by default.
        if include_all or (aid not in queued and item['research_status']=='unreviewed' and not any((item['website_url'],item['image_url'],item['style_text']))):
            artist_items.append((aid,item,examples))
    venue_items=[]
    for vid,examples in linked_venues.items():
        item=_catalog_row(db,'venue',vid)
        if include_all or (item['research_status']=='unreviewed' and not any((item['website_url'],item['image_url'],item['town']))):
            venue_items.append((vid,item,examples))
    return {'events':evs,'unlinked_acts':unlinked_acts,'unlinked_venues':unlinked_venues,
            'artist_items':artist_items,'venue_items':venue_items,'special':special,
            'linked_artist_count':len(linked_artists),'linked_venue_count':len(linked_venues)}


def skip_item(db,wid,category,key,reason):
    workspace(db,wid)
    if category not in ('artist','venue','event'):raise ValueError('Invalid category')
    key=_text(key,'Item key',220,True)
    reason=_text(reason,'Reason',50,True)
    if reason not in ('no_reliable_information','not_applicable','later'):raise ValueError('Invalid skip reason')
    with db:
        db.execute('''INSERT INTO metadata_workspace_skips(workspace_id,category,item_key,reason,created_at_utc)
           VALUES(?,?,?,?,?) ON CONFLICT(workspace_id,category,item_key)
           DO UPDATE SET reason=excluded.reason,created_at_utc=excluded.created_at_utc''',
           (wid,category,key,reason,storage.utc_now()))


def unskip_item(db,wid,category,key):
    workspace(db,wid)
    if category not in ('artist','venue','event'):raise ValueError('Invalid category')
    with db:
        db.execute('DELETE FROM metadata_workspace_skips WHERE workspace_id=? AND category=? AND item_key=?',
                   (wid,category,_text(key,'Item key',220,True)))


def create_workspace_artist(db,wid,name,display_name='',website='',genre='',image='',status='confirmed',canonical_name='',verified_name_override=False):
    """Create an identity for matching existing occurrences.

    `verified_name_override` is set only by explicit localhost human
    actions. It bypasses semantic name guesses, never data validation.
    """
    key=normalize_name(name)
    if not key:raise ValueError('Artist name missing')
    name=_text(name,'Advertised name',200,True);display_name=_text(display_name,'Display name',200) or name
    canonical_name=_text(canonical_name,'Canonical artist name',200) or name
    website=validated_url(website,'Artist website');image=validated_url(image,'Artist image')
    genre=_text(genre,'Genre',200);status=_status(status)
    if not _eligible_identity(name,classify_artist(name)) and not verified_name_override:
        raise ValueError('This looks like a generic or event title. Keep it as an event-only name, or use the event editor.')
    with db:
        rows=db.execute('''SELECT a.id,a.event_id,a.advertised_name,e.revision FROM event_acts a
              JOIN workspace_events we ON we.event_id=a.event_id
              JOIN events e ON e.id=a.event_id
              WHERE we.workspace_id=? AND we.review_state!='excluded' AND a.artist_id IS NULL''',(wid,)).fetchall()
        found=[r for r in rows if normalize_name(r[2])==key]
        # A proposal can outlive the unmatched occurrences that originally
        # prompted agent research. A human-approved creation is still a
        # valid catalog entry even if the events were resolved in the meantime.
        # Never relink already-matched events; duplicate identity checks below
        # remain mandatory. Automated creation retains the old guard.
        if not found and not verified_name_override:
            raise ValueError('No unmatched occurrences remain; reload')
        old=db.execute("SELECT id FROM artists WHERE lower(original_name)=lower(?) AND kind_hint='likely_artist'",(name,)).fetchall()
        if old:raise ValueError('An artist with that name already exists; use Match artist instead')
        for prior,kind in db.execute('SELECT original_name,kind_hint FROM artists'):
            if kind=='likely_artist' and name_for_matching(prior)==name_for_matching(name):
                raise ValueError('A closely equivalent artist name already exists. Use Match artist instead')
        existing=db.execute('''SELECT 1 FROM artist_aliases a WHERE a.normalized_text=? AND a.review_status='confirmed' LIMIT 1''',(key,)).fetchone()
        if existing:raise ValueError('A confirmed alias already exists; use Match artist instead')
        if normalize_name(canonical_name)!=key:
            if db.execute("SELECT 1 FROM artists WHERE lower(original_name)=lower(?) AND catalog_status='active'",(canonical_name,)).fetchone():
                raise ValueError('Canonical artist name already exists; match the existing artist instead')
            if db.execute("SELECT 1 FROM artist_aliases WHERE normalized_text=? AND review_status='confirmed'",(normalize_name(canonical_name),)).fetchone():
                raise ValueError('Canonical artist name is an alias of an existing artist; match instead')
        aid=str(uuid.uuid4());now=storage.utc_now()
        db.execute('''INSERT INTO artists(id,legacy_row_id,original_name,display_name,website_url,image_url,
            style_text,kind_hint,research_status,created_at_utc,revision,updated_at_utc)
            VALUES(?,NULL,?,?,?,?,?,'likely_artist',?,?,0,?)''',
            (aid,canonical_name,display_name,website,image,genre,status,now,now))
        # Include the advertised name even when all occurrences were resolved;
        # otherwise a standalone catalog creation may lack its lookup alias.
        aliases={r[2] for r in found}|{name,display_name,canonical_name}
        for alias in aliases:
            db.execute('''INSERT OR IGNORE INTO artist_aliases(artist_id,alias_text,normalized_text,review_status,origin)
                          VALUES(?,?,?,?,?)''',(aid,alias,normalize_name(alias),'confirmed','manager_created'))
        before=[]
        for act_id,eid,advertised,revision in found:
            db.execute('UPDATE event_acts SET artist_id=? WHERE id=? AND artist_id IS NULL',(aid,act_id))
            db.execute('UPDATE events SET revision=revision+1,updated_at_utc=? WHERE id=?',(now,eid))
            before.append((act_id,eid,revision))
        db.execute('DELETE FROM metadata_workspace_skips WHERE workspace_id=? AND category=? AND item_key=?',(wid,'artist',key))
        if verified_name_override and db.execute('PRAGMA user_version').fetchone()[0]>=11:
            # A human's affirmative creation supersedes an older exact-name
            # 'not a performer' label. Otherwise future imports silently drop
            # this entry despite its approved catalog identity.
            db.execute('UPDATE non_performer_labels SET active=0 WHERE name_key=? AND active=1',(key,))
        action=db.execute('''INSERT INTO workspace_metadata_creations(workspace_id,entity_type,entity_id,affected_json,created_at_utc)
                       VALUES(?,?,?,?,?)''',(wid,'artist',aid,json.dumps(before),now)).lastrowid
    return {'artist_id':aid,'linked_acts':len(found),'action_id':action}


def create_workspace_venue(db,wid,name,display_name='',town='',website='',maps='',image='',status='confirmed'):
    key=normalize_name(name)
    if not key:raise ValueError('Venue name missing')
    name=_text(name,'Venue name',200,True);display_name=_text(display_name,'Display name',200) or name
    town=_text(town,'Town',100);website=validated_url(website,'Venue website');maps=validated_url(maps,'Maps URL');image=validated_url(image,'Venue image');status=_status(status)
    with db:
        rows=db.execute('''SELECT e.id,e.revision,e.advertised_venue FROM events e
            JOIN workspace_events we ON we.event_id=e.id
            WHERE we.workspace_id=? AND we.review_state!='excluded' AND e.venue_id IS NULL''',(wid,)).fetchall()
        found=[r for r in rows if normalize_name(r[2])==key]
        if not found:raise ValueError('No unmatched venues remain; reload')
        if db.execute('''SELECT 1 FROM venues WHERE lower(source_name)=lower(?) OR lower(display_name)=lower(?)''',(name,name)).fetchone():
            raise ValueError('This venue already exists; use Match venue instead')
        if db.execute("SELECT 1 FROM venue_aliases WHERE normalized_text=? AND review_status='confirmed'",(key,)).fetchone():
            raise ValueError('This venue alias is already confirmed; use Match venue instead')
        vid=str(uuid.uuid4());now=storage.utc_now()
        db.execute('''INSERT INTO venues(id,legacy_row_id,source_name,display_name,website_url,maps_url,town,
                      image_url,research_status,created_at_utc,revision,updated_at_utc)
                      VALUES(?,NULL,?,?,?,?,?,?,?,?,0,?)''',
                  (vid,name,display_name,website,maps,town,image,status,now,now))
        for alias in (name,display_name):
            db.execute('''INSERT OR IGNORE INTO venue_aliases(venue_id,alias_text,normalized_text,review_status,origin)
                     VALUES(?,?,?,?,?)''',(vid,alias,normalize_name(alias),'confirmed','manager_created'))
        before=[]
        for eid,rev,advertised in found:
            db.execute('UPDATE events SET venue_id=?,revision=revision+1,updated_at_utc=? WHERE id=?',(vid,now,eid))
            db.execute('UPDATE observation_resolutions SET venue_id=? WHERE event_id=?',(vid,eid))
            before.append((eid,rev))
        db.execute('DELETE FROM metadata_workspace_skips WHERE workspace_id=? AND category=? AND item_key=?',(wid,'venue',key))
        action=db.execute('''INSERT INTO workspace_metadata_creations(workspace_id,entity_type,entity_id,affected_json,created_at_utc)
                            VALUES(?,?,?,?,?)''',(wid,'venue',vid,json.dumps(before),now)).lastrowid
    return {'venue_id':vid,'linked_events':len(found),'action_id':action}


def undo_creation(db,action_id):
    with db:
        row=db.execute('SELECT workspace_id,entity_type,entity_id,affected_json,undone_at_utc FROM workspace_metadata_creations WHERE id=?',(action_id,)).fetchone()
        if not row:raise ValueError('Creation action not found')
        wid,kind,entity_id,raw,undone=row
        if undone:raise ValueError('Already undone')
        affected=json.loads(raw)
        if kind=='artist':
            for act,eid,oldrev in affected:
                a=db.execute('SELECT artist_id FROM event_acts WHERE id=?',(act,)).fetchone()
                e=db.execute('SELECT revision FROM events WHERE id=?',(eid,)).fetchone()
                if not a or a[0]!=entity_id or not e or e[0]!=oldrev+1:raise ValueError('Act edited later; cannot undo')
            if db.execute('SELECT 1 FROM event_acts WHERE artist_id=? AND id NOT IN ('+','.join('?' for _ in affected)+') LIMIT 1',
                          (entity_id,*[a[0] for a in affected])).fetchone():raise ValueError('Artist now used elsewhere')
            if db.execute('SELECT revision FROM artists WHERE id=?',(entity_id,)).fetchone()!=(0,):raise ValueError('Artist metadata edited later')
            for act,eid,_ in affected:
                db.execute('UPDATE event_acts SET artist_id=NULL WHERE id=?',(act,))
                db.execute('UPDATE events SET revision=revision+1,updated_at_utc=? WHERE id=?',(storage.utc_now(),eid))
            db.execute('DELETE FROM artist_aliases WHERE artist_id=?',(entity_id,))
            db.execute('DELETE FROM artists WHERE id=?',(entity_id,))
        else:
            for eid,rev in affected:
                event=db.execute('SELECT venue_id,revision FROM events WHERE id=?',(eid,)).fetchone()
                if not event or event!=(entity_id,rev+1):raise ValueError('Venue edited later; cannot undo')
            if db.execute('SELECT count(*) FROM events WHERE venue_id=?',(entity_id,)).fetchone()[0]!=len(affected):
                raise ValueError('Venue used elsewhere; cannot undo')
            if db.execute('SELECT revision FROM venues WHERE id=?',(entity_id,)).fetchone()!=(0,):raise ValueError('Venue metadata edited later')
            for eid,_ in affected:
                db.execute('UPDATE events SET venue_id=NULL,revision=revision+1,updated_at_utc=? WHERE id=?',(storage.utc_now(),eid))
                db.execute('UPDATE observation_resolutions SET venue_id=NULL WHERE event_id=?',(eid,))
            db.execute('DELETE FROM venue_aliases WHERE venue_id=?',(entity_id,))
            db.execute('DELETE FROM venues WHERE id=?',(entity_id,))
        db.execute('UPDATE workspace_metadata_creations SET undone_at_utc=? WHERE id=?',(storage.utc_now(),action_id))
    return {'undone':True,'action_id':action_id}


def artist_url_key(url,settings=None):
    """Keep full artist domains (unlike generic link matching); block platform roots."""
    value=str(url or '').strip()
    try:
        parsed=urlsplit(value)
        if parsed.scheme.lower() not in ('http','https') or not parsed.hostname:return ''
        host=parsed.hostname.casefold().removeprefix('www.')
        if parsed.username or parsed.password or host in ('localhost','127.0.0.1'):return ''
        if host.startswith('www.'):host=host[4:]
        path=unquote(parsed.path).strip('/').casefold()
        path=re.sub(r'/+','/',path)
        if not path and host in (GENERIC_HOSTS | set((settings or configuration.defaults())['additional_generic_website_hosts'])):return ''
        if host=='facebook.com' and path=='profile.php':
            identifier=parse_qs(parsed.query).get('id',[''])[0]
            if not re.fullmatch(r'[0-9]{4,25}',identifier):return ''
            return host+'/profile.php?id='+identifier
        if host in ('facebook.com','instagram.com') and (path.startswith('events/') or path.startswith('p/')):return ''
        return host+('/'+path if path else '')
    except (ValueError,UnicodeError):return ''


def _eligible_identity(name,kind):
    return kind=='likely_artist' and not NON_PERFORMER.search(name or '') and bool(normalize_name(name))


def shared_url_groups(db,settings=None):
    """Website relationship groups, distinct from true artist identities.

    Only names which normalize to the same performer are eligible for an
    identity redirect. Other artist rows stay separate, but redundant
    shared-URL suggestions can be deferred, not falsely confirmed.
    """
    groups=defaultdict(list)
    for aid,name,display,web,img,style,kind,status in db.execute('''SELECT id,original_name,display_name,
                      website_url,image_url,style_text,kind_hint,research_status FROM artists'''):
        key=artist_url_key(web,settings)
        if key and _eligible_identity(name,kind) and (db.execute('PRAGMA user_version').fetchone()[0]<9 or db.execute("SELECT catalog_status FROM artists WHERE id=?",(aid,)).fetchone()[0]=='active'):
            groups[key].append({'id':aid,'name':name,'display':display,'image':img,'genre':style,'status':status})
    existing=dict(db.execute('SELECT source_artist_id,canonical_artist_id FROM artist_identity_redirects'))
    website_existing={aid for (aid,) in db.execute('SELECT artist_id FROM artist_website_associations')}
    explicitly_different={frozenset((a,b)) for a,b in db.execute('''SELECT left_id,right_id FROM match_suggestions
                    WHERE entity_type='artist' AND status='different' ''')}
    result=[]
    for key,people in groups.items():
        if len(people)<2:continue
        by_name=defaultdict(list)
        for person in people:by_name[name_for_matching(person['name'])].append(person)
        def rank(p):
            phrase=p['name'].lower()
            return (0 if p['status']=='confirmed' else 1,0 if p['display'] else 1,
                    0 if p['image'] else 1,0 if p['genre'] else 1,
                    1 if re.search(r'\b(?:show|night|concert|session|presents)\b',phrase) else 0,
                    len(p['name']),p['name'].casefold(),p['id'])
        redirect_proposals=[]
        for subgroup in by_name.values():
            if len(subgroup)<2:continue
            ids={p['id'] for p in subgroup}
            if any(frozenset((x['id'],y['id'])) in explicitly_different for i,x in enumerate(subgroup) for y in subgroup[i+1:]):
                continue
            targets={existing[aid] for aid in ids if aid in existing}
            if len(targets)>1 or (targets and next(iter(targets)) not in ids):continue
            canonical=next(iter(targets)) if targets else sorted(subgroup,key=rank)[0]['id']
            redirect_proposals.extend((p['id'],canonical) for p in subgroup if p['id']!=canonical and p['id'] not in existing)
        unassociated=[p['id'] for p in people if p['id'] not in website_existing]
        if not unassociated and not redirect_proposals:continue
        representative=sorted(people,key=rank)[0]
        result.append({'url_key':key,'representative':representative,'members':people,
                       'new_sources':[aid for aid,_ in redirect_proposals],
                       'redirect_proposals':redirect_proposals,'new_associations':unassociated})
    result.sort(key=lambda group:(-len(group['new_associations']),group['url_key']))
    return result


def apply_shared_url_groups(db,actor='local_user',settings=None):
    groups=shared_url_groups(db,settings);now=storage.utc_now()
    if not groups:
        return {'batch_id':None,'new_redirects':0,'website_associations':0,'review_suggestions_cleared':0,'candidate_groups':0}
    with db:
        batch_id=db.execute('INSERT INTO artist_identity_batches(created_at_utc,changes_json) VALUES(?,?)',(now,'{}')).lastrowid
        changes={'redirects':[],'associations':[],'suggestions':[]}
        for group in groups:
            for aid,target in group['redirect_proposals']:
                db.execute('''INSERT INTO artist_identity_redirects(source_artist_id,canonical_artist_id,source_url_key,batch_id,created_at_utc)
                           VALUES(?,?,?,?,?)''',(aid,target,group['url_key'],batch_id,now))
                changes['redirects'].append(aid)
            for aid in group['new_associations']:
                db.execute('''INSERT INTO artist_website_associations(artist_id,website_key,batch_id,created_at_utc)
                           VALUES(?,?,?,?)''',(aid,group['url_key'],batch_id,now))
                changes['associations'].append(aid)
            members={p['id']:p for p in group['members']}
            params=tuple(members);marks=','.join('?' for _ in params)
            suggestions=db.execute(f'''SELECT id,left_id,right_id,status FROM match_suggestions
                     WHERE entity_type='artist' AND left_id IN ({marks}) AND right_id IN ({marks})''',params*2).fetchall()
            for sid,left,right,status in suggestions:
                if status not in ('pending','deferred'):continue
                resolved_same=name_for_matching(members[left]['name'])==name_for_matching(members[right]['name'])
                updated='same' if resolved_same else 'deferred'
                if updated!=status:
                    db.execute('UPDATE match_suggestions SET status=?,reviewed_at_utc=? WHERE id=?',(updated,now,sid))
                    changes['suggestions'].append((sid,status,updated))
        db.execute('UPDATE artist_identity_batches SET changes_json=? WHERE id=?',(json.dumps(changes),batch_id))
    return {'batch_id':batch_id,'new_redirects':len(changes['redirects']),
            'website_associations':len(changes['associations']),
            'review_suggestions_cleared':len(changes['suggestions']),
            'candidate_groups':len(groups)}


def undo_shared_url_batch(db,batch_id):
    with db:
        row=db.execute('SELECT changes_json,undone_at_utc FROM artist_identity_batches WHERE id=?',(batch_id,)).fetchone()
        if not row:raise ValueError('Batch not found')
        if row[1]:raise ValueError('Batch already undone')
        change=json.loads(row[0])
        if change.get('migration_finalization'):raise ValueError('Final migration batch: restore the verified pre-migration backup instead')
        if change['redirects']:
            for raw, in db.execute('SELECT changes_json FROM artist_identity_batches WHERE undone_at_utc IS NULL'):
                later=json.loads(raw)
                if later.get('migration_finalization') and any(set(g['members']) & set(change['redirects']) for g in later.get('groups',[])):
                    raise ValueError('This identity is part of the completed migration. Use the pre-migration backup to reverse it.')
        for aid in change['redirects']:
            r=db.execute('SELECT batch_id FROM artist_identity_redirects WHERE source_artist_id=?',(aid,)).fetchone()
            if r!=(batch_id,):raise ValueError('Artist redirect changed since this batch')
        for aid in change['redirects']:
            db.execute('DELETE FROM artist_identity_redirects WHERE source_artist_id=? AND batch_id=?',(aid,batch_id))
        for aid in change.get('associations',[]):
            db.execute('DELETE FROM artist_website_associations WHERE artist_id=? AND batch_id=?',(aid,batch_id))
        for sid,status,applied in change['suggestions']:
            # Respect review decisions recorded since the batch.
            db.execute('UPDATE match_suggestions SET status=?,reviewed_at_utc=NULL WHERE id=? AND status=?',
                       (status,sid,applied))
        db.execute('UPDATE artist_identity_batches SET undone_at_utc=? WHERE id=?',(storage.utc_now(),batch_id))
    return {'batch_id':batch_id,'undone':True}

# Legacy URL columns are preserved for lossless
# migration. New public thumbnails use image_filename/artwork_filename only.
def save_catalog_v8(db,kind,entity_id,revision,data,actor='local_user'):
    from .media_assets import valid_filename
    table={'artist':'artists','venue':'venues'}.get(kind)
    if not table:raise ValueError('Invalid catalog type')
    from .finalize_legacy import canonical_id
    if canonical_id(db,kind,entity_id)!=entity_id:raise ValueError('Identity has been consolidated; edit the canonical record instead')
    old_fields=ARTIST_FIELDS if kind=='artist' else VENUE_FIELDS
    columns=(*old_fields,'image_filename')
    oldrow=db.execute('SELECT '+','.join(columns)+',revision FROM '+table+' WHERE id=?',(entity_id,)).fetchone()
    if not oldrow:raise ValueError('Record not found')
    old=dict(zip((*columns,'revision'),oldrow))
    if old['revision']!=revision:raise ValueError('Record changed; reload')
    cleaned={}
    for col in columns:
        val=data.get(col,old[col])
        if col=='research_status':val=_status(val)
        elif col=='image_filename':val=valid_filename(val)
        elif col.endswith('_url'):val=validated_url(val,col)
        else:val=_text(val,col,200 if col=='display_name' else 100 if col=='town' else 200)
        cleaned[col]=val
    if not cleaned['display_name'] and not (old['display_name'] or '').strip():
        original='original_name' if kind=='artist' else 'source_name'
        name=db.execute(f'SELECT {original} FROM {table} WHERE id=?',(entity_id,)).fetchone()[0]
        cleaned['display_name']=_text(name,'Display name',200,True)
    if not cleaned['display_name']:raise ValueError('Display name required')
    with db:
        if all(old[k]==cleaned[k] for k in columns):
            if kind=='artist' and cleaned['research_status']!='unreviewed' and db.execute('PRAGMA user_version').fetchone()[0]>=13:
                from .existing_artist_triage import completed_research
                completed_research(db,entity_id)
            return {'changed':False}
        now=storage.utc_now()
        setters=','.join(f'{k}=?' for k in columns)
        result=db.execute(f'UPDATE {table} SET {setters},revision=revision+1,updated_at_utc=? WHERE id=? AND revision=?',
                          (*cleaned.values(),now,entity_id,revision))
        if result.rowcount!=1:raise ValueError('Concurrent metadata edit')
        action=db.execute('''INSERT INTO catalog_metadata_edits(entity_type,entity_id,before_json,after_json,
                           revision_before,revision_after,actor,created_at_utc) VALUES(?,?,?,?,?,?,?,?)''',
                          (kind,entity_id,json.dumps({k:old[k] for k in columns}),json.dumps(cleaned),
                           revision,revision+1,actor,now)).lastrowid
        if kind=='artist' and cleaned['research_status']!='unreviewed' and db.execute('PRAGMA user_version').fetchone()[0]>=13:
            from .existing_artist_triage import completed_research
            completed_research(db,entity_id)
    return {'changed':True,'action_id':action}


def save_event_extras_v8(db,wid,eid,revision,data,actor='local_user'):
    from .media_assets import valid_filename
    fields=(*EVENT_FIELDS,'artwork_filename')
    row=db.execute('SELECT '+','.join(fields)+',revision FROM events WHERE id=?',(eid,)).fetchone()
    if not row:raise ValueError('Event missing')
    old=dict(zip((*fields,'revision'),row))
    cleaned={'event_url':validated_url(data.get('event_url',old['event_url']),'Event website'),
             'artwork_url':validated_url(data.get('artwork_url',old['artwork_url']),'Legacy artwork URL'),
             'description':_text(data.get('description',old['description']),'Description',5000),
             'image_preference':_text(data.get('image_preference',old['image_preference']),'Image preference',30,True),
             'artwork_filename':valid_filename(data.get('artwork_filename',old['artwork_filename']))}
    if cleaned['image_preference'] not in ('auto','event','artist','venue','none'):
        raise ValueError('Invalid image preference')
    with db:
        if not db.execute("SELECT 1 FROM workspace_events WHERE workspace_id=? AND event_id=? AND review_state!='excluded'",(wid,eid)).fetchone():
            raise ValueError('Event not in workspace')
        if old['revision']!=revision:raise ValueError('Event changed; reload')
        if all(old[k]==cleaned[k] for k in fields):return {'changed':False}
        now=storage.utc_now()
        cur=db.execute('''UPDATE events SET event_url=?,artwork_url=?,description=?,image_preference=?,
                          artwork_filename=?,revision=revision+1,updated_at_utc=? WHERE id=? AND revision=?''',
                       (*cleaned.values(),now,eid,revision))
        if cur.rowcount!=1:raise ValueError('Concurrent event edit')
        action=db.execute('''INSERT INTO catalog_metadata_edits(entity_type,entity_id,before_json,after_json,
                         revision_before,revision_after,actor,created_at_utc) VALUES(?,?,?,?,?,?,?,?)''',
                          ('event',eid,json.dumps({k:old[k] for k in fields}),json.dumps(cleaned),
                           revision,revision+1,actor,now)).lastrowid
    return {'changed':True,'action_id':action}


def _existing_artist_for_approval(db, advertised, canonical='', display=''):
    """Return the unique active catalog identity matching an approved name.

    Exact catalog names and confirmed aliases take precedence over near-name
    equivalence. Ambiguous identities must be selected in the catalog editor.
    """
    from .finalize_legacy import canonical_id
    names=[x.strip() for x in (advertised,canonical,display) if isinstance(x,str) and x.strip()]
    keys={normalize_name(x) for x in names}
    if not keys:return None
    rows=db.execute("SELECT id,original_name,display_name,kind_hint FROM artists WHERE catalog_status='active'").fetchall()
    matches=set()
    for artist_id,original,shown,kind in rows:
        if normalize_name(original) in keys or normalize_name(shown) in keys:
            matches.add(canonical_id(db,'artist',artist_id))
    if keys:
        q=','.join('?' for _ in keys)
        for (artist_id,) in db.execute(f"SELECT artist_id FROM artist_aliases WHERE normalized_text IN ({q}) AND review_status='confirmed'",tuple(keys)):
            target=canonical_id(db,'artist',artist_id)
            if db.execute("SELECT 1 FROM artists WHERE id=? AND catalog_status='active'",(target,)).fetchone():
                matches.add(target)
    if not matches:
        # Retain the existing duplicate detector's non-fuzzy equivalence rule.
        signatures={name_for_matching(x) for x in names}
        for artist_id,original,shown,kind in rows:
            if kind=='likely_artist' and name_for_matching(original) in signatures:
                matches.add(canonical_id(db,'artist',artist_id))
    if len(matches)>1:
        labels=[]
        for aid in sorted(matches):
            row=db.execute('SELECT original_name,display_name FROM artists WHERE id=?',(aid,)).fetchone()
            labels.append((row[1] or row[0])+' ['+aid[:8]+']')
        raise ValueError('More than one existing artist matches this name: '+', '.join(labels)+'. Open Find / revisit any event or artist to choose a record.')
    return next(iter(matches)) if matches else None


def _update_existing_workspace_artist(db,wid,artist_id,name,display_name,website,genre,image_filename,status):
    """Apply a human-approved correction to the canonical catalog record."""
    from .phase2h_matching import match_workspace_name
    old=_catalog_row(db,'artist',artist_id)
    filename=db.execute('SELECT image_filename FROM artists WHERE id=?',(artist_id,)).fetchone()[0] or ''
    # Unspecified fields do not erase researched information. The catalog
    # editor remains available for deliberately clearing individual fields.
    fields={
        'display_name':display_name or old['display_name'] or name,
        'website_url':website or old['website_url'],
        'style_text':genre or old['style_text'],
        'image_filename':image_filename or filename,
        'research_status':status,
    }
    edited=save_catalog_v8(db,'artist',artist_id,old['revision'],fields,actor='local_user:artist_approval_existing')
    key=normalize_name(name)
    linked=0
    rows=db.execute("""SELECT a.advertised_name FROM event_acts a
        JOIN workspace_events w ON w.event_id=a.event_id
        WHERE w.workspace_id=? AND w.review_state!='excluded' AND a.artist_id IS NULL""",(wid,)).fetchall()
    if any(normalize_name(r[0])==key for r in rows):
        linked=match_workspace_name(db,wid,name,artist_id,remember_alias=False)['matched']
    # Record the alias when doing so cannot contradict another confirmed ID.
    from .finalize_legacy import canonical_id
    existing=db.execute("SELECT artist_id FROM artist_aliases WHERE normalized_text=? AND review_status='confirmed'",(key,)).fetchall()
    if key and not any(canonical_id(db,'artist',r[0])!=artist_id for r in existing):
        with db:
            db.execute("""INSERT OR IGNORE INTO artist_aliases
                (artist_id,alias_text,normalized_text,review_status,origin)
                VALUES(?,?,?,?,?)""",(artist_id,name,key,'confirmed','manual_existing_update'))
    with db:
        db.execute("DELETE FROM metadata_workspace_skips WHERE workspace_id=? AND category='artist' AND item_key=?",(wid,key))
    return {'artist_id':artist_id,'linked_acts':linked,'updated_existing':True,
            'changed':edited.get('changed',False),'action_id':edited.get('action_id')}


def create_workspace_artist_v8(db,wid,name,display_name='',website='',genre='',image_filename='',status='confirmed',canonical_name='',verified_name_override=False):
    from .media_assets import valid_filename
    image_filename=valid_filename(image_filename)
    if verified_name_override:
        # A person has approved this catalog identity. Treat an exact existing
        # record as an update, never a second artist or a blocking error.
        existing=_existing_artist_for_approval(db,name,canonical_name,display_name)
        if existing:
            name=_text(name,'Advertised name',200,True)
            display_name=_text(display_name,'Display name',200) or name
            website=validated_url(website,'Artist website')
            genre=_text(genre,'Genre',200)
            status=_status(status)
            return _update_existing_workspace_artist(db,wid,existing,name,display_name,
                website,genre,image_filename,status)
    result=create_workspace_artist(db,wid,name,display_name,website,genre,'',status,canonical_name,verified_name_override)
    if image_filename:
        with db:db.execute('UPDATE artists SET image_filename=? WHERE id=?',(image_filename,result['artist_id']))
    return result


def create_workspace_venue_v8(db,wid,name,display_name='',town='',website='',maps='',image_filename='',status='confirmed'):
    from .media_assets import valid_filename
    image_filename=valid_filename(image_filename)
    result=create_workspace_venue(db,wid,name,display_name,town,website,maps,'',status)
    if image_filename:
        with db:db.execute('UPDATE venues SET image_filename=? WHERE id=?',(image_filename,result['venue_id']))
    return result
