"""Recovery of reviewed events and agent proposals."""
from __future__ import annotations

import html
import json
from urllib.parse import urlencode, quote

from . import event_extension, event_reconciliation, storage
from .canonical import normalize_name


def event_workspaces(db, event_id):
    if db.execute('PRAGMA user_version').fetchone()[0] < 4:
        return []
    return db.execute('''SELECT w.workspace_id,w.review_state,e.title,e.event_date,e.revision
        FROM workspace_events w JOIN events e ON e.id=w.event_id
        WHERE w.event_id=? ORDER BY w.workspace_id DESC''',(event_id,)).fetchall()


def proposal_events(db, proposal, limit=25):
    """Resolve currently related events; never assume a proposal changed their links."""
    wid=proposal.get('workspace_id')
    payload=proposal.get('payload') or {}
    kind=proposal.get('type')
    rows=[]
    if kind in ('event_metadata','event_add'):
        result=proposal.get('result') or {}
        applied=result.get('applied',result)
        eid=payload.get('id') or applied.get('event_id')
        if eid:rows=db.execute('SELECT id,title,event_date FROM events WHERE id=?',(eid,)).fetchall()
        elif kind=='event_add':
            rows=db.execute('SELECT e.id,e.title,e.event_date FROM events e JOIN workspace_events we ON we.event_id=e.id WHERE we.workspace_id=? AND e.title=? AND e.event_date=?',(wid,payload.get('title'),payload.get('date'))).fetchall()
    elif kind=='artist_metadata' and payload.get('id'):
        rows=db.execute('''SELECT DISTINCT e.id,e.title,e.event_date FROM events e
            JOIN event_acts ea ON ea.event_id=e.id
            LEFT JOIN artist_identity_redirects r ON r.source_artist_id=ea.artist_id
            LEFT JOIN workspace_events we ON we.event_id=e.id
            WHERE (ea.artist_id=? OR r.canonical_artist_id=?)
              AND (? IS NULL OR we.workspace_id=?)
            ORDER BY e.event_date DESC,e.title LIMIT ?''',
            (payload['id'],payload['id'],wid,wid,limit)).fetchall()
    elif kind in ('artist_create','artist_match'):
        name=payload.get('advertised_name') or ''
        if name.strip():
            query='''SELECT e.id,e.title,e.event_date,ea.advertised_name FROM event_acts ea
                JOIN events e ON e.id=ea.event_id
                LEFT JOIN workspace_events we ON we.event_id=e.id
                WHERE (? IS NULL OR we.workspace_id=?)
                ORDER BY e.event_date DESC,e.title'''
            key=normalize_name(name)
            seen=set()
            for eid,title,day,advertised in db.execute(query,(wid,wid)):
                if eid not in seen and normalize_name(advertised)==key:
                    rows.append((eid,title,day));seen.add(eid)
                    if len(rows)>=limit:break
            if not rows and wid is not None:
                # A non-performer decision may have physically removed the act.
                rows=[(eid,title,day) for eid,title,day in db.execute('SELECT e.id,e.title,e.event_date FROM events e JOIN workspace_events we ON we.event_id=e.id WHERE we.workspace_id=?',(wid,)) if normalize_name(title)==key]
    elif kind=='venue_metadata' and payload.get('id'):
        rows=db.execute('''SELECT DISTINCT e.id,e.title,e.event_date FROM events e
            JOIN workspace_events we ON we.event_id=e.id
            WHERE e.venue_id=? AND (? IS NULL OR we.workspace_id=?)
            ORDER BY e.event_date DESC LIMIT ?''', (payload['id'],wid,wid,limit)).fetchall()
    elif kind=='venue_create':
        name=payload.get('advertised_name') or ''
        if name:
            rows=db.execute('''SELECT DISTINCT e.id,e.title,e.event_date FROM events e
                JOIN workspace_events we ON we.event_id=e.id
                WHERE e.advertised_venue=? AND (? IS NULL OR we.workspace_id=?)
                ORDER BY e.event_date DESC LIMIT ?''',(name,wid,wid,limit)).fetchall()
    return rows[:limit]


def _validate(db,wid,event_id,expected_revision=None):
    rows=event_workspaces(db,event_id)
    current=next((r for r in rows if r[0]==wid),None)
    if current is None:raise ValueError('Event is not part of this workspace')
    if expected_revision is not None and current[4]!=expected_revision:
        raise ValueError('Event changed since this screen loaded; reload')
    if event_reconciliation._absorbed(db,event_id):
        raise ValueError('This event was merged into another; undo the merge before restarting it')
    return current


def return_event(db,wid,event_id,expected_revision,mode):
    """Explicit human recovery, scoped to one event and one workspace.

    review: return to Collect with links untouched. rematch: clear act links,
    direct artist URL overrides, and featured flags, but not event artwork,
    advertised event data, or original imported observations. Reversible via
    the revision-guarded event edit history, no new schema.
    """
    if mode not in ('review','rematch'):raise ValueError('Choose a valid return action')
    record=_validate(db,wid,event_id,expected_revision)
    if mode=='review':
        return event_reconciliation.review_event(db,wid,event_id,'needs_review',actor='local_user:revisit_event')
    before=event_extension.snapshot(db,event_id)
    if not before:raise ValueError('Event no longer exists')
    acts=before.get('acts',[])
    keys=list(dict.fromkeys(normalize_name(a['advertised_name']) for a in acts if normalize_name(a['advertised_name'])))
    saved_triage=db.execute('SELECT name_key,status,updated_at_utc FROM workspace_artist_triage WHERE workspace_id=?',(wid,)).fetchall()
    saved_triage=[r for r in saved_triage if r[0] in keys]
    saved_skips=db.execute("SELECT category,item_key,reason,created_at_utc FROM metadata_workspace_skips WHERE workspace_id=? AND category='artist'",(wid,)).fetchall()
    saved_skips=[r for r in saved_skips if r[1] in keys]
    saved_rejections=db.execute('SELECT name_key,artist_id,created_at_utc FROM workspace_artist_rejections WHERE workspace_id=?',(wid,)).fetchall()
    saved_rejections=[r for r in saved_rejections if r[0] in keys]
    has_links=any(a.get('artist_id') or a.get('link_override') or a.get('featured_image') for a in acts)
    # Even a currently-unmatched event can be held back by earlier triage/skip.
    changed=has_links or bool(saved_triage or saved_skips or saved_rejections) or record[1]!='needs_review'
    if not changed:return {'changed':False,'event_id':event_id,'review_state':'needs_review','keys':keys}
    stamp=storage.utc_now()
    rev=record[4]
    history_meta={'workspace_id':wid,'review_state':record[1],
                  'triage':saved_triage,'skips':saved_skips,'rejections':saved_rejections}
    saved_before={**before,'_recovery':history_meta}
    with db:
        # `with db` owns the transaction, and this version check prevents stale forms.
        current=db.execute('SELECT revision FROM events WHERE id=?',(event_id,)).fetchone()
        if current!=(rev,):raise ValueError('Event changed since this screen loaded; reload')
        for act in acts:
            db.execute('''UPDATE event_acts SET artist_id=NULL,link_override='',
                       title_start=NULL,title_end=NULL,featured_image=0 WHERE id=? AND event_id=?''',
                       (act['id'],event_id))
        db.execute('UPDATE events SET revision=revision+1,updated_at_utc=? WHERE id=? AND revision=?',(stamp,event_id,rev))
        db.execute("UPDATE workspace_events SET review_state='needs_review' WHERE workspace_id=? AND event_id=?",(wid,event_id))
        for key in keys:
            db.execute('DELETE FROM workspace_artist_triage WHERE workspace_id=? AND name_key=?',(wid,key))
            db.execute("DELETE FROM metadata_workspace_skips WHERE workspace_id=? AND category='artist' AND item_key=?",(wid,key))
            db.execute('DELETE FROM workspace_artist_rejections WHERE workspace_id=? AND name_key=?',(wid,key))
        after=event_extension.snapshot(db,event_id)
        history_id=db.execute('''INSERT INTO event_edit_history
          (event_id,revision_before,revision_after,action,before_json,after_json,actor,changed_at_utc)
          VALUES (?,?,?,'updated',?,?,?,?)''',
          (event_id,rev,rev+1,json.dumps(saved_before,ensure_ascii=False),
           json.dumps(after,ensure_ascii=False),'local_user:return_to_matching',stamp)).lastrowid
    return {'changed':True,'event_id':event_id,'revision':rev+1,'history_id':history_id,'keys':keys}


def undo_return(db,wid,event_id,history_id):
    row=db.execute('''SELECT revision_before,revision_after,before_json,actor
        FROM event_edit_history WHERE id=? AND event_id=?''',(history_id,event_id)).fetchone()
    if not row or row[3]!='local_user:return_to_matching':
        raise ValueError('Return-to-matching action not found')
    prior,after,raw,_=row
    data=json.loads(raw)
    meta=data.get('_recovery') or {}
    if meta.get('workspace_id')!=wid:raise ValueError('Action belongs to another workspace')
    _validate(db,wid,event_id,after)
    latest=db.execute('SELECT id FROM event_edit_history WHERE event_id=? ORDER BY id DESC LIMIT 1',(event_id,)).fetchone()
    if latest!=(history_id,):raise ValueError('Event was edited since return; cannot undo without losing work')
    saved=data['acts'];stamp=storage.utc_now()
    with db:
        for act in saved:
            exists=db.execute('SELECT 1 FROM event_acts WHERE id=? AND event_id=?',(act['id'],event_id)).fetchone()
            if not exists:raise ValueError('An act was removed since the return; cannot undo')
            db.execute('''UPDATE event_acts SET artist_id=?,link_override=?,title_start=?,title_end=?,featured_image=?
                          WHERE id=? AND event_id=?''',
                          (act.get('artist_id'),act.get('link_override') or '',act.get('title_start'),act.get('title_end'),
                           act.get('featured_image') or 0,act['id'],event_id))
        db.execute('UPDATE events SET revision=revision+1,updated_at_utc=? WHERE id=?',(stamp,event_id))
        db.execute('UPDATE workspace_events SET review_state=? WHERE workspace_id=? AND event_id=?',
                   (meta['review_state'],wid,event_id))
        for name,status,updated in meta.get('triage',[]):
            db.execute('''INSERT OR REPLACE INTO workspace_artist_triage(workspace_id,name_key,status,updated_at_utc)
                           VALUES(?,?,?,?)''',(wid,name,status,updated))
        for category,key,reason,created in meta.get('skips',[]):
            db.execute('''INSERT OR REPLACE INTO metadata_workspace_skips(workspace_id,category,item_key,reason,created_at_utc)
                           VALUES(?,?,?,?,?)''',(wid,category,key,reason,created))
        for name,artist,created in meta.get('rejections',[]):
            db.execute('''INSERT OR IGNORE INTO workspace_artist_rejections(workspace_id,name_key,artist_id,created_at_utc)
                           VALUES(?,?,?,?)''',(wid,name,artist,created))
        restored=event_extension.snapshot(db,event_id)
        db.execute('''INSERT INTO event_edit_history(event_id,revision_before,revision_after,action,
           before_json,after_json,actor,changed_at_utc) VALUES(?,?,?,'updated',?,?,?,?)''',
           (event_id,after,after+1,json.dumps(data,ensure_ascii=False),json.dumps(restored,ensure_ascii=False),
            'local_user:undo_return_to_matching',stamp))
    return {'undone':True,'event_id':event_id}


def return_artist_to_research(db,wid,artist_id,expected_revision):
    """Human-requested new research without changing identity, links or metadata."""
    event_reconciliation.workspace(db,wid)
    row=db.execute('''SELECT original_name,display_name,catalog_status,kind_hint,research_status,revision
        FROM artists WHERE id=?''',(artist_id,)).fetchone()
    if not row:raise ValueError('Artist does not exist')
    original,display,catalog,kind,status,rev=row
    if catalog!='active':raise ValueError('Retired legacy lineups must be restored before artist research')
    if kind=='possible_event' and status=='not_applicable':
        raise ValueError('This record is classified as an event or lineup. Restore it as an artist before researching.')
    if rev!=expected_revision:raise ValueError('Artist changed since this page loaded; reload')
    when=storage.utc_now()
    with db:
        # A deliberate new research cycle gets a fresh revision even when
        # already unreviewed, so previous responses cannot suppress the task.
        changed=db.execute('''UPDATE artists SET research_status='unreviewed',revision=revision+1,
            updated_at_utc=? WHERE id=? AND revision=?''',(when,artist_id,rev))
        if changed.rowcount!=1:raise ValueError('Artist was edited concurrently; reload')
        db.execute('''INSERT INTO catalog_metadata_edits(entity_type,entity_id,before_json,after_json,
            revision_before,revision_after,actor,created_at_utc)
            VALUES('artist',?,?,?,?,?,?,?)''',
            (artist_id,json.dumps({'research_status':status}),json.dumps({'research_status':'unreviewed'}),
             rev,rev+1,'local_user:return_to_research',when))
        db.execute('''INSERT INTO artist_research_requests
            (artist_id,workspace_id,state,requested_at_utc,updated_at_utc)
            VALUES(?,?,'requested',?,?)
            ON CONFLICT(artist_id) DO UPDATE SET workspace_id=excluded.workspace_id,
               state='requested',requested_at_utc=excluded.requested_at_utc,updated_at_utc=excluded.updated_at_utc''',
            (artist_id,wid,when,when))
    return {'artist_id':artist_id,'workspace_id':wid,'queued':True}


def artist_confirmation_page(db,csrf,wid,artist_id):
    event_reconciliation.workspace(db,wid)
    from .finalize_legacy import canonical_id
    if db.execute("SELECT 1 FROM artists WHERE id=? AND catalog_status='active'",(artist_id,)).fetchone():artist_id=canonical_id(db,'artist',artist_id)
    row=db.execute('''SELECT original_name,display_name,website_url,style_text,kind_hint,
               research_status,catalog_status,revision FROM artists WHERE id=?''',(artist_id,)).fetchone()
    if not row:raise ValueError('Artist not found')
    name,display,url,style,kind,status,catalog,revision=row
    h=lambda x:html.escape(str(x or ''),quote=True)
    body=['<section class="box"><h1>Return artist to agent research</h1>',
          '<h2>'+h(display or name)+'</h2><p>Website: '+h(url or 'Not supplied')+
          '<br>Genre: '+h(style or 'Not supplied')+'<br>Status: '+h(status)+'</p>',
          '<p>Adds the artist to Pending Agent Research. '
          'Existing metadata and event links are preserved. '
          'New findings require approval.</p>']
    if catalog!='active' or (kind=='possible_event' and status=='not_applicable'):
        body.append('<p>Restore this legacy/event identity as an artist first.</p>')
    else:
        body.append('<form method="post" action="/review/return-artist">'
                    '<input type="hidden" name="csrf" value="'+h(csrf)+'">'
                    '<input type="hidden" name="workspace" value="'+str(wid)+'">'
                    '<input type="hidden" name="artist" value="'+h(artist_id)+'">'
                    '<input type="hidden" name="revision" value="'+str(revision)+'">'
                    '<button type="submit">Send existing artist back to research</button></form>')
    body.append('<p><a href="/workflow/review?'+h(urlencode({'workspace':wid,'view':'proposals'}))+'">Cancel</a></p></section>')
    from .event_pages import layout
    return layout(''.join(body),'Return artist to research')


def artist_recovery_link(db,proposal):
    wid=proposal.get('workspace_id')
    if wid is None:return ''
    pid=(proposal.get('payload') or {}).get('id') if proposal.get('type')=='artist_metadata' else None
    if proposal.get('type')=='artist_create' and proposal.get('status')=='approved':
        result=proposal.get('result') or {}
        applied=result.get('applied',result)
        pid=applied.get('artist_id')
    if proposal.get('type')=='artist_match':pid=(proposal.get('payload') or {}).get('artist_id')
    if not pid or not db.execute('SELECT 1 FROM artists WHERE id=?',(pid,)).fetchone():return ''
    from .finalize_legacy import canonical_id
    if db.execute("SELECT 1 FROM artists WHERE id=? AND catalog_status='active'",(pid,)).fetchone():pid=canonical_id(db,'artist',pid)
    h=lambda x:html.escape(str(x or ''),quote=True)
    return '<p><a href="/workflow/recovery?'+h(urlencode({'workspace':wid,'artist':pid}))+'">Edit artist / linked events</a> · <a href="/review/return-artist?'+h(urlencode({'workspace':wid,'artist':pid}))+'">Return this artist to research</a></p>'


def confirmation_page(db,csrf,wid,event_id):
    merge=db.execute('SELECT id,keeper_event_id FROM event_reconciliations WHERE absorbed_event_id=? AND reversed_at_utc IS NULL ORDER BY id DESC LIMIT 1',(event_id,)).fetchone()
    if merge and any(r[0]==wid for r in event_workspaces(db,event_id)):
        from .event_pages import layout
        from .workflow_recovery import form,url
        return layout('<section class="box"><h1>Restore merged event</h1><p>This event was merged into another listing. Undoing the merge restores the original events and source associations. Existing undo safeguards still apply.</p><a href="'+url('/events/edit',id=merge[1])+'">Edit the kept event instead</a>'+form(csrf,wid,'/review/undo-merge','Undo merge',{'action_id':merge[0]},'/workflow/collect?'+urlencode({'workspace':wid}))+'</section>','Restore merged event')
    rec=_validate(db,wid,event_id)
    acts=db.execute('SELECT advertised_name,artist_id,link_override FROM event_acts WHERE event_id=? ORDER BY position',(event_id,)).fetchall()
    h=lambda x:html.escape(str(x or ''),quote=True)
    def action(mode,title,help_text):
        return ('<section class="box"><h2>'+title+'</h2><p>'+help_text+'</p>'
             '<form method="post" action="/review/return-event">'
             '<input type="hidden" name="csrf" value="'+h(csrf)+'">'
             '<input type="hidden" name="workspace" value="'+str(wid)+'">'
             '<input type="hidden" name="event" value="'+h(event_id)+'">'
             '<input type="hidden" name="revision" value="'+str(rec[4])+'">'
             '<input type="hidden" name="mode" value="'+mode+'">'
             '<button type="submit">'+title+'</button></form></section>')
    other=[r[0] for r in event_workspaces(db,event_id) if r[0]!=wid]
    body=['<section class="box"><h1>Return event to workflow</h1>',
         '<h2>'+h(rec[2])+'</h2><p>'+h(rec[3])+' · Workspace '+str(wid)+
         ' · Current review status: '+h(rec[1])+'</p><p>Current performer entries: '+
         (', '.join(h(n)+(' (matched)' if aid else '') for n,aid,_ in acts) or 'none')+'</p></section>',
         ('<p><strong>This event also appears in workspaces '+', '.join(str(w) for w in other)+'.</strong> Performer associations are shared across workspaces; re-matching them here affects those listings too.</p>' if other else ''),
         action('review','Revisit event review',
                'Move this event back to Collect &amp; deduplicate. Keep its existing artist links, photographs and metadata.'),
         ('<p>No performer rows remain. <a href="/events/edit?id='+quote(event_id,safe='')+'">Open the event editor to add or split performers</a>.</p>' if not acts else ''),
         action('rematch','Re-match performers',
                'Move the event back into review and clear its current performer associations, direct performer URLs and thumbnail-selection flags. '
                'The advertised names, event title, event artwork, original imported data and artist catalog records are preserved. '
                'Names return to Quick matching, including split and search controls. This can be undone before any further edits.'),
         '<p><a href="/events/edit?id='+quote(event_id,safe='')+'">Cancel and return to event</a></p>']
    from .event_pages import layout
    return layout(''.join(body),'Return event to workflow')


def event_links(db,csrf,proposal):
    """Shared review navigation for pending, rejected and approved proposals."""
    rows=proposal_events(db,proposal)
    wid=proposal.get('workspace_id')
    if not rows:return ''
    h=lambda x:html.escape(str(x or ''),quote=True)
    out=['<details class="agent-return-events"'+(' open' if len(rows)<=3 else '')+'><summary>Revisit linked events / performer matching ('+str(len(rows))+')</summary>',
         '<p>Each event can be returned to review or have its performer associations cleared for manual re-matching. '
         'Proposals and catalog artists are preserved.</p><ul>']
    for eid,title,date in rows:
        workspaces=event_workspaces(db,eid)
        use=wid if any(w[0]==wid for w in workspaces) else (workspaces[0][0] if workspaces else None)
        if use is None:continue
        out.append('<li><a href="/review/return?'+h(urlencode({'workspace':use,'event':eid}))+'">'+
                   h(title)+' ('+h(date)+')</a> · <a href="/events/edit?id='+quote(eid,safe='')+'">Edit event</a></li>')
    return ''.join(out)+'</ul></details>'
