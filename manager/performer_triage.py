"""Classification of missing metadata and non-performer event descriptions."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import sqlite3

from . import storage, event_extension
from .canonical import normalize_name
from .event_reconciliation import workspace
from .catalog_metadata import workspace_catalog, workspace_rows, create_workspace_artist_v8, save_catalog_v8
from .artist_matching import match_workspace_name

VERSION = 11


def migrate(db: sqlite3.Connection) -> bool:
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if version in (VERSION,12,13):
        return False
    if version != 10:
        raise ValueError(f'Phase 2L requires schema 10, found {version}')
    if db.in_transaction:
        raise RuntimeError('Close pending transactions before migration')
    storage.integrity_check(db)
    with db:
        db.execute('''CREATE TABLE non_performer_labels (
            name_key TEXT PRIMARY KEY,
            advertised_name TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT 'event_description',
            created_at_utc TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)))''')
        db.execute('''CREATE TABLE workspace_non_performer_actions (
            id INTEGER PRIMARY KEY,
            workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
            name_key TEXT NOT NULL REFERENCES non_performer_labels(name_key),
            advertised_name TEXT NOT NULL,
            prior_active INTEGER,
            removed_acts_json TEXT NOT NULL,
            event_revisions_json TEXT NOT NULL,
            created_at_utc TEXT NOT NULL,
            undone_at_utc TEXT)''')
        db.execute('''INSERT INTO schema_migrations(version,applied_at_utc,description) VALUES(?,?,?)''',
                   (VERSION,storage.utc_now(),'Unknown real performers and reversible false-performer filtering'))
        db.execute('PRAGMA user_version=11')
    storage.integrity_check(db)
    return True


def setup(project_root):
    root=Path(project_root).resolve()
    path=root/'instance/db/hendomusic.sqlite3'
    if not path.is_file(): raise FileNotFoundError(path)
    reports=root/'instance/reports'; reports.mkdir(parents=True,exist_ok=True)
    backups=root/'instance/backups'; backups.mkdir(parents=True,exist_ok=True)
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    with storage.open_database(path) as db:
        storage.integrity_check(db)
        before=backups/f'hendomusic_before_phase2l_{stamp}.sqlite3'
        storage.backup_database(db,before)
        applied=migrate(db)
        after=backups/f'hendomusic_after_phase2l_{stamp}.sqlite3'
        storage.backup_database(db,after)
        report={'phase':'phase2l_performer_triage','schema_version':db.execute('PRAGMA user_version').fetchone()[0],
                'migration_applied':applied,'database_integrity':storage.integrity_check(db),
                'backup_before':str(before),'backup_after':str(after)}
    outfile=reports/f'phase2l_setup_{stamp}.json'
    outfile.write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    return {**report,'report_path':str(outfile)}


def _unmatched_name(db,wid,name):
    workspace(db,wid)
    key=normalize_name(name)
    if not key:
        raise ValueError('Performer name cannot be empty')
    entries=workspace_catalog(db,wid)['unlinked_acts'].get(key)
    if not entries:
        raise ValueError('No unmatched appearances remain for this name. Reload the page.')
    return key,entries


def confirm_no_metadata(db,wid,name):
    """One-click completion for real artists whose public metadata is absent.

    Prefer a single exact existing identity rather than introducing a second
    canonical record. Existing artist matching/history handles subsequent undo.
    """
    key,occurrences=_unmatched_name(db,wid,name)
    active=db.execute('SELECT id,original_name,display_name,kind_hint FROM artists WHERE catalog_status=\'active\'').fetchall()
    matches=set()
    for aid,original,display,kind in active:
        if kind not in ('likely_artist','unknown'): continue
        if normalize_name(original)==key or normalize_name(display)==key:
            matches.add(aid)
    # A confirmed alias may be the only connection to an existing canonical
    # record, even when neither stored name exactly matches the advertisement.
    for (aid,) in db.execute('''SELECT DISTINCT aa.artist_id FROM artist_aliases aa
               JOIN artists a ON a.id=aa.artist_id
               WHERE aa.normalized_text=? AND aa.review_status='confirmed'
               AND a.catalog_status='active' AND a.kind_hint IN ('likely_artist','unknown')''',(key,)):
        matches.add(aid)
    if len(matches)>1:
        raise ValueError('Several artist records share this name. Match the correct one first.')
    if matches:
        aid=next(iter(matches))
        result=match_workspace_name(db,wid,name,aid)
        row=db.execute('''SELECT display_name,website_url,image_url,style_text,research_status,image_filename,revision
                          FROM artists WHERE id=?''',(aid,)).fetchone()
        if row and row[4]=='unreviewed' and not (row[1] or row[2] or row[3] or row[5]):
            save_catalog_v8(db,'artist',aid,row[6],
                {'research_status':'no_reliable_information_found'},actor='no_metadata_action')
        return {'status':'matched_existing_no_metadata','artist_id':aid,**result}
    # The normal creation path already writes a full undo record and confirmed
    # alias, and makes subsequent appearances resolve to this new record.
    result=create_workspace_artist_v8(db,wid,name,display_name=name,status='no_reliable_information_found',verified_name_override=True)
    return {'status':'created_no_metadata_artist',**result}


def is_non_performer(db,name):
    if db.execute('PRAGMA user_version').fetchone()[0]<11:
        return False
    key=normalize_name(name)
    return bool(key and db.execute('SELECT 1 FROM non_performer_labels WHERE name_key=? AND active=1',(key,)).fetchone())


def _classification_context(db,wid,name):
    """Find active exact-name acts, including those hidden by metadata skips.

    The quick-match catalog intentionally hides skipped names. The proposal
    reviewer must not mistake that UI filter for proof that no acts exist.
    """
    workspace(db,wid)
    key=normalize_name(name)
    if not key:
        raise ValueError('Performer name cannot be empty')
    events=workspace_rows(db,wid)
    ids={row[0] for row in events}
    occurrences=[]
    linked=[]
    if ids:
        # This join avoids the SQLite placeholder limit on large workspaces.
        rows=db.execute('''SELECT a.id,a.event_id,a.advertised_name,a.artist_id
            FROM event_acts a
            JOIN workspace_events we ON we.event_id=a.event_id
            WHERE we.workspace_id=? AND we.review_state!='excluded'
            AND NOT EXISTS (SELECT 1 FROM event_reconciliations m
                            WHERE m.absorbed_event_id=a.event_id AND m.reversed_at_utc IS NULL)''',(wid,))
        for act_id,eid,advertised,aid in rows:
            if eid in ids and normalize_name(advertised)==key:
                if aid is None:
                    occurrences.append((act_id,eid,advertised))
                else:
                    linked.append((act_id,eid,advertised,aid))
    # When the event is already artist-free, require a workspace association
    # before applying a global exact-phrase rule on local reviewer approval.
    grounded=bool(occurrences or linked)
    if not grounded:
        grounded=any(normalize_name(ev[1])==key or
                     (len(key)>=12 and ' '+key+' ' in ' '+normalize_name(ev[1])+' ')
                     for ev in events)
    if not grounded:
        grounded=bool(db.execute('''SELECT 1 FROM workspace_artist_triage
            WHERE workspace_id=? AND name_key=? AND status='new_research_later' ''',(wid,key)).fetchone())
    if not grounded:
        grounded=bool(db.execute('''SELECT 1 FROM metadata_workspace_skips
            WHERE workspace_id=? AND category='artist' AND item_key=?''',(wid,key)).fetchone())
    return key,occurrences,linked,grounded


def classify_not_performer(db,wid,name,*,allow_no_acts=False):
    """Remove false performer links and record a reversible exact-phrase rule.

    The regular quick-match action still requires unmatched acts. A human
    reviewer resolving an agent proposal can also classify an already
    artist-free event, provided the phrase belongs to this workspace.
    """
    key,occurrences,linked,grounded=_classification_context(db,wid,name)
    if len(name)>200:
        raise ValueError('Invalid descriptive phrase')
    if linked:
        raise ValueError('This name is already linked to an artist in this workspace. Undo that artist match before marking it as not a performer.')
    if not occurrences:
        if not allow_no_acts:
            raise ValueError('No unmatched appearances remain for this name. Reload the page.')
        if not grounded:
            raise ValueError('This phrase no longer appears in an active event or deferred-artist queue in this workspace. Review the source event before classifying it.')
    stamp=storage.utc_now()
    db.execute('BEGIN IMMEDIATE')
    try:
        existing=db.execute('SELECT active FROM non_performer_labels WHERE name_key=?',(key,)).fetchone()
        if existing and existing[0]:
            if not occurrences and allow_no_acts:
                db.rollback()
                return {'status':'already_not_performer','action_id':None,'removed_acts':0,
                        'affected_events':0,'name':name}
            raise ValueError('This phrase is already marked as not a performer')
        old_active=existing[0] if existing else None
        snapshots=[];revisions={}
        for act_id,eid,advertised in occurrences:
            row=db.execute('''SELECT id,event_id,position,advertised_name,artist_id,link_override,
                           title_start,title_end,featured_image FROM event_acts WHERE id=?''',(act_id,)).fetchone()
            if not row or row[4] is not None:
                raise ValueError('Performer was modified; reload and try again')
            snapshots.append(list(row))
            if eid not in revisions:
                rev=db.execute('SELECT revision FROM events WHERE id=?',(eid,)).fetchone()
                if not rev: raise ValueError('Event is missing')
                revisions[eid]=[rev[0],rev[0]+1]
        if existing:
            db.execute('''UPDATE non_performer_labels SET active=1,advertised_name=?,created_at_utc=? WHERE name_key=?''',
                       (name,stamp,key))
        else:
            db.execute('''INSERT INTO non_performer_labels(name_key,advertised_name,created_at_utc)
                       VALUES(?,?,?)''',(key,name,stamp))
        for eid,(oldrev,newrev) in revisions.items():
            before=event_extension.snapshot(db,eid)
            event_extension.archive_act_reviews(db,[row[0] for row in snapshots if row[1]==eid],before)
            for row in snapshots:
                if row[1]==eid:
                    db.execute('DELETE FROM event_acts WHERE id=? AND event_id=?',(row[0],eid))
            updated=db.execute('''UPDATE events SET revision=revision+1,updated_at_utc=?
                                  WHERE id=? AND revision=?''',(stamp,eid,oldrev))
            if updated.rowcount!=1:
                raise ValueError('Event changed concurrently')
            after=event_extension.snapshot(db,eid)
            db.execute('''INSERT INTO event_edit_history(event_id,revision_before,revision_after,action,
                       before_json,after_json,actor,changed_at_utc) VALUES(?,?,?,?,?,?,?,?)''',
                       (eid,oldrev,newrev,'updated',json.dumps(before,ensure_ascii=False),
                        json.dumps(after,ensure_ascii=False),'not_performer',stamp))
        action=db.execute('''INSERT INTO workspace_non_performer_actions
            (workspace_id,name_key,advertised_name,prior_active,removed_acts_json,event_revisions_json,created_at_utc)
            VALUES(?,?,?,?,?,?,?)''',(wid,key,name,old_active,json.dumps(snapshots,ensure_ascii=False),
                                      json.dumps(revisions),stamp)).lastrowid
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {'status':'not_performer','action_id':action,'removed_acts':len(snapshots),
            'affected_events':len(revisions),'name':name}


def undo_not_performer(db,action_id):
    db.execute('BEGIN IMMEDIATE')
    try:
        row=db.execute('''SELECT name_key,prior_active,removed_acts_json,event_revisions_json,undone_at_utc
                          FROM workspace_non_performer_actions WHERE id=?''',(action_id,)).fetchone()
        if not row or row[-1]:raise ValueError('Classification missing or already undone')
        key,old_active,removed_json,revisions_json,_=row
        if db.execute('SELECT active FROM non_performer_labels WHERE name_key=?',(key,)).fetchone()!=(1,):
            raise ValueError('Classification changed since this action')
        removed=json.loads(removed_json);revisions=json.loads(revisions_json)
        for eid,(before,after) in revisions.items():
            if db.execute('SELECT revision FROM events WHERE id=?',(eid,)).fetchone()!=(after,):
                raise ValueError('An affected event was edited after this classification; undo it manually')
        for record in removed:
            if db.execute('SELECT 1 FROM event_acts WHERE id=?',(record[0],)).fetchone():
                raise ValueError('An original performer record was recreated; cannot undo')
        stamp=storage.utc_now()
        for eid,(before,after) in revisions.items():
            prior=event_extension.snapshot(db,eid)
            for record in removed:
                if record[1]==eid:
                    db.execute('''INSERT INTO event_acts(id,event_id,position,advertised_name,artist_id,link_override,
                                  title_start,title_end,featured_image) VALUES(?,?,?,?,?,?,?,?,?)''',record)
            db.execute('UPDATE events SET revision=revision+1,updated_at_utc=? WHERE id=?',(stamp,eid))
            current=event_extension.snapshot(db,eid)
            db.execute('''INSERT INTO event_edit_history(event_id,revision_before,revision_after,action,
                      before_json,after_json,actor,changed_at_utc) VALUES(?,?,?,?,?,?,?,?)''',
                      (eid,after,after+1,'updated',json.dumps(prior,ensure_ascii=False),
                       json.dumps(current,ensure_ascii=False),'undo_not_performer',stamp))
        # Keep the inactive policy row as history because the action journal
        # references it (and should remain independently auditable).
        db.execute('UPDATE non_performer_labels SET active=? WHERE name_key=?',
                   (0 if old_active is None else old_active,key))
        db.execute('UPDATE workspace_non_performer_actions SET undone_at_utc=? WHERE id=?',(stamp,action_id))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {'status':'undone','action_id':action_id}
