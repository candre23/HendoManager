"""Authenticated agent API for research and human-reviewed proposals.

API tokens permit reading data and submitting proposals. Approval is restricted
to the local Manager interface; database writes remain Manager-owned.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import os
from pathlib import Path
import secrets
import sqlite3
import time
from urllib.parse import urlsplit, parse_qs
import uuid

from . import storage, event_extension, artist_matching, catalog_metadata, agent_artwork, existing_artist_triage

VERSION = 13
MAX_BODY = 32768
MAX_QUERY = 150
TYPES = frozenset(('event_add', 'artist_match', 'artist_metadata', 'venue_metadata', 'event_metadata', 'artist_create', 'venue_create'))
CATALOG_PATCH = {
    'artist_metadata': frozenset((*catalog_metadata.ARTIST_FIELDS, 'image_filename')),
    'venue_metadata': frozenset((*catalog_metadata.VENUE_FIELDS, 'image_filename')),
    'event_metadata': frozenset((*catalog_metadata.EVENT_FIELDS, 'artwork_filename')),
}
SQL = '''
CREATE TABLE IF NOT EXISTS agent_proposals (
 id INTEGER PRIMARY KEY,
 proposal_type TEXT NOT NULL CHECK(proposal_type IN ('event_add','artist_match','artist_metadata','venue_metadata','event_metadata','artist_create','venue_create')),
 workspace_id INTEGER REFERENCES workspaces(id),
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processing','approved','rejected','failed')),
 payload_json TEXT NOT NULL,
 evidence_json TEXT NOT NULL,
 summary TEXT NOT NULL,
 fingerprint TEXT NOT NULL UNIQUE,
 submitted_by TEXT NOT NULL DEFAULT 'hermes',
 created_at_utc TEXT NOT NULL,
 reviewed_at_utc TEXT,
 reviewer TEXT,
 reviewer_note TEXT NOT NULL DEFAULT '',
 result_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_agent_proposals_queue ON agent_proposals(status,created_at_utc DESC,id DESC);
'''


def migrate(db:sqlite3.Connection):
    current = db.execute('PRAGMA user_version').fetchone()[0]
    if current == VERSION:return False
    if current not in (11,12):raise ValueError(f'Agent API setup requires schema 11 or 12, found {current}.')
    if db.in_transaction: raise RuntimeError('Commit pending transactions before migration')
    if current == 11:
        db.execute('BEGIN IMMEDIATE')
        try:
            for statement in SQL.split(';'):
                if statement.strip():db.execute(statement)
            db.execute('INSERT INTO schema_migrations(version,applied_at_utc,description) VALUES(?,?,?)',
                       (12,storage.utc_now(),'Authenticated Hermes proposals and human approval queue'))
            db.execute('PRAGMA user_version=12')
            db.commit()
        except Exception:
            db.rollback();raise
    return existing_artist_triage.migrate(db)


def _token_file(root):return Path(root)/'instance'/'secrets'/'hermes_api_token.txt'

def _db_path(root):return Path(root)/'instance'/'db'/'hendomusic.sqlite3'

def setup(root):
    root=Path(root).resolve(); dbpath=_db_path(root)
    if not dbpath.is_file():raise FileNotFoundError('Manager database not found')
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    backups=root/'instance/backups';reports=root/'instance/reports'
    backups.mkdir(parents=True,exist_ok=True);reports.mkdir(parents=True,exist_ok=True)
    with storage.open_database(dbpath) as db:
        storage.integrity_check(db)
        before=backups/f'hendomusic_before_agent_api_{stamp}.sqlite3'
        after=backups/f'hendomusic_after_agent_api_{stamp}.sqlite3'
        storage.backup_database(db,before)
        changed=migrate(db)
        storage.integrity_check(db);storage.backup_database(db,after)
        count=db.execute('SELECT count(*) FROM agent_proposals').fetchone()[0]
    secret=_token_file(root);secret.parent.mkdir(parents=True,exist_ok=True)
    created=False
    if not secret.is_file():
        # Exclusive create prevents a concurrent setup from overwriting credentials.
        try:
            descriptor=os.open(str(secret),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(descriptor,'w',encoding='ascii') as handle:
                handle.write(secrets.token_urlsafe(48)+'\n')
            created=True
        except FileExistsError:pass
    try:secret.chmod(0o600)
    except OSError:pass
    token=secret.read_text(encoding='ascii').strip()
    if len(token)<40:raise RuntimeError('API token file invalid; regenerate securely')
    report={'phase':'hermes_agent_api','schema_version':VERSION,'migration_applied':changed,
            'existing_proposals':count,'token_created':created,'token_file':str(secret),
            'database_integrity':'ok','backup_before':str(before),'backup_after':str(after)}
    path=reports/f'phase4_agent_api_setup_{stamp}.json'
    path.write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    report['report_path']=str(path)
    return report


def _text(value, name, length=200, required=False):
    if not isinstance(value,str):raise ValueError(f'{name} must be a string')
    value=value.strip()
    if (required and not value) or len(value)>length or any(ord(c)<32 and c not in '\n\t' for c in value):
        raise ValueError(f'{name} is empty, invalid or too long (max {length})')
    return value


def _workspace(db,workspace_id):
    if not isinstance(workspace_id,int) or isinstance(workspace_id,bool) or workspace_id<=0:
        raise ValueError('workspace_id must be a positive integer')
    found=db.execute('SELECT id,start_date,end_date FROM workspaces WHERE id=?',(workspace_id,)).fetchone()
    if not found:raise ValueError('Unknown workspace_id')
    return found


def _validate_payload(db,kind,wid,payload):
    if not isinstance(payload,dict):raise ValueError('payload must be a JSON object')
    if kind=='event_add':
        if wid is None:raise ValueError('Event proposals require workspace_id')
        w=_workspace(db,wid)
        fields={
            'title':payload.get('title'), 'date':payload.get('date'),
            'type':payload.get('event_type',payload.get('type','ordinary')), 'start_time':payload.get('start_time',''),
            'end_time':payload.get('end_time',''), 'venue':payload.get('venue',''),
            'venue_id':payload.get('venue_id',''), 'event_url':payload.get('event_url',''),
            'artwork_url':payload.get('artwork_url',''), 'image_preference':payload.get('image_preference','auto'),
            'description':payload.get('description',''), 'acts':payload.get('acts',[])
        }
        # The Manager's existing editor validator defines the event contract.
        parsed=event_extension.validate(db,fields)
        if not w[1]<=parsed['date']<=w[2]:raise ValueError('Event date outside workspace')
        if not parsed['venue'] and not parsed['venue_id']:raise ValueError('Venue name or venue_id required')
        if not isinstance(payload.get('acts',[]),list):raise ValueError('acts must be an array')
        return fields
    if kind in ('artist_create','venue_create'):
        if wid is None:raise ValueError('Creating a catalog entry requires workspace_id')
        _workspace(db,wid)
        advertised=_text(payload.get('advertised_name'),'advertised_name',200,True)
        display=_text(payload.get('display_name',advertised),'display_name',200)
        website=event_extension.validated_url(payload.get('website_url',''),'Website URL')
        from .media_assets import valid_filename
        filename=valid_filename(payload.get('image_filename',''))
        if kind=='artist_create':
            genre=_text(payload.get('genre',''),'genre',200)
            canonical=_text(payload.get('canonical_name',display or advertised),'canonical_name',200,True)
            candidate=event_extension.validated_url(payload.get('image_candidate_url',''),'Image candidate URL')
            return {'advertised_name':advertised,'canonical_name':canonical,'display_name':display or canonical,
                    'website_url':website,'genre':genre,'image_filename':filename,
                    'image_candidate_url':candidate}
        maps=event_extension.validated_url(payload.get('maps_url',''),'Map URL')
        town=_text(payload.get('town',''),'town',100)
        return {'advertised_name':advertised,'display_name':display,'website_url':website,
                'town':town,'maps_url':maps,'image_filename':filename}
    if kind=='artist_match':
        if wid is None:raise ValueError('Artist match requires workspace_id')
        _workspace(db,wid)
        name=_text(payload.get('advertised_name'),'advertised_name',200,True)
        aid=_text(payload.get('artist_id'),'artist_id',80,True)
        if not db.execute("SELECT 1 FROM artists WHERE id=? AND catalog_status='active'",(aid,)).fetchone():
            raise ValueError('Artist ID does not refer to an active record')
        return {'advertised_name':name,'artist_id':aid}
    if kind in CATALOG_PATCH:
        table={'artist_metadata':'artists','venue_metadata':'venues','event_metadata':'events'}[kind]
        entity_id=_text(payload.get('id'),'id',80,True)
        if kind in ('artist_metadata','venue_metadata'):
            from .finalize_legacy import canonical_id
            if canonical_id(db,kind.split('_')[0],entity_id)!=entity_id:
                raise ValueError('Identity consolidated; refresh proposal against its canonical record')
        row=db.execute(f'SELECT revision FROM {table} WHERE id=?',(entity_id,)).fetchone()
        if not row:raise ValueError('Unknown target record')
        revision=payload.get('expected_revision')
        if not isinstance(revision,int) or isinstance(revision,bool) or revision<0:
            raise ValueError('expected_revision must be a nonnegative integer')
        if revision!=row[0]:raise ValueError('Record revision changed; refresh before proposing')
        patch=payload.get('fields')
        if not isinstance(patch,dict) or (not patch and kind!='artist_metadata'):raise ValueError('fields must be a nonempty object')
        # Existing-artist research is presented like a new-artist proposal, but
        # retains its catalog ID. Accept the new-artist word "genre" as an API
        # alias for the existing schema's style_text. Preserve the original
        # catalog identity as the display-name fallback for sparse/old proposals.
        if kind=='artist_metadata':
            patch=dict(patch)
            if 'genre' in patch:
                genre=patch.pop('genre')
                if 'style_text' in patch and patch['style_text'] != genre:
                    raise ValueError('Conflicting genre and style_text values')
                patch['style_text']=genre
            name=db.execute('SELECT display_name,original_name FROM artists WHERE id=?',(entity_id,)).fetchone()
            if any(not isinstance(v,str) for v in patch.values()):raise ValueError('Metadata values must be strings')
            if not patch.get('display_name','').strip():
                patch['display_name']=(name[0] or '').strip() or (name[1] or '').strip()
            # Completed research should leave the original record usable in the
            # catalog. Do not apply this to unrelated automatic metadata edits.
            queued=db.execute("SELECT 1 FROM artist_research_requests WHERE artist_id=? AND state='requested'",(entity_id,)).fetchone()
            if queued and not patch.get('research_status','').strip():
                found=any(patch.get(k,'').strip() for k in ('website_url','style_text','image_filename','image_url'))
                patch['research_status']='confirmed' if found else 'no_reliable_information_found'
            if queued and patch.get('research_status')=='no_reliable_information_found':
                # An unsuccessful search is not an instruction to erase existing metadata.
                for field in ('website_url','style_text','image_filename','image_url'):
                    if field in patch and not patch[field].strip():patch.pop(field)
        if set(patch)-CATALOG_PATCH[kind]:raise ValueError('Unrecognized or forbidden metadata field')
        if any(not isinstance(v,str) for v in patch.values()):raise ValueError('Metadata values must be strings')
        if kind=='event_metadata':
            if wid is None:raise ValueError('Event metadata requires workspace_id')
            _workspace(db,wid)
            if not db.execute("SELECT 1 FROM workspace_events WHERE workspace_id=? AND event_id=? AND review_state!='excluded'",(wid,entity_id)).fetchone():
                raise ValueError('Event is not active in workspace')
        result={'id':entity_id,'expected_revision':revision,'fields':patch}
        if kind in ('artist_metadata','venue_metadata'):
            result['image_candidate_url']=event_extension.validated_url(payload.get('image_candidate_url',''),'Image candidate URL')
        return result
    raise ValueError('Unsupported proposal type')


def _evidence(items):
    if not isinstance(items,list) or len(items)>12:raise ValueError('evidence must be an array of at most 12 items')
    output=[]
    for item in items:
        if not isinstance(item,dict):raise ValueError('evidence items must be objects')
        note=_text(item.get('note',''),'Evidence note',500)
        url=event_extension.validated_url(item.get('url',''),'Evidence URL')
        if not url and not note:raise ValueError('Evidence item must include a URL or note')
        output.append({'url':url,'note':note})
    return output


def submit_proposal(db,data):
    if not isinstance(data,dict):raise ValueError('Request must be a JSON object')
    kind=_text(data.get('type'),'type',40,True)
    if kind not in TYPES:raise ValueError('Unsupported proposal type')
    wid=data.get('workspace_id')
    # A metadata proposal for an explicitly queued catalog artist belongs
    # in that artist's normal weekly Match & approve workflow.
    if kind=='artist_metadata' and wid is None and isinstance(data.get('payload'),dict):
        queued=db.execute("SELECT workspace_id FROM artist_research_requests WHERE artist_id=? AND state='requested'",
                          (data['payload'].get('id'),)).fetchone()
        if queued:wid=queued[0]
    if wid is not None:_workspace(db,wid)
    payload=_validate_payload(db,kind,wid,data.get('payload'))
    evidence=_evidence(data.get('evidence',[]))
    if kind=='event_add' and not evidence:raise ValueError('Event proposals require source evidence')
    summary=_text(data.get('summary',''),'summary',400,True)
    submitted_by=_text(data.get('submitted_by','agent'),'submitted_by',80,True)
    fingerprint=hashlib.sha256(json.dumps([kind,wid,payload,evidence],sort_keys=True,ensure_ascii=False).encode('utf8')).hexdigest()
    with db:
        inserted=db.execute('''INSERT OR IGNORE INTO agent_proposals
          (proposal_type,workspace_id,payload_json,evidence_json,summary,fingerprint,created_at_utc,submitted_by)
          VALUES(?,?,?,?,?,?,?,?)''',
          (kind,wid,json.dumps(payload,ensure_ascii=False),json.dumps(evidence,ensure_ascii=False),
           summary,fingerprint,storage.utc_now(),submitted_by))
        row=db.execute('SELECT id,status FROM agent_proposals WHERE fingerprint=?',(fingerprint,)).fetchone()
    return {'id':row[0],'status':row[1],'duplicate_submission':inserted.rowcount==0}


def list_proposals(db,status='pending',limit=100,offset=0):
    if status not in ('pending','processing','approved','rejected','failed','all'):raise ValueError('Invalid status')
    clause='' if status=='all' else 'WHERE status=?'
    args=[] if status=='all' else [status]
    return [dict(zip(('id','type','workspace_id','status','summary','submitted_at_utc','reviewed_at_utc','reviewer_note'),r))
            for r in db.execute('''SELECT id,proposal_type,workspace_id,status,summary,created_at_utc,reviewed_at_utc,reviewer_note
                                  FROM agent_proposals '''+clause+' ORDER BY id DESC LIMIT ? OFFSET ?',(*args,limit,offset))]


def proposal(db,pid):
    row=db.execute('''SELECT id,proposal_type,workspace_id,status,payload_json,evidence_json,summary,
                     created_at_utc,reviewed_at_utc,reviewer_note,result_json
                     FROM agent_proposals WHERE id=?''',(pid,)).fetchone()
    if not row:raise ValueError('Proposal not found')
    fields=('id','type','workspace_id','status','payload','evidence','summary','submitted_at_utc','reviewed_at_utc','reviewer_note','result')
    out=dict(zip(fields,row))
    for field in ('payload','evidence','result'):out[field]=json.loads(out[field])
    return out



def edit_proposal(db,pid,payload,summary,evidence):
    """Local reviewer only: replace a pending proposal after full API validation.

    Keep previous versions in result_json (no schema change). The LAN API
    intentionally has no route for this operation.
    """
    old=proposal(db,pid)
    if old['status']!='pending':raise ValueError('Only pending proposals can be edited')
    clean=_validate_payload(db,old['type'],old['workspace_id'],payload)
    summary=_text(summary,'summary',400,True)
    evidence=_evidence(evidence)
    if old['type']=='event_add' and not evidence:raise ValueError('Event proposals require source evidence')
    fingerprint=hashlib.sha256(json.dumps([old['type'],old['workspace_id'],clean,evidence],
                                          sort_keys=True,ensure_ascii=False).encode('utf8')).hexdigest()
    if clean==old['payload'] and summary==old['summary'] and evidence==old['evidence']:
        return {'id':pid,'status':'pending','changed':False}
    row=db.execute('SELECT result_json FROM agent_proposals WHERE id=?',(pid,)).fetchone()
    history=json.loads(row[0] or '{}')
    if not isinstance(history,dict):history={}
    prior=history.get('local_edits',[])
    if not isinstance(prior,list):prior=[]
    prior.append({'edited_at_utc':storage.utc_now(),'old_payload':old['payload'],
                  'old_summary':old['summary'],'old_evidence':old['evidence']})
    history['local_edits']=prior[-20:]
    try:
        with db:
            changed=db.execute("""UPDATE agent_proposals SET payload_json=?,evidence_json=?,summary=?,fingerprint=?,
                         reviewer_note=?,result_json=? WHERE id=? AND status='pending' """,
                         (json.dumps(clean,ensure_ascii=False),json.dumps(evidence,ensure_ascii=False),summary,
                          fingerprint,'Edited locally; pending approval',json.dumps(history,ensure_ascii=False),pid))
            if changed.rowcount!=1:raise ValueError('Proposal was already reviewed')
    except sqlite3.IntegrityError:
        raise ValueError('Identical proposal already exists') from None
    return {'id':pid,'status':'pending','changed':True}



def reopen_failed(db,pid):
    # Human-only recovery; original payload, evidence and staged images remain untouched.
    p=proposal(db,pid)
    if p['status']!='failed':raise ValueError('Only failed proposals can be reopened')
    history=p['result'] if isinstance(p['result'],dict) else {}
    attempts=history.get('failed_attempts',[])
    if not isinstance(attempts,list):attempts=[]
    attempts.append({'reopened_at_utc':storage.utc_now(), 'failure':p['reviewer_note'],
                     'previous_reviewed_at_utc':p['reviewed_at_utc']})
    history['failed_attempts']=attempts[-20:]
    with db:
        changed=db.execute("""UPDATE agent_proposals SET status='pending',reviewed_at_utc=NULL,
               reviewer=NULL,reviewer_note='',result_json=? WHERE id=? AND status='failed'""",
               (json.dumps(history,ensure_ascii=False),pid))
        if changed.rowcount!=1:raise ValueError('Proposal was already changed; reload')
    return {'id':pid,'status':'pending','changed':True}


def resolve_non_performer(db,pid):
    # Approve the research finding, not creation of an artist.
    p=proposal(db,pid)
    if p['status'] not in ('pending','failed'):
        raise ValueError('Only pending or failed artist proposals can be classified')
    if p['type']!='artist_create' or p['workspace_id'] is None:
        raise ValueError('Not-a-performer classification requires a workspace artist proposal')
    from . import performer_triage
    result=performer_triage.classify_not_performer(db,p['workspace_id'],p['payload']['advertised_name'],allow_no_acts=True)
    history=p['result'] if isinstance(p['result'],dict) else {}
    history.update({'resolution':'not_performer','triage_result':result,
                    'resolved_at_utc':storage.utc_now()})
    with db:
        updated=db.execute("""UPDATE agent_proposals SET status='approved',reviewed_at_utc=?,
            reviewer='local_user',reviewer_note=?,result_json=?
            WHERE id=? AND status IN ('pending','failed')""",
            (storage.utc_now(),'Confirmed not a performer; artist creation was not applied',
             json.dumps(history,ensure_ascii=False),pid))
        if updated.rowcount!=1:raise ValueError('Proposal changed while classifying; reload')
    return {'id':pid,**result,'status':'approved','resolution':'not_performer'}


def set_review_artwork_mode(db,pid,mode):
    """Record explicit local opt-out of the staged-crop approval default.

    The setting uses the existing result_json audit structure, so older
    proposals and schema 12 continue to work unchanged.
    """
    if mode not in ('none','auto'):raise ValueError('Invalid local artwork selection')
    row=db.execute('SELECT status,result_json FROM agent_proposals WHERE id=?',(pid,)).fetchone()
    if not row or row[0]!='pending':raise ValueError('Only pending proposals can be edited')
    history=json.loads(row[1] or '{}')
    if not isinstance(history,dict):history={}
    previous=history.get('review_artwork_mode')
    new='none' if mode=='none' else None
    if previous==new:return
    changes=history.get('artwork_selections',[])
    if not isinstance(changes,list):changes=[]
    changes.append({'changed_at_utc':storage.utc_now(), 'old':previous or 'default_hermes',
                    'new':new or 'default_hermes'})
    history['artwork_selections']=changes[-20:]
    if new:history['review_artwork_mode']=new
    else:history.pop('review_artwork_mode',None)
    with db:
        updated=db.execute("UPDATE agent_proposals SET result_json=? WHERE id=? AND status='pending'",
                           (json.dumps(history,ensure_ascii=False),pid))
        if updated.rowcount!=1:raise ValueError('Proposal was already reviewed')


def approve(db,pid,root,expected_artwork=None,confirmed_artist_identity=False):
    """Called only by the localhost Manager WebUI, never the network API."""
    p=proposal(db,pid)
    if p['status']=='approved':return {'changed':False,'already_approved':True}
    if p['status']!='pending':raise ValueError('Proposal is no longer pending')
    kind=p['type'];wid=p['workspace_id'];data=p['payload']
    if confirmed_artist_identity and kind!='artist_create':
        raise ValueError('Verified-name override is only permitted for artist creation')
    # Validate again at approval time: records may have changed since submission.
    data=_validate_payload(db,kind,wid,data)
    # Apply exactly the image that the local proposal inbox displays. A saved
    # manual/selected filename wins; otherwise the agent crop is the
    # default, unless the human reviewer explicitly opted out.
    if kind in ('artist_create','artist_metadata'):
        selected=(data.get('image_filename','') if kind=='artist_create'
                  else data.get('fields',{}).get('image_filename',''))
        from . import agent_artwork
        staged=agent_artwork.info(root,pid).get('crop')
        mode=('saved:'+selected if selected else
              'none' if (p.get('result') or {}).get('review_artwork_mode')=='none' or not staged else
              'hermes:'+str(staged.get('sha256') or ''))
        if expected_artwork is not None and mode!=expected_artwork:
            raise ValueError('Artwork changed since the page was loaded; refresh before approving')
        if not selected and (p.get('result') or {}).get('review_artwork_mode')!='none':
            from . import media_assets
            if staged:
                uploaded=agent_artwork.promote_crop(root,pid,
                    staged.get('sha256') if expected_artwork is not None else None)
                media_assets.register_upload(db,uploaded)
                data=dict(data)
                if kind=='artist_metadata':
                    data['fields']={**data['fields'],'image_filename':uploaded['filename']}
                    if data['fields'].get('research_status')=='no_reliable_information_found':
                        data['fields']['research_status']='confirmed'
                else:
                    data['image_filename']=uploaded['filename']
                edit_proposal(db,pid,data,p['summary'],p['evidence'])
                p=proposal(db,pid)
                data=_validate_payload(db,kind,wid,p['payload'])
    now=storage.utc_now()
    with db:
        changed=db.execute("UPDATE agent_proposals SET status='processing' WHERE id=? AND status='pending'",(pid,))
        if changed.rowcount!=1:raise ValueError('Proposal already being reviewed')
    # One rolling backup before the first approval of each UTC day. Existing
    # event/catalog actions have their own revision history as well.
    day=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d')
    dest=Path(root)/'instance'/'backups'/f'hendomusic_before_agent_approvals_{day}.sqlite3'
    try:
        if not dest.exists():storage.backup_database(db,dest)
        if kind in ('artist_metadata','venue_metadata','event_metadata','artist_create','venue_create'):
            from .media_assets import asset_path
            filename=(data['fields'].get('image_filename') or data['fields'].get('artwork_filename')) if kind in CATALOG_PATCH else data.get('image_filename')
            if filename and asset_path(root,filename) is None:
                raise ValueError('Proposed image filename was not found in Manager media')
        if kind=='event_add':
            title=data['title'];date=data['date'];start=data.get('start_time') or ''
            venue=data.get('venue_id') or data.get('venue') or ''
            duplicate=db.execute('''SELECT e.id FROM events e JOIN workspace_events w ON w.event_id=e.id
                WHERE w.workspace_id=? AND w.review_state!='excluded'
                AND e.event_date=? AND COALESCE(e.start_time,'')=?
                AND e.title=? AND COALESCE(NULLIF(e.venue_id,''),e.advertised_venue,'')=? LIMIT 1''',
                (wid,date,start,title,venue)).fetchone()
            if duplicate:raise ValueError('Identical event already exists; review the existing record')
            result=event_extension.save(db,data,actor=f'hermes_approved:{pid}')
            eid=result['id'];oid=str(uuid.uuid4())
            with db:
                db.execute("INSERT INTO workspace_events(workspace_id,event_id,review_state,created_at_utc) VALUES(?,?,'needs_review',?)",(wid,eid,now))
                db.execute('''INSERT INTO observations(id,source_key,source_record_key,payload_json,observed_at_utc)
                              VALUES(?,?,?,?,?)''',(oid,'agent:hermes',f'proposal:{pid}',json.dumps({'payload':data,'evidence':p['evidence']},ensure_ascii=False),now))
                db.execute('INSERT INTO event_observations(event_id,observation_id) VALUES(?,?)',(eid,oid))
                db.execute('''INSERT INTO observation_resolutions(observation_id,event_id,venue_id,disposition,warnings_json,matched_at_utc)
                              VALUES(?,?,?,?,?,?)''',(oid,eid,data.get('venue_id') or None,'needs_review','[]',now))
            applied={'event_id':eid,'observation_id':oid}
        elif kind=='artist_create':
            # This method is reachable only from the localhost human reviewer.
            # Artist-name heuristics apply to automatic processing, not to a
            # person's explicit approval, even for theater or production titles.
            applied=catalog_metadata.create_workspace_artist_v8(db,wid,data['advertised_name'],
                data['display_name'],data['website_url'],data['genre'],data['image_filename'],
                canonical_name=data['canonical_name'],verified_name_override=True)
        elif kind=='venue_create':
            applied=catalog_metadata.create_workspace_venue_v8(db,wid,data['advertised_name'],
                data['display_name'],data['town'],data['website_url'],data['maps_url'],data['image_filename'])
        elif kind=='artist_match':
            applied=artist_matching.match_workspace_name(db,wid,data['advertised_name'],data['artist_id'])
        elif kind in ('artist_metadata','venue_metadata'):
            record_kind='artist' if kind=='artist_metadata' else 'venue'
            applied=catalog_metadata.save_catalog_v8(db,record_kind,data['id'],data['expected_revision'],
                                                       data['fields'],actor=f'hermes_approved:{pid}')
        elif kind=='event_metadata':
            applied=catalog_metadata.save_event_extras_v8(db,wid,data['id'],data['expected_revision'],
                                                         data['fields'],actor=f'hermes_approved:{pid}')
        else:raise RuntimeError('Unsupported proposal type')
        with db:
            audit=json.loads(db.execute('SELECT result_json FROM agent_proposals WHERE id=?',(pid,)).fetchone()[0] or '{}')
            name_heuristic_bypassed=(kind=='artist_create' and not catalog_metadata._eligible_identity(
                data['advertised_name'],catalog_metadata.classify_artist(data['advertised_name'])))
            if name_heuristic_bypassed or confirmed_artist_identity:
                audit['human_verified_artist_name_override']={'at_utc':storage.utc_now(),
                    'advertised_name':data['advertised_name']}
            if audit.get('local_edits') or audit.get('failed_attempts') or name_heuristic_bypassed or confirmed_artist_identity:
                audit['applied']=applied
                saved_result=audit
            else:saved_result=applied
            db.execute('''UPDATE agent_proposals SET status='approved',reviewed_at_utc=?,reviewer='local_user',
                          result_json=?,reviewer_note='' WHERE id=? AND status='processing' ''',
                       (storage.utc_now(),json.dumps(saved_result,ensure_ascii=False),pid))
            if kind=='artist_metadata':
                existing_artist_triage.completed_research(db,data['id'])
        return applied
    except Exception as ex:
        with db:
            db.execute('''UPDATE agent_proposals SET status='failed',reviewed_at_utc=?,reviewer='local_user',
                          reviewer_note=? WHERE id=? AND status='processing' ''',(storage.utc_now(),str(ex)[:500],pid))
        raise


def reject(db,pid,reason=''):
    if not isinstance(reason,str) or len(reason)>500:raise ValueError('Invalid rejection note')
    with db:
        cur=db.execute("UPDATE agent_proposals SET status='rejected',reviewed_at_utc=?,reviewer='local_user',reviewer_note=? WHERE id=? AND status='pending'",
                       (storage.utc_now(),reason,pid))
        if cur.rowcount!=1:raise ValueError('Proposal was already reviewed')
    return {'id':pid,'status':'rejected'}


def reopen_rejected(db,pid):
    """Explicit reviewer recovery. Never undo an approved proposal's side effects."""
    p=proposal(db,pid)
    if p['status']!='rejected':raise ValueError('Only rejected proposals can be reopened')
    history=p['result'] if isinstance(p['result'],dict) else {}
    recoveries=history.get('rejected_reopens',[])
    if not isinstance(recoveries,list):recoveries=[]
    recoveries.append({'at_utc':storage.utc_now(),'prior_note':p['reviewer_note'],
                       'prior_reviewed_at_utc':p['reviewed_at_utc']})
    history['rejected_reopens']=recoveries[-20:]
    with db:
        changed=db.execute("""UPDATE agent_proposals SET status='pending',reviewed_at_utc=NULL,
             reviewer=NULL,reviewer_note='Reopened by local reviewer',result_json=?
             WHERE id=? AND status='rejected'""",
             (json.dumps(history,ensure_ascii=False),pid))
        if changed.rowcount!=1:raise ValueError('Proposal changed since this screen loaded')
    return {'id':pid,'status':'pending'}


def refresh_metadata_revision(db,pid):
    """Reviewer explicitly asks to compare a stale proposal with current data."""
    p=proposal(db,pid)
    if p['status']!='pending' or p['type'] not in CATALOG_PATCH:
        raise ValueError('Only pending metadata proposals can be refreshed')
    table={'artist_metadata':'artists','venue_metadata':'venues','event_metadata':'events'}[p['type']]
    payload=dict(p['payload'])
    if p['type'] in ('artist_metadata','venue_metadata'):
        from .finalize_legacy import canonical_id
        payload['id']=canonical_id(db,p['type'].split('_')[0],payload['id'])
    row=db.execute(f'SELECT revision FROM {table} WHERE id=?',(payload['id'],)).fetchone()
    if not row:raise ValueError('Target no longer exists; return to the event or catalog editor')
    payload['expected_revision']=row[0]
    return edit_proposal(db,pid,payload,p['summary'],p['evidence'])


def return_proposal_to_matching(db,pid):
    """Reject the unapplied recommendation, not the event or artist identity."""
    from .artist_review_workflow import return_to_matching
    p=proposal(db,pid)
    wid=p['workspace_id']; name=p['payload'].get('advertised_name','')
    if p['type'] not in ('artist_create','artist_match') or not wid:
        raise ValueError('Use the linked event controls to re-match this proposal')
    result=return_to_matching(db,wid,name)
    if p['status']=='pending':reject(db,pid,'Returned to manual matching by reviewer')
    return {**result,'workspace_id':wid}


def _query_int(params,name,default,maximum):
    value=(params.get(name) or [str(default)])[0]
    if len(value)>10 or not value.isdecimal():raise ValueError(f'{name} must be an integer')
    return min(maximum,int(value))



def pending_new_artist_keys(db, wid, unlinked=None):
    """Use the same pending-artist definition in the UI and agent feed."""
    from .artist_review_workflow import deferred_names
    from .canonical import normalize_name
    if unlinked is None:unlinked=catalog_metadata.workspace_catalog(db,wid)['unlinked_acts']
    pending=deferred_names(db,wid) & set(unlinked)
    for raw, in db.execute("SELECT payload_json FROM agent_proposals WHERE workspace_id=? AND status IN ('pending','processing','approved') AND proposal_type IN ('artist_create','artist_match')",(wid,)):
        try:pending.discard(normalize_name(json.loads(raw).get('advertised_name','')))
        except (ValueError,TypeError,AttributeError):continue
    return pending


def _pending_workspace_artists(db, workspace_id, limit=50, offset=0):
    # Exact manual deferred queue; avoid guessing from every unmatched name.
    # Active unmatched occurrences are rechecked at each request, so resolved,
    # excluded, skipped and merged-away acts vanish without a migration.
    from .artist_review_workflow import deferred_names

    w = _workspace(db, workspace_id)
    unlinked = catalog_metadata.workspace_catalog(db, workspace_id)['unlinked_acts']
    pending_keys = sorted(pending_new_artist_keys(db, workspace_id, unlinked))
    items = []
    event_cache = {}
    for key in pending_keys:
        occurrences = unlinked[key]
        advertised_names = list(dict.fromkeys(name for _, _, name in occurrences))
        appearances = []
        visited = set()
        for _act_id, event_id, _advertised_name in occurrences:
            if event_id in visited:
                continue
            visited.add(event_id)
            if event_id not in event_cache:
                rec = db.execute('''SELECT e.title,e.event_date,e.start_time,e.end_time,
                        e.advertised_venue,COALESCE(NULLIF(v.display_name,''),e.advertised_venue),
                        COALESCE(v.town,''),e.event_url,we.review_state
                    FROM events e
                    JOIN workspace_events we ON we.event_id=e.id AND we.workspace_id=?
                    LEFT JOIN venues v ON v.id=e.venue_id
                    WHERE e.id=?''', (workspace_id, event_id)).fetchone()
                if rec is None:
                    continue
                title, date, start, end, advertised_venue, venue, town, event_url, state = rec
                lineup = [r[0] for r in db.execute('''SELECT advertised_name FROM event_acts
                    WHERE event_id=? ORDER BY position,id''', (event_id,))]
                listings = []
                seen_listings = set()
                for source, record_key, raw in db.execute('''SELECT o.source_key,
                        o.source_record_key,o.payload_json
                    FROM event_observations eo JOIN observations o ON o.id=eo.observation_id
                    WHERE eo.event_id=? ORDER BY o.source_key,o.id''', (event_id,)):
                    try:
                        payload = json.loads(raw)
                    except (ValueError,TypeError):
                        payload = {}
                    if not isinstance(payload, dict):
                        payload = {}
                    source_title = payload.get('source_title')
                    raw_text = payload.get('raw_text')
                    listing = raw_text if isinstance(raw_text,str) and raw_text.strip() else source_title
                    if not isinstance(listing,str) or not listing.strip():
                        continue
                    # Identical reimports should not repeat the same text.
                    signature = listing.strip()
                    if signature in seen_listings:
                        continue
                    seen_listings.add(signature)
                    listings.append({'source_key':source, 'source_record_key':record_key,
                                     'text':signature})
                event_cache[event_id] = {
                    'event_id':event_id, 'title':title, 'date':date,
                    'start_time':start or '', 'end_time':end or '',
                    'venue':venue or '', 'advertised_venue':advertised_venue or '',
                    'venue_town':town or '', 'event_url':event_url or '',
                    'review_state':state, 'performers':lineup,
                    'original_listings':listings,
                }
            if event_id in event_cache:
                appearances.append(event_cache[event_id])
        items.append({'type':'artist_create','name_key':key, 'advertised_name':advertised_names[0],
                      'advertised_names':advertised_names,
                      'status':'new_research_later',
                      'appearance_count':len(appearances), 'appearances':appearances})
    # The original deferred-new-artist route is now the one research feed.
    # Existing requests retain their canonical artist IDs and update in place.
    existing=existing_artist_triage.pending_requests(db,workspace_id=workspace_id,limit=None)
    combined=items+existing['items']
    return {'workspace_id':w[0], 'start_date':w[1], 'end_date':w[2],
            'total':len(combined), 'new_count':len(items),
            'existing_count':len(existing['items']),
            'limit':limit, 'offset':offset, 'items':combined[offset:offset+limit]}


def _data(db,path,params):
    if path=='/api/v1/health':
        return {'status':'ok','api_version':'1','schema_version':db.execute('PRAGMA user_version').fetchone()[0]}
    if path=='/api/v1/workspaces':
        return {'items':[{'id':r[0],'start_date':r[1],'end_date':r[2],'events':r[3]}
                for r in db.execute('''SELECT w.id,w.start_date,w.end_date,COUNT(we.event_id)
                    FROM workspaces w LEFT JOIN workspace_events we ON we.workspace_id=w.id
                    GROUP BY w.id ORDER BY w.id DESC LIMIT 100''')]}
    if path.startswith('/api/v1/workspaces/') and path.endswith('/new-artists'):
        part = path.removeprefix('/api/v1/workspaces/').removesuffix('/new-artists')
        if not part or len(part)>10 or not part.isdecimal():
            raise ValueError('workspace_id must be a positive integer')
        wid = int(part)
        limit = _query_int(params,'limit',50,100)
        if limit < 1:
            raise ValueError('limit must be at least 1')
        return _pending_workspace_artists(db, wid,
            limit, _query_int(params,'offset',0,1000000))
    if path=='/api/v1/research/existing-artists':
        limit=_query_int(params,'limit',50,100)
        if limit<1:raise ValueError('limit must be at least 1')
        return existing_artist_triage.pending_requests(db,limit,_query_int(params,'offset',0,1000000))
    if path in ('/api/v1/artists','/api/v1/venues'):
        q=(params.get('q') or [''])[0].strip()
        if len(q)>MAX_QUERY:raise ValueError('Search too long')
        limit=_query_int(params,'limit',30,100)
        if not q:return {'items':[]}
        pat='%'+q.replace('!','!!').replace('%','!%').replace('_','!_')+'%'
        if path.endswith('artists'):
            sql='''SELECT DISTINCT c.id,c.original_name,c.display_name,c.website_url,c.style_text,c.image_filename,c.revision
                FROM artists a LEFT JOIN artist_identity_redirects r ON r.source_artist_id=a.id
                JOIN artists c ON c.id=COALESCE(r.canonical_artist_id,a.id)
                WHERE a.catalog_status='active' AND c.catalog_status='active' AND NOT (c.kind_hint='possible_event' AND c.research_status='not_applicable') AND (a.original_name LIKE ? ESCAPE '!' OR a.display_name LIKE ? ESCAPE '!')
                ORDER BY c.original_name COLLATE NOCASE LIMIT ?'''
            fields=('id','name','display_name','website_url','genre','image_filename','revision')
        else:
            sql='''SELECT DISTINCT c.id,c.source_name,c.display_name,c.website_url,c.town,c.image_filename,c.revision
                FROM venues a LEFT JOIN venue_redirects r ON r.source_venue_id=a.id JOIN venues c ON c.id=COALESCE(r.canonical_venue_id,a.id)
                WHERE a.source_name LIKE ? ESCAPE '!' OR a.display_name LIKE ? ESCAPE '!'
                ORDER BY c.source_name COLLATE NOCASE LIMIT ?'''
            fields=('id','name','display_name','website_url','town','image_filename','revision')
        return {'items':[dict(zip(fields,r)) for r in db.execute(sql,(pat,pat,limit))]}
    if path.startswith('/api/v1/artists/') or path.startswith('/api/v1/venues/'):
        kind='artist' if path.startswith('/api/v1/artists/') else 'venue'
        entity_id=path.removeprefix('/api/v1/artists/' if kind=='artist' else '/api/v1/venues/')
        if not entity_id or '/' in entity_id or len(entity_id)>80:raise ValueError('Invalid record ID')
        if kind=='artist':
            fields=('id','original_name','display_name','website_url','style_text','image_filename',
                    'research_status','revision','kind_hint','catalog_status')
            table='artists'
        else:
            fields=('id','source_name','display_name','website_url','maps_url','town','image_filename','research_status','revision')
            table='venues'
        from .finalize_legacy import canonical_id
        entity_id=canonical_id(db,kind,entity_id)
        record=db.execute('SELECT '+','.join(fields)+' FROM '+table+' WHERE id=?',(entity_id,)).fetchone()
        if not record:raise LookupError('Record not found')
        return {'record':dict(zip(fields,record))}
    if path=='/api/v1/events':
        wid=_query_int(params,'workspace',0,1_000_000_000)
        _workspace(db,wid)
        limit=_query_int(params,'limit',40,100);offset=_query_int(params,'offset',0,1000000)
        q=(params.get('q') or [''])[0].strip()
        if len(q)>MAX_QUERY:raise ValueError('Search too long')
        pat='%'+q.replace('!','!!').replace('%','!%').replace('_','!_')+'%'
        rows=db.execute('''SELECT e.id,e.title,e.event_date,e.start_time,e.end_time,e.advertised_venue,
            e.venue_id,e.revision,we.review_state FROM workspace_events we JOIN events e ON e.id=we.event_id
            WHERE we.workspace_id=? AND we.review_state!='excluded' AND
              NOT EXISTS(SELECT 1 FROM event_reconciliations r WHERE r.absorbed_event_id=e.id AND r.reversed_at_utc IS NULL)
              AND (e.title LIKE ? ESCAPE '!' OR e.advertised_venue LIKE ? ESCAPE '!'
                   OR EXISTS(SELECT 1 FROM event_acts a WHERE a.event_id=e.id AND a.advertised_name LIKE ? ESCAPE '!'))
            ORDER BY e.event_date,e.start_time,e.title LIMIT ? OFFSET ?''',(wid,pat,pat,pat,limit,offset)).fetchall()
        return {'items':[dict(zip(('id','title','date','start_time','end_time','venue','venue_id','revision','review_state'),r)) for r in rows],
                'limit':limit,'offset':offset}
    if path.startswith('/api/v1/events/') and path.endswith('/observations'):
        eid=path.removeprefix('/api/v1/events/').removesuffix('/observations')
        if not eid or len(eid)>80 or '/' in eid:raise ValueError('Invalid event ID')
        if not db.execute('SELECT 1 FROM events WHERE id=?',(eid,)).fetchone():raise LookupError('Event not found')
        rows=db.execute('''SELECT o.source_key,o.source_record_key,o.payload_json,o.observed_at_utc
                          FROM event_observations eo JOIN observations o ON o.id=eo.observation_id
                          WHERE eo.event_id=? ORDER BY o.observed_at_utc DESC LIMIT 25''',(eid,)).fetchall()
        return {'items':[{'source_key':r[0],'source_record_key':r[1],
                          'payload':json.loads(r[2]),'observed_at_utc':r[3]} for r in rows]}
    if path.startswith('/api/v1/events/'):
        eid=path.removeprefix('/api/v1/events/')
        if not eid or len(eid)>80 or '/' in eid:raise ValueError('Invalid event ID')
        event=event_extension.get_event(db,eid)
        if event is None:raise LookupError('Event not found')
        return {'event':event}
    if path=='/api/v1/proposals':
        status=(params.get('status') or ['pending'])[0]
        return {'items':list_proposals(db,status,_query_int(params,'limit',50,100),_query_int(params,'offset',0,1000000))}
    if path=='/api/v1/capabilities':
        return {'api_version':'1','access':['read','propose'],'proposal_types':sorted(TYPES),
                'approval':'local Manager WebUI only','max_request_bytes':MAX_BODY,
                'research_queue':'GET /api/v1/workspaces/{workspace_id}/new-artists?limit=50&offset=0',
                'research_queue_includes':'Explicitly queued new artists and existing-artist metadata',
                'legacy_existing_artist_research_queue':'GET /api/v1/research/existing-artists?limit=50&offset=0 (compatibility only; do not poll separately)',
                'proposal_artwork_upload':'POST /api/v1/proposals/{proposal_id}/thumbnail (200x200 JPEG)',
                'proposal_original_upload':'POST /api/v1/proposals/{proposal_id}/source-image (optional original JPEG/PNG/WebP)',
                'artwork_review':'Uploads are staged, not approved; local WebUI must select artwork'}
    raise LookupError('Not found')


def serve(root,host='127.0.0.1',port=8766):
    root=Path(root).resolve()
    from . import backup_store
    if backup_store.pending(root):raise RuntimeError('A restore is staged. Stop the API and restart the WebUI to apply it first.')
    if not _db_path(root).is_file():raise FileNotFoundError('Manager database not found')
    tokenfile=_token_file(root)
    if not tokenfile.is_file():raise RuntimeError('Run setup-agent-api before starting the API')
    expected=tokenfile.read_text(encoding='ascii').strip().encode('ascii')
    if len(expected)<40:raise RuntimeError('API token invalid')
    with storage.open_database(_db_path(root)) as db:
        if db.execute('PRAGMA user_version').fetchone()[0]!=VERSION:raise RuntimeError('Run setup-agent-api first')
    limits={}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,fmt,*args):
            # Never log authorization or request bodies; route and status only.
            super().log_message(fmt,*args)
        def _json(self,status,obj):
            raw=json.dumps(obj,ensure_ascii=False,default=str).encode('utf8')
            self.send_response(status)
            for k,v in [('Content-Type','application/json; charset=utf-8'),('Content-Length',str(len(raw))),
                        ('Cache-Control','no-store'),('X-Content-Type-Options','nosniff'),
                        ('Referrer-Policy','no-referrer'),('X-Frame-Options','DENY')]:self.send_header(k,v)
            self.end_headers();self.wfile.write(raw)
        def _auth(self):
            # Browser access is neither needed nor allowed. CORS is disabled.
            if self.headers.get('Origin') or self.headers.get('Sec-Fetch-Site','').lower() in ('cross-site','same-site'):
                self._json(403,{'error':'Browser-origin requests are not supported'});return False
            auth=self.headers.get('Authorization','')
            if not auth.startswith('Bearer ') or not hmac.compare_digest(auth[7:].encode('utf8'),expected):
                self._json(401,{'error':'Valid bearer token required'});return False
            now=time.monotonic();peer=self.client_address[0]
            hits=[t for t in limits.get(peer,[]) if now-t<60]
            if len(hits)>=180:
                self._json(429,{'error':'Rate limit exceeded'});return False
            hits.append(now);limits[peer]=hits
            return True
        def do_GET(self):
            if not self._auth():return
            try:
                parsed=urlsplit(self.path)
                params=parse_qs(parsed.query,keep_blank_values=True,max_num_fields=20)
                with storage.open_database(_db_path(root)) as db:
                    result=_data(db,parsed.path,params)
                self._json(200,result)
            except LookupError as e:self._json(404,{'error':str(e)})
            except (ValueError,UnicodeError) as e:self._json(400,{'error':str(e)})
            except Exception:self._json(500,{'error':'Internal Manager API error'})
        def do_POST(self):
            if not self._auth():return
            route=urlsplit(self.path).path
            match=re.fullmatch(r'/api/v1/proposals/([1-9][0-9]*)/(thumbnail|source-image)',route)
            if match:
                pid=int(match.group(1));kind='crop' if match.group(2)=='thumbnail' else 'source'
                mime=self.headers.get('Content-Type','').split(';')[0].strip().lower()
                if mime not in (('image/jpeg',) if kind=='crop' else ('image/jpeg','image/png','image/webp')):
                    return self._json(415,{'error':'Crops require image/jpeg; original image accepts JPEG, PNG, or WebP'})
                try:
                    size=int(self.headers.get('Content-Length','0'))
                    limit=agent_artwork.MAX_CROP_BYTES if kind=='crop' else agent_artwork.MAX_SOURCE_BYTES
                    if size<100 or size>limit:return self._json(413,{'error':'Image size outside allowed range'})
                    # Validate proposal before accepting or writing any bytes.
                    with storage.open_database(_db_path(root)) as db:
                        item=proposal(db,pid)
                    if item['status']!='pending' or item['type'] not in ('artist_create','artist_metadata'):
                        return self._json(409,{'error':'Only pending artist proposals accept artwork'})
                    source_url=self.headers.get('X-Original-Image-URL','')
                    if len(source_url)>2048:raise ValueError('Original URL too long')
                    uploaded=agent_artwork.upload(root,pid,kind,self.rfile.read(size),mime,source_url)
                    self._json(201,uploaded)
                except ValueError as e:self._json(400,{'error':str(e)})
                except Exception:self._json(500,{'error':'Internal Manager API error'})
                return
            if route!='/api/v1/proposals':return self._json(404,{'error':'Not found'})
            if self.headers.get('Content-Type','').split(';')[0].strip().lower()!='application/json':
                return self._json(415,{'error':'Content-Type must be application/json'})
            try:
                size=int(self.headers.get('Content-Length','0'))
                if size<=0 or size>MAX_BODY:return self._json(413,{'error':'Invalid request size'})
                data=json.loads(self.rfile.read(size).decode('utf8'))
                with storage.open_database(_db_path(root)) as db:result=submit_proposal(db,data)
                self._json(202,result)
            except (json.JSONDecodeError,ValueError,UnicodeError) as e:self._json(400,{'error':str(e)})
            except Exception:self._json(500,{'error':'Internal Manager API error'})
        def do_OPTIONS(self):self._json(405,{'error':'CORS disabled'})
        def do_PUT(self):self._json(405,{'error':'Only proposals may be submitted'})
        def do_DELETE(self):self._json(405,{'error':'Deleting through the API is not supported'})
        def do_PATCH(self):self._json(405,{'error':'Direct database updates are not supported'})
    server=ThreadingHTTPServer((host,port),Handler)
    print(f'HendoMusic Agent API listening on {host}:{port}; read + proposals only.')
    print('Approval is available only through the local Manager reviewer. Press Ctrl+C to stop.')
    try:server.serve_forever(poll_interval=.3)
    except KeyboardInterrupt:pass
    finally:server.server_close()
