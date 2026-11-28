"""Human-directed artist classification and research requests.

Classification preserves existing records. The agent API reads queued research
requests, while the local operator controls catalog decisions.
"""
from __future__ import annotations

import json
from . import storage

VERSION = 13


def migrate(db):
    old = db.execute('PRAGMA user_version').fetchone()[0]
    if old == VERSION:
        return False
    if old != 12:
        raise ValueError(f'Existing-artist triage requires schema 12, found {old}')
    if db.in_transaction:
        raise RuntimeError('Commit pending database changes before migration')
    with db:
        db.execute('''CREATE TABLE artist_classification_actions (
            id INTEGER PRIMARY KEY,
            artist_id TEXT NOT NULL REFERENCES artists(id),
            before_kind TEXT NOT NULL, before_status TEXT NOT NULL,
            after_kind TEXT NOT NULL, after_status TEXT NOT NULL,
            revision_after INTEGER NOT NULL,
            actor TEXT NOT NULL, created_at_utc TEXT NOT NULL,
            undone_at_utc TEXT
        )''')
        db.execute('''CREATE TABLE artist_research_requests (
            artist_id TEXT PRIMARY KEY REFERENCES artists(id),
            workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
            state TEXT NOT NULL CHECK(state IN ('requested','cancelled','completed')),
            requested_at_utc TEXT NOT NULL,
            updated_at_utc TEXT NOT NULL
        )''')
        db.execute('CREATE INDEX idx_artist_research_requests_state ON artist_research_requests(state,requested_at_utc)')
        db.execute('INSERT INTO schema_migrations(version,applied_at_utc,description) VALUES (?,?,?)',
                   (VERSION,storage.utc_now(),'Human catalog classification and explicit Hermes research requests'))
        db.execute('PRAGMA user_version=13')
    return True


def _artist(db, artist_id):
    row=db.execute('''SELECT id,original_name,display_name,kind_hint,research_status,
               catalog_status,revision FROM artists WHERE id=?''',(artist_id,)).fetchone()
    if not row:
        raise ValueError('Artist record no longer exists')
    return row


def _linked_in_workspace(db, wid, artist_id):
    if not db.execute('SELECT 1 FROM workspaces WHERE id=?',(wid,)).fetchone():
        raise ValueError('Workspace not found')
    linked=db.execute('''SELECT 1 FROM event_acts ea
        JOIN workspace_events we ON we.event_id=ea.event_id
        LEFT JOIN artist_identity_redirects ar ON ar.source_artist_id=ea.artist_id
        WHERE we.workspace_id=? AND (ea.artist_id=? OR ar.canonical_artist_id=?) AND we.review_state!='excluded'
        AND NOT EXISTS (SELECT 1 FROM event_reconciliations r
            WHERE r.absorbed_event_id=ea.event_id AND r.reversed_at_utc IS NULL)
        LIMIT 1''',(wid,artist_id,artist_id)).fetchone()
    if not linked:
        raise ValueError('This record is no longer linked to an active workspace event')


def mark_event_name(db,wid,artist_id,expected_revision):
    """Permanent human classification, without deleting artist/event/history rows."""
    _linked_in_workspace(db,wid,artist_id)
    aid,name,display,kind,status,catalog,revision=_artist(db,artist_id)
    if revision!=expected_revision:
        raise ValueError('Catalog record changed; reload before classifying')
    if catalog!='active':
        raise ValueError('This record was already retired; use Retired legacy listings')
    if kind=='possible_event' and status=='not_applicable':
        return {'changed':False}
    stamp=storage.utc_now()
    with db:
        cur=db.execute('''UPDATE artists SET kind_hint='possible_event',
            research_status='not_applicable',revision=revision+1,updated_at_utc=?
            WHERE id=? AND revision=?''',(stamp,aid,revision))
        if cur.rowcount!=1:raise ValueError('Catalog record changed; reload')
        action=db.execute('''INSERT INTO artist_classification_actions
            (artist_id,before_kind,before_status,after_kind,after_status,
            revision_after,actor,created_at_utc) VALUES(?,?,?,?,?,?,?,?)''',
            (aid,kind,status,'possible_event','not_applicable',revision+1,'local_user',stamp)).lastrowid
        db.execute("UPDATE artist_research_requests SET state='cancelled',updated_at_utc=? WHERE artist_id=? AND state='requested'",(stamp,aid))
    return {'changed':True,'action_id':action,'artist_id':aid}


def restore_artist(db,wid,artist_id,expected_revision):
    if not db.execute('SELECT 1 FROM workspaces WHERE id=?',(wid,)).fetchone():raise ValueError('Workspace not found')
    aid,name,display,kind,status,catalog,revision=_artist(db,artist_id)
    if revision!=expected_revision:
        raise ValueError('Catalog record changed; reload before restoring')
    if kind!='possible_event' or status!='not_applicable':
        raise ValueError('This record has not been classified as an event/lineup')
    action=db.execute('''SELECT id,before_kind,before_status,revision_after FROM artist_classification_actions
        WHERE artist_id=? AND undone_at_utc IS NULL ORDER BY id DESC LIMIT 1''',(aid,)).fetchone()
    if not action:raise ValueError('No reversible classification found')
    stamp=storage.utc_now()
    with db:
        cur=db.execute('''UPDATE artists SET kind_hint=?,research_status=?,
            revision=revision+1,updated_at_utc=? WHERE id=? AND revision=?''',
            (action[1],action[2],stamp,aid,revision))
        if cur.rowcount!=1:raise ValueError('Catalog record changed; reload')
        db.execute('UPDATE artist_classification_actions SET undone_at_utc=? WHERE id=?',(stamp,action[0]))
    return {'restored':True,'artist_id':aid}


def queue_research(db,wid,artist_id,expected_revision):
    _linked_in_workspace(db,wid,artist_id)
    aid,name,display,kind,status,catalog,rev=_artist(db,artist_id)
    if rev!=expected_revision:raise ValueError('Catalog record changed; reload')
    if catalog!='active' or (kind=='possible_event' and status=='not_applicable'):
        raise ValueError('Event/lineup identities cannot be queued for artist research')
    if status!='unreviewed':
        raise ValueError('This record is already reviewed; choose Needs research in its metadata first')
    stamp=storage.utc_now()
    with db:
        db.execute('''INSERT INTO artist_research_requests
           (artist_id,workspace_id,state,requested_at_utc,updated_at_utc)
           VALUES(?,?,'requested',?,?)
           ON CONFLICT(artist_id) DO UPDATE SET
              workspace_id=excluded.workspace_id,state='requested',
              requested_at_utc=excluded.requested_at_utc,updated_at_utc=excluded.updated_at_utc''',
           (aid,wid,stamp,stamp))
    return {'queued':True,'artist_id':aid}


def cancel_research(db,wid,artist_id):
    # Requests can outlive their last linked event after a rematch/exclusion.
    stamp=storage.utc_now()
    with db:
        cur=db.execute("UPDATE artist_research_requests SET state='cancelled',updated_at_utc=? WHERE artist_id=? AND workspace_id=? AND state='requested'",(stamp,artist_id,wid))
    return {'cancelled':True,'artist_id':artist_id}


def completed_research(db, artist_id):
    stamp=storage.utc_now()
    with db:
        db.execute("UPDATE artist_research_requests SET state='completed',updated_at_utc=? WHERE artist_id=? AND state='requested'",(stamp,artist_id))


def queued_ids(db):
    if db.execute('PRAGMA user_version').fetchone()[0]<VERSION:
        return set()
    return {r[0] for r in db.execute("SELECT artist_id FROM artist_research_requests WHERE state='requested'")}


def workspace_queued(db,wid):
    """Return linked requests, including pending proposals, for UI cancellation."""
    return db.execute('''SELECT a.id,COALESCE(NULLIF(a.display_name,''),a.original_name),
               r.requested_at_utc,a.revision
        FROM artist_research_requests r JOIN artists a ON a.id=r.artist_id
        WHERE r.state='requested' AND r.workspace_id=?
        ORDER BY a.original_name COLLATE NOCASE''',(wid,)).fetchall()


def workspace_classified(db,wid):
    return db.execute('''SELECT a.id,COALESCE(NULLIF(a.display_name,''),a.original_name),a.revision
        FROM artists a WHERE a.kind_hint='possible_event' AND a.research_status='not_applicable'
        AND EXISTS (SELECT 1 FROM event_acts ea JOIN workspace_events we ON we.event_id=ea.event_id
            LEFT JOIN artist_identity_redirects ar ON ar.source_artist_id=ea.artist_id
            WHERE we.workspace_id=? AND (ea.artist_id=a.id OR ar.canonical_artist_id=a.id) AND we.review_state!='excluded')
        ORDER BY a.original_name COLLATE NOCASE''',(wid,)).fetchall()


def pending_requests(db,limit=50,offset=0,workspace_id=None):
    """Human-queued existing artist tasks, optionally scoped to a workspace."""
    rows=db.execute('''SELECT r.artist_id,r.workspace_id,r.requested_at_utc,
        a.original_name,a.display_name,a.website_url,a.style_text,a.image_filename,
        a.revision,a.research_status,a.kind_hint
        FROM artist_research_requests r JOIN artists a ON a.id=r.artist_id
        WHERE r.state='requested' AND a.catalog_status='active'
           AND a.research_status='unreviewed'
           AND (? IS NULL OR r.workspace_id=?)
        ORDER BY r.requested_at_utc,r.artist_id''',(workspace_id,workspace_id)).fetchall()
    latest_proposal={}
    for raw,created in db.execute("SELECT payload_json,created_at_utc FROM agent_proposals WHERE proposal_type='artist_metadata' AND status IN ('pending','processing','approved')"):
        try:
            item=json.loads(raw)
            if isinstance(item,dict) and isinstance(item.get('id'),str):
                aid=item['id']
                key=(aid,item.get('expected_revision'))
                latest_proposal[key]=max(latest_proposal.get(key,''),created or '')
        except (ValueError,TypeError):
            continue
    pending=[]
    for aid,wid,stamp,name,display,web,genre,image,rev,status,kind in rows:
        # Pending or approved proposals reflect an agent response.
        # Rejected proposals permit a new research attempt.
        if latest_proposal.get((aid,rev),'') >= stamp:continue
        appearances=[]
        for event_id,title,date,start,venue,town,advertised,event_url in db.execute('''SELECT DISTINCT
                e.id,e.title,e.event_date,e.start_time,
                COALESCE(NULLIF(v.display_name,''),NULLIF(v.source_name,''),e.advertised_venue,''),
                COALESCE(v.town,''),ea.advertised_name,e.event_url
            FROM event_acts ea JOIN events e ON e.id=ea.event_id
            LEFT JOIN venues v ON v.id=e.venue_id
            LEFT JOIN artist_identity_redirects ar ON ar.source_artist_id=ea.artist_id
            WHERE ea.artist_id=? OR ar.canonical_artist_id=?
            ORDER BY e.event_date DESC LIMIT 20''',(aid,aid)):
            appearances.append({'event_id':event_id,'title':title,'date':date,
                'start_time':start or '','venue':venue,'venue_town':town,
                'advertised_name':advertised,'event_url':event_url or ''})
        pending.append({'type':'artist_metadata','artist_id':aid,'id':aid,'workspace_id':wid,
            'name':name,'display_name':display or name,'website_url':web,
            'genre':genre,'image_filename':image,'expected_revision':rev,
            'appearances':appearances,'requested_at_utc':stamp})
    return {'total':len(pending),'limit':limit,'offset':offset,
            'items':pending[offset:] if limit is None else pending[offset:offset+limit]}
