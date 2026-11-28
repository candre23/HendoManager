"""Reversible event review, reconciliation and venue identity decisions. Database writes are transactional."""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import uuid
from pathlib import Path

from . import storage
from .canonical import normalize_name

VERSION = 5

SCHEMA = [
    '''CREATE TABLE IF NOT EXISTS event_review_actions (
       id INTEGER PRIMARY KEY,
       workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
       event_id TEXT NOT NULL REFERENCES events(id),
       old_state TEXT NOT NULL, new_state TEXT NOT NULL,
       note TEXT NOT NULL DEFAULT '', actor TEXT NOT NULL,
       created_at_utc TEXT NOT NULL, undone_at_utc TEXT)''',
    '''CREATE TABLE IF NOT EXISTS event_reconciliations (
       id INTEGER PRIMARY KEY,
       workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
       keeper_event_id TEXT NOT NULL REFERENCES events(id),
       absorbed_event_id TEXT NOT NULL REFERENCES events(id),
       suggestion_id INTEGER NOT NULL REFERENCES event_match_suggestions(id),
       original_json TEXT NOT NULL,
       actor TEXT NOT NULL, created_at_utc TEXT NOT NULL, reversed_at_utc TEXT,
       CHECK(keeper_event_id <> absorbed_event_id))''',
    '''CREATE UNIQUE INDEX IF NOT EXISTS idx_active_event_absorption
       ON event_reconciliations(absorbed_event_id) WHERE reversed_at_utc IS NULL''',
    'CREATE INDEX IF NOT EXISTS idx_event_review_history ON event_review_actions(workspace_id,id)',
    'CREATE INDEX IF NOT EXISTS idx_reconciliations_keeper ON event_reconciliations(keeper_event_id,reversed_at_utc)',
    '''CREATE TABLE IF NOT EXISTS venue_redirects (
       source_venue_id TEXT PRIMARY KEY REFERENCES venues(id),
       canonical_venue_id TEXT NOT NULL REFERENCES venues(id),
       created_at_utc TEXT NOT NULL, actor TEXT NOT NULL,
       CHECK(source_venue_id <> canonical_venue_id))''',
    '''CREATE TABLE IF NOT EXISTS venue_review_actions (
       id INTEGER PRIMARY KEY, source_venue_id TEXT REFERENCES venues(id),
       canonical_venue_id TEXT NOT NULL REFERENCES venues(id),
       alias_text TEXT NOT NULL, alias_norm TEXT NOT NULL,
       prior_redirect_json TEXT, inserted_alias_id INTEGER,
       existing_alias_id INTEGER, prior_alias_status TEXT,
       event_id TEXT REFERENCES events(id), prior_event_venue_id TEXT,
       updated_event_revision INTEGER,
       actor TEXT NOT NULL, created_at_utc TEXT NOT NULL,
       undone_at_utc TEXT)''',
]


def migrate(db: sqlite3.Connection) -> bool:
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if version in (VERSION,6,7,8,9,10,11,12,13): return False
    if version != 4: raise RuntimeError(f'Phase 2E requires schema 4; found {version}')
    if db.in_transaction: raise RuntimeError('Cannot migrate inside a transaction')
    db.execute('BEGIN IMMEDIATE')
    try:
        for statement in SCHEMA: db.execute(statement)
        db.execute('INSERT INTO schema_migrations(version,applied_at_utc,description) VALUES(?,?,?)',
                   (5,storage.utc_now(),'Reversible event reconciliations, review history, permanent venue identity links'))
        db.execute('PRAGMA user_version=5')
        db.commit()
    except Exception:
        db.rollback()
        raise
    return True


def setup(project_root: Path):
    root=Path(project_root).resolve()
    path=root/'instance/db/hendomusic.sqlite3'
    if not path.is_file(): raise FileNotFoundError('Existing Phase 2 database not found')
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    backup=root/'instance/backups';backup.mkdir(parents=True,exist_ok=True)
    before=backup/f'hendomusic_before_phase2e_{stamp}.sqlite3'
    after=backup/f'hendomusic_after_phase2e_{stamp}.sqlite3'
    with storage.open_database(path) as db:
        storage.integrity_check(db)
        storage.backup_database(db,before)
        changed=migrate(db)
        storage.integrity_check(db)
        storage.backup_database(db,after)
        workspaces=db.execute('SELECT COUNT(*) FROM workspaces').fetchone()[0]
        results={'phase':'phase2e_review_workflow','schema_version':db.execute('PRAGMA user_version').fetchone()[0],
                 'migration_applied':changed,'workspaces':workspaces,
                 'event_count':db.execute('SELECT COUNT(*) FROM events').fetchone()[0],
                 'pending_duplicate_suggestions':db.execute("SELECT COUNT(*) FROM event_match_suggestions WHERE status='pending'").fetchone()[0],
                 'integrity':'ok','backup_before':str(before),'backup_after':str(after)}
    report=root/'instance/reports';report.mkdir(parents=True,exist_ok=True)
    filename=report/f'phase2e_setup_{stamp}.json'
    filename.write_text(json.dumps(results,indent=2)+'\n',encoding='utf8')
    results['report_path']=str(filename)
    return results


def workspace(db,workspace_id=None):
    if workspace_id is None:
        result=db.execute('SELECT id,start_date,end_date FROM workspaces ORDER BY id DESC LIMIT 1').fetchone()
    else:
        result=db.execute('SELECT id,start_date,end_date FROM workspaces WHERE id=?',(workspace_id,)).fetchone()
    if not result:raise ValueError('Workspace does not exist')
    return {'id':result[0],'start_date':result[1],'end_date':result[2]}


def _require_event(db,workspace_id,event_id):
    row=db.execute('''SELECT we.review_state,e.title,e.event_date,e.venue_id,e.advertised_venue,e.revision
       FROM workspace_events we JOIN events e ON we.event_id=e.id
       WHERE we.workspace_id=? AND we.event_id=?''',(workspace_id,event_id)).fetchone()
    if not row:raise ValueError('Event is not in the selected workspace')
    return {'state':row[0],'title':row[1],'date':row[2], 'venue_id':row[3], 'venue_name':row[4], 'revision':row[5]}


def _absorbed(db,event_id):
    return bool(db.execute('SELECT 1 FROM event_reconciliations WHERE absorbed_event_id=? AND reversed_at_utc IS NULL',(event_id,)).fetchone())


def review_event(db,workspace_id,event_id,decision,actor='local_user'):
    """Keep, exclude, or reopen a suspicious event; no actual event rows deleted."""
    if decision not in ('confirmed','excluded','needs_review'):raise ValueError('Unsupported review action')
    with db:
        event=_require_event(db,workspace_id,event_id)
        if _absorbed(db,event_id):raise ValueError('This event was absorbed into another event. Undo the merge first.')
        prior=event['state']
        if prior==decision:return {'event_id':event_id,'review_state':decision,'changed':False}
        db.execute('UPDATE workspace_events SET review_state=? WHERE workspace_id=? AND event_id=?',
                   (decision,workspace_id,event_id))
        aid=db.execute('''INSERT INTO event_review_actions(workspace_id,event_id,old_state,new_state,actor,created_at_utc)
          VALUES(?,?,?,?,?,?)''',(workspace_id,event_id,prior,decision,actor,storage.utc_now())).lastrowid
    return {'event_id':event_id,'review_state':decision,'changed':True,'action_id':aid}



def review_events_bulk(db,workspace_id,event_ids,decision,actor='local_user'):
    """Commit a selected batch together, or make no changes if any selection is invalid."""
    if decision not in ('confirmed','excluded'):raise ValueError('Bulk actions support Keep or Exclude only')
    if not isinstance(event_ids,list) or len(event_ids)>150:raise ValueError('Select at most 150 events')
    unique=list(dict.fromkeys(event_ids))
    if not unique:raise ValueError('Select at least one event')
    with db:
        changes=[]
        for eid in unique:
            old=_require_event(db,workspace_id,eid)['state']
            if _absorbed(db,eid):raise ValueError('An absorbed event is selected; undo its merge first')
            if old!=decision:changes.append((eid,old))
        now=storage.utc_now()
        for eid,old in changes:
            db.execute('UPDATE workspace_events SET review_state=? WHERE workspace_id=? AND event_id=?',
                       (decision,workspace_id,eid))
            db.execute('INSERT INTO event_review_actions (workspace_id,event_id,old_state,new_state,actor,created_at_utc) VALUES(?,?,?,?,?,?)',
                       (workspace_id,eid,old,decision,actor,now))
    return {'workspace_id':workspace_id,'selected':len(unique),'changed':len(changes),'decision':decision}

def undo_event_review(db,action_id,actor='local_user'):
    with db:
        row=db.execute('''SELECT workspace_id,event_id,old_state,new_state,undone_at_utc FROM event_review_actions
                         WHERE id=?''',(action_id,)).fetchone()
        if not row:raise ValueError('Review history action not found')
        wid,eid,old,new,undone=row
        if undone:raise ValueError('This review action was already undone')
        if db.execute('SELECT 1 FROM event_review_actions WHERE id>? AND workspace_id=? AND event_id=? AND undone_at_utc IS NULL',(action_id,wid,eid)).fetchone():
            raise ValueError('A newer event decision exists; undo it first')
        if _absorbed(db,eid):raise ValueError('Undo the duplicate merge first')
        current=_require_event(db,wid,eid)['state']
        if current!=new:raise ValueError('Event was reviewed again; undo the newer decision first')
        db.execute('UPDATE workspace_events SET review_state=? WHERE workspace_id=? AND event_id=?',(old,wid,eid))
        db.execute('UPDATE event_review_actions SET undone_at_utc=? WHERE id=?',(storage.utc_now(),action_id))
    return {'event_id':eid,'review_state':old}


def _sources(db,event_id):
    return [dict(zip(('observation_id','source_key','raw_text','warnings'),r)) for r in db.execute('''
      SELECT o.id,o.source_key,json_extract(o.payload_json,'$.raw_text'),
             COALESCE(r.warnings_json,'[]')
      FROM event_observations eo JOIN observations o ON o.id=eo.observation_id
      LEFT JOIN observation_resolutions r ON r.observation_id=o.id
      WHERE eo.event_id=? ORDER BY o.source_key,o.id''',(event_id,))]


def event_detail(db,event_id):
    row=db.execute('''SELECT e.id,e.title,e.event_date,e.start_time,e.end_time,
         e.advertised_venue,e.venue_id,e.event_url,e.artwork_url,e.image_preference,e.description,e.revision,
         v.display_name FROM events e LEFT JOIN venues v ON e.venue_id=v.id WHERE e.id=?''',(event_id,)).fetchone()
    if not row:raise ValueError('Event not found')
    names=('id','title','date','start','end','venue','venue_id','event_url','artwork_url','image_preference','description','revision','venue_display_name')
    info=dict(zip(names,row))
    if db.execute('PRAGMA user_version').fetchone()[0]>=7:
        acts_sql='''SELECT a.advertised_name,a.artist_id,COALESCE(NULLIF(can.display_name,''),ar.original_name),
            COALESCE(NULLIF(can.website_url,''),ar.website_url),a.link_override FROM event_acts a
            LEFT JOIN artists ar ON ar.id=a.artist_id
            LEFT JOIN artist_identity_redirects red ON red.source_artist_id=a.artist_id
            LEFT JOIN artists can ON can.id=red.canonical_artist_id
            WHERE a.event_id=? ORDER BY a.position'''
    else:
        acts_sql='''SELECT a.advertised_name,a.artist_id,ar.original_name,ar.website_url,a.link_override FROM event_acts a
                   LEFT JOIN artists ar ON ar.id=a.artist_id WHERE a.event_id=? ORDER BY a.position'''
    info['acts']=[dict(zip(('name','artist_id','artist_name','website','link_override'),r)) for r in db.execute(acts_sql,(event_id,))]
    info['observations']=_sources(db,event_id)
    return info


def reconcile(db,workspace_id,suggestion_id,keeper_id,actor='local_user'):
    """Confirm an exact pair from the suggestion queue; reversible; no raw source deletion.

    The keeper stays published; the absorbed event remains intact and excluded.
    All observation references and resolutions are moved to the keeper and can be restored.
    Original acts, event artwork, descriptions and links remain on both event records.
    """
    with db:
        proposal=db.execute('''SELECT left_event_id,right_event_id,status FROM event_match_suggestions WHERE id=?''',
                            (suggestion_id,)).fetchone()
        if not proposal:raise ValueError('Duplicate suggestion no longer exists')
        left,right,old_status=proposal
        if old_status=='different':raise ValueError('This pair was rejected as different. Reopen it before merging.')
        if keeper_id not in (left,right):raise ValueError('Keeper must be one of the suggested events')
        absorbed=right if keeper_id==left else left
        keeper=_require_event(db,workspace_id,keeper_id)
        source=_require_event(db,workspace_id,absorbed)
        if keeper['date']!=source['date']:raise ValueError('Events on different dates cannot be merged')
        if keeper['state']=='excluded':raise ValueError('Cannot keep an excluded event')
        if _absorbed(db,keeper_id) or _absorbed(db,absorbed):raise ValueError('An event was already absorbed; review the current canonical event first')
        if db.execute('''SELECT 1 FROM event_reconciliations
                         WHERE keeper_event_id=? AND absorbed_event_id=? AND reversed_at_utc IS NULL''',
                         (keeper_id,absorbed)).fetchone():raise ValueError('These events are already merged')
        current_obs=db.execute('SELECT observation_id FROM event_observations WHERE event_id=?',(absorbed,)).fetchall()
        moved_ids=[r[0] for r in current_obs]
        resolutions=[]
        for oid in moved_ids:
            r=db.execute('SELECT event_id,venue_id,disposition,warnings_json,matched_at_utc FROM observation_resolutions WHERE observation_id=?',(oid,)).fetchone()
            if r:resolutions.append({'observation_id':oid,'row':list(r)})
        states=[list(r) for r in db.execute('SELECT workspace_id,review_state,created_at_utc FROM workspace_events WHERE event_id=?',(absorbed,))]
        # Link observations to the keeper and preserve their original IDs; do not touch source payloads.
        added_to_keeper=[]
        for oid in moved_ids:
            did=db.execute('INSERT OR IGNORE INTO event_observations(event_id,observation_id) VALUES(?,?)',(keeper_id,oid))
            if did.rowcount:added_to_keeper.append(oid)
            db.execute('UPDATE observation_resolutions SET event_id=? WHERE observation_id=?',(keeper_id,oid))
        db.execute('DELETE FROM event_observations WHERE event_id=?',(absorbed,))
        db.execute("UPDATE workspace_events SET review_state='excluded' WHERE event_id=?",(absorbed,))
        db.execute("UPDATE workspace_events SET review_state='confirmed' WHERE workspace_id=? AND event_id=?",(workspace_id,keeper_id))
        db.execute("UPDATE event_match_suggestions SET status='same',reviewed_at_utc=? WHERE id=?",(storage.utc_now(),suggestion_id))
        undo={'absorbed_observations':moved_ids,'added_to_keeper':added_to_keeper,'resolutions':resolutions,
              'absorbed_workspace_states':states,'keeper_prior_review_state':keeper['state'],
              'suggestion_prior_status':old_status}
        action=db.execute('''INSERT INTO event_reconciliations
          (workspace_id,keeper_event_id,absorbed_event_id,suggestion_id,original_json,actor,created_at_utc)
          VALUES(?,?,?,?,?,?,?)''',
          (workspace_id,keeper_id,absorbed,suggestion_id,json.dumps(undo,ensure_ascii=False),actor,storage.utc_now())).lastrowid
    return {'action_id':action,'keeper_event_id':keeper_id,'absorbed_event_id':absorbed,
            'linked_observations':len(moved_ids),'removed_events':0}


def undo_reconciliation(db,action_id,actor='local_user'):
    with db:
        row=db.execute('''SELECT workspace_id,keeper_event_id,absorbed_event_id,suggestion_id,
              original_json,reversed_at_utc FROM event_reconciliations WHERE id=?''',(action_id,)).fetchone()
        if not row:raise ValueError('Merge action not found')
        wid,keeper,absorbed,sid,raw,reversed_at=row
        if reversed_at:raise ValueError('Merge already reversed')
        original=json.loads(raw)
        # Do not undo if any source observation was subsequently rematched to another event.
        for oid in original['absorbed_observations']:
            resolved=db.execute('SELECT event_id FROM observation_resolutions WHERE observation_id=?',(oid,)).fetchone()
            if resolved and resolved[0]!=keeper:raise ValueError('Observation was reassigned later; cannot safely undo')
        for oid in original['absorbed_observations']:
            db.execute('INSERT OR IGNORE INTO event_observations(event_id,observation_id) VALUES(?,?)',(absorbed,oid))
        for oid in original['added_to_keeper']:
            db.execute('DELETE FROM event_observations WHERE event_id=? AND observation_id=?',(keeper,oid))
        for old in original['resolutions']:
            eid,vid,disposition,warnings,at=old['row']
            db.execute('''UPDATE observation_resolutions SET event_id=?,venue_id=?,disposition=?,warnings_json=?,matched_at_utc=?
                           WHERE observation_id=?''',(eid,vid,disposition,warnings,at,old['observation_id']))
        for ws,state,_ in original['absorbed_workspace_states']:
            db.execute('UPDATE workspace_events SET review_state=? WHERE workspace_id=? AND event_id=?',(state,ws,absorbed))
        db.execute('UPDATE workspace_events SET review_state=? WHERE workspace_id=? AND event_id=?',
                   (original['keeper_prior_review_state'],wid,keeper))
        db.execute('UPDATE event_match_suggestions SET status=?,reviewed_at_utc=NULL WHERE id=?',
                   (original['suggestion_prior_status'],sid))
        db.execute('UPDATE event_reconciliations SET reversed_at_utc=? WHERE id=?',(storage.utc_now(),action_id))
    return {'action_id':action_id,'restored_event_id':absorbed}


def canonical_venue(db,venue_id):
    seen=set();current=venue_id
    while current and current not in seen:
        seen.add(current)
        row=db.execute('SELECT canonical_venue_id FROM venue_redirects WHERE source_venue_id=?',(current,)).fetchone()
        if not row:return current
        current=row[0]
    raise ValueError('Venue identity links contain a cycle')


def confirm_venue(db,canonical_id,alias_text='',source_id='',event_id='',actor='local_user'):
    """Confirm a spelling / identity, retaining all prior venue records and evidence."""
    alias_text=(alias_text or '').strip()[:200]
    with db:
        if not db.execute('SELECT 1 FROM venues WHERE id=?',(canonical_id,)).fetchone():
            raise ValueError('Selected canonical venue not found')
        target=canonical_venue(db,canonical_id)
        if source_id:
            if not db.execute('SELECT 1 FROM venues WHERE id=?',(source_id,)).fetchone():
                raise ValueError('Alternate venue not found')
            if not alias_text:
                alias_text=db.execute('SELECT source_name FROM venues WHERE id=?',(source_id,)).fetchone()[0]
        if not alias_text:raise ValueError('Enter the advertised venue name')
        key=normalize_name(alias_text)
        if len(key)<2:raise ValueError('Venue alias is too short')
        existing=db.execute('''SELECT DISTINCT venue_id FROM venue_aliases
            WHERE normalized_text=? AND review_status='confirmed' ''',(key,)).fetchall()
        if any(canonical_venue(db,r[0])!=target for r in existing):
            raise ValueError('This name is already confirmed for another venue; resolve the conflict first')
        prior_redirect=None;new_redirect=False
        if source_id and source_id!=target:
            if canonical_venue(db,target)==source_id:raise ValueError('Circular venue link rejected')
            row=db.execute('SELECT canonical_venue_id FROM venue_redirects WHERE source_venue_id=?',(source_id,)).fetchone()
            if row and canonical_venue(db,row[0])!=target:
                raise ValueError('This venue already redirects to a different venue')
            prior_redirect=list(row) if row else None
            if not row:
                db.execute('''INSERT INTO venue_redirects(source_venue_id,canonical_venue_id,created_at_utc,actor)
                  VALUES(?,?,?,?)''',(source_id,target,storage.utc_now(),actor))
                new_redirect=True
        row=db.execute('SELECT id,review_status FROM venue_aliases WHERE venue_id=? AND normalized_text=?',(target,key)).fetchone()
        inserted=None;prior_alias_status=row[1] if row else None
        if row:
            if row[1]!='confirmed':
                db.execute("UPDATE venue_aliases SET review_status='confirmed' WHERE id=?",(row[0],))
        else:
            inserted=db.execute('''INSERT INTO venue_aliases(venue_id,alias_text,normalized_text,review_status,origin)
                VALUES(?,?,?,?,?)''',(target,alias_text,key,'confirmed','manager_review')).lastrowid
        old_venue=None;updated_revision=None
        if event_id:
            ev=db.execute('SELECT venue_id,revision FROM events WHERE id=?',(event_id,)).fetchone()
            if not ev:raise ValueError('Event no longer exists')
            old_venue,old_revision=ev
            if old_venue not in (None,source_id,target):
                raise ValueError('Event references a different venue; review it manually')
            if old_venue!=target:
                result=db.execute('''UPDATE events SET venue_id=?,revision=revision+1,updated_at_utc=?
                    WHERE id=? AND revision=?''',(target,storage.utc_now(),event_id,old_revision))
                if result.rowcount!=1:raise ValueError('Event was edited; reload the page')
                updated_revision=old_revision+1
                db.execute('UPDATE observation_resolutions SET venue_id=? WHERE event_id=?',(target,event_id))
        aid=db.execute('''INSERT INTO venue_review_actions
           (source_venue_id,canonical_venue_id,alias_text,alias_norm,prior_redirect_json,inserted_alias_id,
            existing_alias_id,prior_alias_status,event_id,prior_event_venue_id,updated_event_revision,actor,created_at_utc)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',(source_id or None,target,alias_text,key,
             json.dumps(prior_redirect),inserted,row[0] if row else None,prior_alias_status,
             event_id or None,old_venue,updated_revision,actor,storage.utc_now())).lastrowid
    return {'action_id':aid,'canonical_venue_id':target,'alias':alias_text,'source_venue_id':source_id}


def undo_venue(db,action_id):
    with db:
        data=db.execute('''SELECT source_venue_id,canonical_venue_id,inserted_alias_id,existing_alias_id,
              prior_alias_status,prior_redirect_json,event_id,prior_event_venue_id,updated_event_revision,undone_at_utc
              FROM venue_review_actions WHERE id=?''',(action_id,)).fetchone()
        if not data:raise ValueError('Venue action not found')
        source,target,inserted,existing,prior_status,prior_redirect,event_id,old_venue,updated_revision,undone=data
        if undone:raise ValueError('Venue action already undone')
        if source and source!=target and prior_redirect=='null':
            current_redirect=db.execute('SELECT canonical_venue_id,actor FROM venue_redirects WHERE source_venue_id=?',(source,)).fetchone()
            if current_redirect and current_redirect[1]=='legacy_identity_finalization':
                raise ValueError('Venue identity consolidated during final migration; use the pre-migration backup to reverse it')
        later=db.execute('''SELECT 1 FROM venue_review_actions WHERE id>? AND undone_at_utc IS NULL AND
                  (alias_norm=(SELECT alias_norm FROM venue_review_actions WHERE id=?)
                   OR (source_venue_id=? AND ? IS NOT NULL))''',
                 (action_id,action_id,source,source)).fetchone()
        if later:raise ValueError('A newer venue decision depends on this alias; undo it first')
        if event_id and updated_revision is not None:
            current=db.execute('SELECT venue_id,revision FROM events WHERE id=?',(event_id,)).fetchone()
            if current!=(target,updated_revision):raise ValueError('Event was edited after this venue match; cannot safely undo')
            db.execute('UPDATE events SET venue_id=?,revision=revision+1,updated_at_utc=? WHERE id=?',
                      (old_venue,storage.utc_now(),event_id))
            db.execute('UPDATE observation_resolutions SET venue_id=? WHERE event_id=?',(old_venue,event_id))
        if inserted:
            db.execute('DELETE FROM venue_aliases WHERE id=?',(inserted,))
        elif existing and prior_status:
            db.execute('UPDATE venue_aliases SET review_status=? WHERE id=?',(prior_status,existing))
        if source and source!=target and prior_redirect=='null':
            db.execute('DELETE FROM venue_redirects WHERE source_venue_id=? AND canonical_venue_id=?',(source,target))
        db.execute('UPDATE venue_review_actions SET undone_at_utc=? WHERE id=?',(storage.utc_now(),action_id))
    return {'action_id':action_id,'restored_venue_id':old_venue}
