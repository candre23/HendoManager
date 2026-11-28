"""Deferred artist research and reversible multi-performer splitting."""
from __future__ import annotations
import datetime as dt
import json
import re
import sqlite3
import uuid
from pathlib import Path

from . import storage, event_extension
from .canonical import normalize_name
from .event_reconciliation import workspace
from .catalog_metadata import workspace_catalog

VERSION=10


def migrate(db:sqlite3.Connection)->bool:
    version=db.execute('PRAGMA user_version').fetchone()[0]
    if version in (VERSION,11,12,13):return False
    if version!=9:raise ValueError(f'Phase 2J requires schema 9, found {version}')
    if db.in_transaction:raise RuntimeError('Cannot migrate with a transaction open')
    storage.integrity_check(db)
    with db:
        db.execute('''CREATE TABLE workspace_artist_triage (
            workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
            name_key TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('new_research_later')),
            updated_at_utc TEXT NOT NULL,
            PRIMARY KEY(workspace_id,name_key))''')
        db.execute('''CREATE TABLE workspace_artist_triage_actions (
            id INTEGER PRIMARY KEY,
            workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
            name_key TEXT NOT NULL,
            old_status TEXT,
            new_status TEXT,
            created_at_utc TEXT NOT NULL,
            undone_at_utc TEXT)''')
        db.execute('''CREATE TABLE workspace_artist_act_splits (
            id INTEGER PRIMARY KEY,
            workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
            event_id TEXT NOT NULL REFERENCES events(id),
            original_act_id TEXT NOT NULL,
            original_name TEXT NOT NULL,
            before_acts_json TEXT NOT NULL,
            before_event_types TEXT NOT NULL,
            before_revision INTEGER NOT NULL,
            after_revision INTEGER NOT NULL,
            new_act_ids_json TEXT NOT NULL,
            created_at_utc TEXT NOT NULL,
            undone_at_utc TEXT)''')
        db.execute('INSERT INTO schema_migrations(version,applied_at_utc,description) VALUES (?,?,?)',
                   (VERSION,storage.utc_now(),'Deferred-new-artist triage and reversible individual-act splitting'))
        db.execute('PRAGMA user_version=10')
    storage.integrity_check(db)
    return True


def setup(project_root):
    root=Path(project_root).resolve(); dbpath=root/'instance/db/hendomusic.sqlite3'
    if not dbpath.is_file():raise FileNotFoundError(dbpath)
    backupdir=root/'instance/backups';backupdir.mkdir(parents=True,exist_ok=True)
    reports=root/'instance/reports';reports.mkdir(parents=True,exist_ok=True)
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    with storage.open_database(dbpath) as db:
        before=backupdir/f'hendomusic_before_phase2j_{stamp}.sqlite3'
        storage.backup_database(db,before)
        applied=migrate(db)
        after=backupdir/f'hendomusic_after_phase2j_{stamp}.sqlite3'
        storage.backup_database(db,after)
        result={'phase':'phase2j_artist_workflow','schema_version':db.execute('PRAGMA user_version').fetchone()[0],
                'migration_applied':applied,'integrity':storage.integrity_check(db),
                'backup_before':str(before),'backup_after':str(after)}
    filename=reports/f'phase2j_setup_{stamp}.json'
    filename.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    return {**result,'report_path':str(filename)}


def deferred_names(db,wid):
    if db.execute('PRAGMA user_version').fetchone()[0]<10:return set()
    return {key for (key,) in db.execute("SELECT name_key FROM workspace_artist_triage WHERE workspace_id=? AND status='new_research_later'",(wid,))}


def _validate_name_in_workspace(db,wid,name):
    workspace(db,wid)
    key=normalize_name(name)
    if not key:raise ValueError('Artist name cannot be empty')
    items=workspace_catalog(db,wid)['unlinked_acts']
    if key not in items:raise ValueError('This name is no longer unmatched in the workspace; reload')
    return key


def defer_new_artist(db,wid,name):
    key=_validate_name_in_workspace(db,wid,name)
    when=storage.utc_now()
    with db:
        old=db.execute('SELECT status FROM workspace_artist_triage WHERE workspace_id=? AND name_key=?',(wid,key)).fetchone()
        if old and old[0]=='new_research_later':return {'status':'already_deferred','key':key}
        db.execute('''INSERT INTO workspace_artist_triage(workspace_id,name_key,status,updated_at_utc)
           VALUES(?,?,?,?) ON CONFLICT(workspace_id,name_key)
           DO UPDATE SET status=excluded.status,updated_at_utc=excluded.updated_at_utc''',
           (wid,key,'new_research_later',when))
        action=db.execute('''INSERT INTO workspace_artist_triage_actions
            (workspace_id,name_key,old_status,new_status,created_at_utc)
            VALUES(?,?,?,?,?)''',(wid,key,old[0] if old else None,'new_research_later',when)).lastrowid
    return {'status':'new_research_later','key':key,'action_id':action}


def undo_defer(db,action_id):
    with db:
        rec=db.execute('''SELECT workspace_id,name_key,old_status,new_status,undone_at_utc
            FROM workspace_artist_triage_actions WHERE id=?''',(action_id,)).fetchone()
        if not rec or rec[4]:raise ValueError('Classification not found or already undone')
        wid,key,old,new,_=rec
        now=db.execute('SELECT status FROM workspace_artist_triage WHERE workspace_id=? AND name_key=?',(wid,key)).fetchone()
        if (now[0] if now else None)!=new:raise ValueError('Classification changed since this action; cannot undo')
        if old is None:db.execute('DELETE FROM workspace_artist_triage WHERE workspace_id=? AND name_key=?',(wid,key))
        else:db.execute('UPDATE workspace_artist_triage SET status=?,updated_at_utc=? WHERE workspace_id=? AND name_key=?',
                        (old,storage.utc_now(),wid,key))
        db.execute('UPDATE workspace_artist_triage_actions SET undone_at_utc=? WHERE id=?',(storage.utc_now(),action_id))
    return {'undone':action_id}



def return_to_matching(db,wid,name):
    """Reopen a still-unmatched name from final metadata review for human matching.

    Only reverses the *defer as new* classification. Never changes any artist,
    event or performer association, and never automatically splits a lineup.
    """
    workspace(db,wid)
    key=normalize_name(name)
    # A human can reopen a deliberately skipped name without a separate unskip.
    skipped=db.execute("SELECT 1 FROM metadata_workspace_skips WHERE workspace_id=? AND category='artist' AND item_key=?",(wid,key)).fetchone()
    if skipped:
        active=db.execute("""SELECT a.advertised_name FROM event_acts a JOIN workspace_events w ON w.event_id=a.event_id
            WHERE w.workspace_id=? AND w.review_state!='excluded' AND a.artist_id IS NULL
            AND NOT EXISTS(SELECT 1 FROM event_reconciliations r WHERE r.absorbed_event_id=a.event_id AND r.reversed_at_utc IS NULL)""",(wid,)).fetchall()
        if not any(normalize_name(row[0])==key for row in active):raise ValueError('No active unmatched appearances remain; use linked event recovery.')
        with db:db.execute("DELETE FROM metadata_workspace_skips WHERE workspace_id=? AND category='artist' AND item_key=?",(wid,key))
    key=_validate_name_in_workspace(db,wid,name)
    old=db.execute("""SELECT status FROM workspace_artist_triage
                      WHERE workspace_id=? AND name_key=?""",(wid,key)).fetchone()
    if old:
        action=db.execute("""SELECT id FROM workspace_artist_triage_actions
           WHERE workspace_id=? AND name_key=? AND undone_at_utc IS NULL
           AND new_status=? ORDER BY id DESC LIMIT 1""",(wid,key,old[0])).fetchone()
        if action:
            # Use the existing guarded undo, which records the reversal in
            # history instead of silently erasing a user's earlier decision.
            undo_defer(db,action[0])
        else:
            # Old workspaces can contain deferred names with no action record.
            # Permit the human to reopen those as well, with an audit entry.
            with db:
                db.execute("""DELETE FROM workspace_artist_triage
                   WHERE workspace_id=? AND name_key=?""",(wid,key))
                db.execute("""INSERT INTO workspace_artist_triage_actions
                   (workspace_id,name_key,old_status,new_status,created_at_utc)
                   VALUES(?,?,?,NULL,?)""",(wid,key,old[0],storage.utc_now()))
    if key in deferred_names(db,wid):
        raise ValueError('Could not return this artist to quick matching; reload')
    return {'name_key':key,'occurrences':len(workspace_catalog(db,wid)['unlinked_acts'][key])}


def suggested_parts(name):
    """UI convenience only. Never split automatically at import time."""
    s=str(name or '').strip()
    # First trim only clear guest-billing introductory words.
    s=re.sub(r'^\s*(?:with|w/|featuring|feat\.?|special guests?:)\s+', '', s,flags=re.I)
    bits=re.split(r'\s*(?://|\s+\+\s+|\s+&\s+|\s+and\s+)\s*',s,flags=re.I)
    return [x.strip() for x in bits if x.strip()][:12]


def _checked_parts(lines):
    parts=[line.strip() for line in str(lines or '').splitlines() if line.strip()]
    if not 2<=len(parts)<=12:raise ValueError('Enter 2 to 12 individual performer names, one per line')
    if any(len(x)>200 or '\x00' in x for x in parts):raise ValueError('Invalid performer name (200 characters maximum)')
    keys=[normalize_name(x) for x in parts]
    if not all(keys) or len(set(keys))!=len(keys):raise ValueError('Enter distinct, nonempty performer names')
    return parts


def _event_acts(db,event_id):
    return db.execute('''SELECT id,position,advertised_name,artist_id,link_override,title_start,title_end,featured_image
                  FROM event_acts WHERE event_id=? ORDER BY position,id''',(event_id,)).fetchall()


def _span(title,name):
    found=list(re.finditer(r'(?<!\w)'+re.escape(name)+r'(?!\w)',title,re.I))
    return found[0].span() if len(found)==1 else (None,None)


def split_act(db,wid,act_id,names,expected_revision):
    """Split only an *unmatched* advertised act. Preserve title, other acts and provenance."""
    workspace(db,wid);parts=_checked_parts(names)
    record=db.execute('''SELECT ea.id,ea.event_id,ea.advertised_name,ea.artist_id,e.revision,e.title,e.event_type_json
          FROM event_acts ea JOIN events e ON e.id=ea.event_id
          JOIN workspace_events w ON w.event_id=e.id AND w.workspace_id=?
          WHERE ea.id=? AND w.review_state!='excluded' AND NOT EXISTS
          (SELECT 1 FROM event_reconciliations r WHERE r.absorbed_event_id=e.id AND r.reversed_at_utc IS NULL)''',(wid,act_id)).fetchone()
    if not record:raise ValueError('Event act is unavailable in this workspace')
    _,eid,original_name,artist_id,revision,title,types=record
    if artist_id is not None:raise ValueError('This act is already matched. Unlink it in the event editor first.')
    if revision!=expected_revision:raise ValueError('Event changed since opening; reload before splitting')
    prior=_event_acts(db,eid)
    if len(prior)+len(parts)-1>event_extension.MAX_ACTS:raise ValueError('Too many performers for one event')
    target=next((i for i,row in enumerate(prior) if row[0]==act_id),None)
    if target is None:raise ValueError('Act was not found')
    if prior[target][7]:raise ValueError('A featured image is assigned to the combined act; change this in the event editor first')
    if prior[target][4]:raise ValueError('This combined act has a direct URL. Edit its link in the event editor before splitting, to avoid assigning it to the wrong performer.')
    when=storage.utc_now();newids=[]
    before=event_extension.snapshot(db,eid)
    with db:
        # Revision and act state are validated before entering transaction;
        # BEGIN IMMEDIATE locks the writer while performing the revision check.
        fresh=db.execute('SELECT revision FROM events WHERE id=?',(eid,)).fetchone()
        if not fresh or fresh[0]!=revision:raise ValueError('Event was updated concurrently')
        # Renumber all act positions temporarily to keep the ordering deterministic.
        db.execute('UPDATE event_acts SET position=position+1000 WHERE event_id=?',(eid,))
        updated=[]
        for i,row in enumerate(prior):
            if i!=target:updated.append((row[0],row[2],row[3],row[4],row[5],row[6],row[7]));continue
            for j,name in enumerate(parts):
                aid=act_id if j==0 else str(uuid.uuid4())
                if j:newids.append(aid)
                start,end=_span(title,name)
                updated.append((aid,name,None,'',start,end,0))
        for pos,(aid,name,artist,url,start,end,featured) in enumerate(updated,1):
            if aid==act_id:
                db.execute('''UPDATE event_acts SET position=?,advertised_name=?,artist_id=NULL,link_override='',
                    title_start=?,title_end=?,featured_image=0 WHERE id=?''',(pos,name,start,end,aid))
            elif aid in newids:
                db.execute('''INSERT INTO event_acts(id,event_id,position,advertised_name,artist_id,link_override,title_start,title_end,featured_image)
                   VALUES(?,?,?,?,?,?,?,?,?)''',(aid,eid,pos,name,None,'',start,end,0))
            else:db.execute('UPDATE event_acts SET position=? WHERE id=?',(pos,aid))
        try:tags=json.loads(types or '[]')
        except (ValueError,TypeError):tags=[]
        if len(updated)>1 and 'multi_act' not in tags:tags.append('multi_act')
        db.execute('UPDATE events SET event_type_json=?,revision=revision+1,updated_at_utc=? WHERE id=? AND revision=?',
                   (json.dumps(tags),when,eid,revision))
        after=event_extension.snapshot(db,eid)
        db.execute('''INSERT INTO event_edit_history(event_id,revision_before,revision_after,action,
               before_json,after_json,actor,changed_at_utc) VALUES(?,?,?,?,?,?,?,?)''',
            (eid,revision,revision+1,'updated',json.dumps(before,ensure_ascii=False),json.dumps(after,ensure_ascii=False),'split_act',when))
        action=db.execute('''INSERT INTO workspace_artist_act_splits(workspace_id,event_id,original_act_id,original_name,
              before_acts_json,before_event_types,before_revision,after_revision,new_act_ids_json,created_at_utc)
              VALUES(?,?,?,?,?,?,?,?,?,?)''',
              (wid,eid,act_id,original_name,json.dumps(prior,ensure_ascii=False),types,revision,revision+1,
               json.dumps(newids),when)).lastrowid
        # The pre-split combined name is no longer active, but its triage
        # decision remains in history in case the split is undone.
    return {'event_id':eid,'split_id':action,'parts':parts,'new_ids':newids}


def undo_split(db,split_id):
    with db:
        r=db.execute('''SELECT workspace_id,event_id,original_act_id,before_acts_json,before_event_types,
              before_revision,after_revision,new_act_ids_json,undone_at_utc
              FROM workspace_artist_act_splits WHERE id=?''',(split_id,)).fetchone()
        if not r or r[-1]:raise ValueError('Split not found or already undone')
        wid,eid,original,prior_json,types,revision,after,newids_json,_=r
        if db.execute('SELECT revision FROM events WHERE id=?',(eid,)).fetchone()!=(after,):
            raise ValueError('Event changed since split; cannot undo without losing edits')
        prior=json.loads(prior_json);newids=json.loads(newids_json)
        for aid in newids:
            current=db.execute('SELECT artist_id FROM event_acts WHERE id=? AND event_id=?',(aid,eid)).fetchone()
            if current is None or current[0]:raise ValueError('Split act was matched or removed; cannot undo')
        now=storage.utc_now()
        before=event_extension.snapshot(db,eid)
        for aid in newids:db.execute('DELETE FROM event_acts WHERE id=? AND event_id=?',(aid,eid))
        db.execute('UPDATE event_acts SET position=position+1000 WHERE event_id=?',(eid,))
        for row in prior:
            aid,pos,name,artist,url,start,end,featured=row
            updated=db.execute('''UPDATE event_acts SET position=?,advertised_name=?,artist_id=?,link_override=?,
               title_start=?,title_end=?,featured_image=? WHERE id=? AND event_id=?''',
               (pos,name,artist,url,start,end,featured,aid,eid))
            if updated.rowcount!=1:raise ValueError('Original act changed, cannot undo')
        db.execute('UPDATE events SET event_type_json=?,revision=revision+1,updated_at_utc=? WHERE id=?',
                   (types,now,eid))
        db.execute('UPDATE workspace_artist_act_splits SET undone_at_utc=? WHERE id=?',(now,split_id))
        after_snapshot=event_extension.snapshot(db,eid)
        db.execute('''INSERT INTO event_edit_history(event_id,revision_before,revision_after,action,
               before_json,after_json,actor,changed_at_utc) VALUES(?,?,?,?,?,?,?,?)''',
               (eid,after,after+1,'updated',json.dumps(before,ensure_ascii=False),json.dumps(after_snapshot,ensure_ascii=False),'undo_split_act',now))
    return {'undone':split_id,'event_id':eid,'workspace_id':wid}
