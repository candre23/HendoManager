"""Event review and duplicate reconciliation pages."""
from __future__ import annotations
import html
from urllib.parse import urlencode, quote
from .import_inspection_pages import layout
from . import event_reconciliation as core
from .quality_audit import assess_existing, _events
from .event_extension import search_venues
from .canonical import normalize_name


def h(value):return html.escape(str(value if value is not None else ''),quote=True)

CSS='''<style>
.review-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.review-side{background:#f6f8fb;padding:12px;border-radius:7px;overflow-wrap:anywhere}
.review-side p{margin:6px 0}
.review-side pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0 10px;font-size:12px}
.review-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:10px}
.review-actions form{display:inline;margin:0}
.review-actions button{font-size:14px}
.review-actions button.secondary{background:#e5ecf4;color:#1d3448;border:1px solid #b9cadd}
.review-actions button.danger{background:#8c3434;color:white}
.review-badge{font-size:12px;padding:3px 8px;border-radius:14px;background:#e8eef5}
.review-heading{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px}
@media(max-width:700px){.review-grid{grid-template-columns:1fr}}
</style>'''


def _wrap(body,title):
    page=layout(body,title)
    return page.replace('</head>',CSS+'</head>').replace('</body>','<script src="/assets/phase2e_review.js" defer></script></body>')


def _form(csrf,action,fields,label,style='secondary',confirm=''):
    hidden=''.join(f'<input type="hidden" name="{h(k)}" value="{h(v)}">' for k,v in fields.items())
    question=f' data-confirm="{h(confirm)}"' if confirm else ''
    return (f'<form method="post" action="{h(action)}"><input type="hidden" name="csrf" value="{h(csrf)}">'
            +hidden+f'<button class="{style}" type="submit"{question}>{h(label)}</button></form>')


def _workspace_selector(db,wid):
    options=db.execute('SELECT id,start_date,end_date FROM workspaces ORDER BY id DESC').fetchall()
    htmlparts=['<form class="box" method="get" action="/review/queue"><label>Workspace <select name="workspace">']
    for id,start,end in options:
        htmlparts.append(f'<option value="{id}"'+(' selected' if id==wid else '')+f'>#{id}: {h(start)} to {h(end)}</option>')
    htmlparts.append('</select></label> <button>View workspace</button></form>')
    return ''.join(htmlparts)


def _event_thumbnail(db,event_id):
    if db.execute('PRAGMA user_version').fetchone()[0]<8:return ''
    from .matching_pages import image_preview
    row=db.execute('SELECT artwork_filename,venue_id FROM events WHERE id=?',(event_id,)).fetchone()
    if not row:return ''
    art=row[0]
    if not art:
        found=db.execute('''SELECT a.image_filename FROM event_acts ea JOIN artists a ON a.id=ea.artist_id
            WHERE ea.event_id=? AND a.image_filename!='' ORDER BY ea.position LIMIT 1''',(event_id,)).fetchone()
        art=found[0] if found else ''
    if not art and row[1]:
        found=db.execute('SELECT image_filename FROM venues WHERE id=?',(row[1],)).fetchone()
        art=found[0] if found else ''
    return image_preview(art,'Event thumbnail') if art else ''


def _source_details(db,event_id):
    detail=core.event_detail(db,event_id)
    out=[]
    # The main review card already shows the thumbnail.
    if detail['acts']:
        out.append('<p><b>Acts:</b> '+h(', '.join(a['name'] for a in detail['acts']))+'</p>')
    if detail['event_url']:out.append('<p>Event URL: '+h(detail['event_url'])+'</p>')
    if detail['artwork_url']:out.append('<p>Poster: '+h(detail['artwork_url'])+'</p>')
    if not detail['observations']:out.append('<p><small>Manually created event; no source observation</small></p>')
    for item in detail['observations'][:6]:
        out.append('<details><summary>'+h(item['source_key'])+'</summary><pre>'+h(item['raw_text'])+'</pre></details>')
    if len(detail['observations'])>6:out.append('<small>Additional sources available in event editor</small>')
    return ''.join(out)


def queue_page(db,csrf,params):
    raw=(params.get('workspace') or [''])[0]
    w=core.workspace(db,int(raw) if raw.isdecimal() else None);wid=w['id']
    events=_events(db,wid)
    findings,_=assess_existing([e for e in events if e['review_state']!='excluded'])
    reasons={}
    for f in findings:reasons.setdefault(f['event_id'],set()).add(f['reason'])
    # Only show still-actionable import warnings. An earlier duplicate warning
    # does not remain actionable after its last pending pair has been resolved.
    unresolved=db.execute('''SELECT e.id, e.venue_id, o.warnings_json
       FROM workspace_events we JOIN events e ON e.id=we.event_id
       JOIN observation_resolutions o ON o.event_id=e.id
       WHERE we.workspace_id=? AND we.review_state='needs_review' ''', (wid,)).fetchall()
    for eid,venue_id,warns in unresolved:
        try:
            import json
            raw_reasons=json.loads(warns or '[]')
        except (ValueError,TypeError):
            raw_reasons=[]
        for reason in raw_reasons:
            if reason=='time_meridiem_inferred':continue
            if reason in ('unmatched_venue','ambiguous_venue') and venue_id:continue
            if reason=='possible_duplicate_event':
                pending_pair=db.execute('''SELECT 1 FROM event_match_suggestions m
                  JOIN workspace_events a ON a.event_id=m.left_event_id AND a.workspace_id=?
                  JOIN workspace_events b ON b.event_id=m.right_event_id AND b.workspace_id=?
                  WHERE m.status='pending' AND a.review_state!='excluded' AND b.review_state!='excluded'
                    AND (m.left_event_id=? OR m.right_event_id=?) LIMIT 1''',(wid,wid,eid,eid)).fetchone()
                if not pending_pair:continue
            if reason.startswith('ambiguous_artist:'):
                person=normalize_name(reason.split(':',1)[1])
                acts=db.execute('SELECT advertised_name,artist_id FROM event_acts WHERE event_id=?',(eid,)).fetchall()
                if any(artist_id and normalize_name(name)==person for name,artist_id in acts):continue
            reasons.setdefault(eid,set()).add(reason)
    # Unresolved importer states with no remaining active warning are still
    # shown for a one-click Keep decision, but no phantom duplicate badge.
    # This keeps the workspace review state truthful for eventual publication.
    filtered=[e for e in events if (e['review_state']=='needs_review' or
              (e['review_state']=='imported' and reasons.get(e['id'])))]
    filtered=[e for e in filtered if not db.execute('''SELECT 1 FROM event_reconciliations
        WHERE absorbed_event_id=? AND reversed_at_utc IS NULL''',(e['id'],)).fetchone()]
    filtered.sort(key=lambda e:(e['event_date'],e['start_time'] or '',e['advertised_venue'] or ''))
    count_merged=db.execute('''SELECT COUNT(*) FROM event_reconciliations WHERE workspace_id=? AND reversed_at_utc IS NULL''',(wid,)).fetchone()[0]
    pending=db.execute('''SELECT COUNT(*) FROM event_match_suggestions m
      JOIN workspace_events a ON a.event_id=m.left_event_id AND a.workspace_id=?
      JOIN workspace_events b ON b.event_id=m.right_event_id AND b.workspace_id=?
      WHERE m.status='pending' AND a.review_state!='excluded' AND b.review_state!='excluded' ''',(wid,wid)).fetchone()[0]
    out=[_workspace_selector(db,wid),'<div class="box review-heading"><div><b>Review queue</b><br><small>'+str(len(filtered))+' events requiring attention · '+str(pending)+' duplicate pairs · '+str(count_merged)+' reconciled</small></div><a href="/review/duplicates?workspace='+str(wid)+'">Review duplicate pairs</a></div>',
         '<p><small>Keep or exclude events. Undo decisions in History.</small></p>']
    if filtered:
        out.append('<form id="review-batch" method="post" action="/review/bulk"><input type="hidden" name="csrf" value="'+h(csrf)+'"><input type="hidden" name="workspace" value="'+str(wid)+'">'
                   '<button type="submit" name="decision" value="confirmed" data-confirm="Keep all selected events?">Keep selected</button> '
                   '<button type="submit" name="decision" value="excluded" data-confirm="Exclude ALL selected events from this workspace? Original data is retained.">Exclude selected</button> '
                   '<button type="button" id="review-select-all">Select shown</button></form>')
    for e in filtered[:150]:
        eid=e['id']; badges=', '.join(sorted(reasons.get(eid,()))) or 'Previous warning resolved; confirm to clear'
        preview=_event_thumbnail(db,eid)
        out.append('<div class="box"><div class="review-heading"><div style="display:flex;gap:10px;align-items:center">'+preview+
                   '<div><label><input type="checkbox" form="review-batch" name="event" class="review-select" value="'+h(eid)+'"> <b>'+h(e['title'])+'</b></label><br><small>'+h(e['event_date'])+' '+h(e['start_time'])+' · '+h(e['advertised_venue'])+'</small></div></div><span class="review-badge">'+h(badges)+'</span></div>')
        out.append('<div class="review-actions">'
                   +_form(csrf,'/review/event',{'workspace':wid,'event':eid,'decision':'confirmed'},'Keep / Confirm')
                   +_form(csrf,'/review/event',{'workspace':wid,'event':eid,'decision':'excluded'},'Exclude','danger',
                          'Exclude this event from the workspace? Original information will be retained.')
                   +'<a href="/events/edit?id='+quote(eid)+'">Edit</a>')
        if not e['venue_id']:
            out.append(' <a href="/review/venue?workspace='+str(wid)+'&event='+quote(eid)+'">Match / create venue</a>')
        if any(x.startswith('ambiguous_artist:') for x in reasons.get(eid,())):
            out.append(' <a href="/review/artist?workspace='+str(wid)+'&event='+quote(eid)+'">Match artist</a>')
        if 'daytime_listing_at_night' in reasons.get(eid,()):
            from .performer_review_pages import timed_fix_button
            out.append(timed_fix_button(db,csrf,wid,eid))
        out.append('</div><details><summary>Original source / details</summary>'+_source_details(db,eid)+'</details></div>')
    if not filtered:out.append('<div class="box">No currently flagged events in this workspace.</div>')
    out.append('<div class="box"><b>Recent decisions</b><p><a href="/review/history?workspace='+str(wid)+'">History and undo</a> · <a href="/review/duplicates?workspace='+str(wid)+'">Duplicate review</a> · <a href="/review/venues?workspace='+str(wid)+'">Venue aliases</a></p></div>')
    return _wrap(''.join(out),'Review queue')


def duplicate_page(db,csrf,params):
    raw=(params.get('workspace') or [''])[0];w=core.workspace(db,int(raw) if raw.isdecimal() else None);wid=w['id']
    status=(params.get('status') or ['pending'])[0]
    if status not in ('pending','same','different','deferred','all'):status='pending'
    sql='''SELECT m.id,m.score,m.reason,m.status,m.left_event_id,m.right_event_id
      FROM event_match_suggestions m
      JOIN workspace_events a ON a.event_id=m.left_event_id AND a.workspace_id=?
      JOIN workspace_events b ON b.event_id=m.right_event_id AND b.workspace_id=?
      WHERE (?='all' OR m.status=?) AND (?!='pending' OR (a.review_state!='excluded' AND b.review_state!='excluded'))
      ORDER BY CASE WHEN m.status='pending' THEN 0 ELSE 1 END,m.score DESC,m.id LIMIT 150'''
    rows=db.execute(sql,(wid,wid,status,status,status)).fetchall()
    out=['<div class="box"><b>Duplicate reconciliation</b><p>Choose which event to keep. Both original records are preserved; undo merges in History.</p><p>Show: '+', '.join('<a href="/review/duplicates?'+h(urlencode({'workspace':wid,'status':s}))+'">'+h(s.title())+'</a>' for s in ('pending','same','different','deferred','all'))+'</p></div>']
    for sid,score,reason,current,a,b in rows:
        absorbed_a=bool(db.execute('SELECT 1 FROM event_reconciliations WHERE absorbed_event_id=? AND reversed_at_utc IS NULL',(a,)).fetchone())
        absorbed_b=bool(db.execute('SELECT 1 FROM event_reconciliations WHERE absorbed_event_id=? AND reversed_at_utc IS NULL',(b,)).fetchone())
        details=[core.event_detail(db,a),core.event_detail(db,b)]
        out.append('<div class="box"><div class="review-heading"><b>Suggestion #'+str(sid)+'</b><span class="review-badge">'+str(score)+'/100 · '+h('Same venue / overlapping event times' if reason=='same_venue_time_overlap' else reason)+' · '+h(current)+'</span></div><div class="review-grid">')
        for d in details:
            out.append('<div class="review-side"><b>'+h(d['title'])+'</b><p>'+h(d['date'])+' '+h(d['start'])+'–'+h(d['end'])+'<br>'+h(d['venue'])+'</p>')
            out.append('<a href="/events/edit?id='+quote(d['id'])+'">Edit this event</a>'+_source_details(db,d['id'])+'</div>')
        out.append('</div><div class="review-actions">')
        if not (absorbed_a or absorbed_b) and current in ('pending','deferred','same'):
            for keeper in (a,b):
                name=details[0]['title'] if keeper==a else details[1]['title']
                out.append(_form(csrf,'/review/merge',{'workspace':wid,'suggestion':sid,'keeper':keeper},
                                 'Keep '+name[:45]+' / Merge', 'secondary'))
        if not (absorbed_a or absorbed_b):
            for decision in ('different','deferred','pending'):
                if decision!=current:
                    out.append(_form(csrf,'/event-match/decision',{'id':sid,'decision':decision},
                                     {'different':'Not duplicate','deferred':'Later','pending':'Reopen'}[decision]))
        else:out.append('<span class="review-badge">Already merged · use History to undo</span>')
        va,vb=details[0]['venue_id'],details[1]['venue_id']
        if va and vb and va!=vb:
            out.append('<a href="/review/venue?'+h(urlencode({'workspace':wid,'event':a,'source':vb,'target':va}))+'">Confirm venue B is venue A</a>')
        out.append('</div></div>')
    if not rows:out.append('<div class="box">No candidate pairs under this filter.</div>')
    return _wrap(''.join(out),'Duplicate review')


def venue_page(db,csrf,params):
    raw=(params.get('workspace') or [''])[0];w=core.workspace(db,int(raw) if raw.isdecimal() else None);wid=w['id']
    eid=(params.get('event') or [''])[0];query=(params.get('q') or [''])[0][:90]
    source=(params.get('source') or [''])[0];target=(params.get('target') or [''])[0]
    event=core.event_detail(db,eid) if eid else None
    if not event and not source:return _wrap('<div class="box">Select a flagged event or a venue identity candidate.</div>','Match venue')
    name=event['venue'] if event else db.execute('SELECT source_name FROM venues WHERE id=?',(source,)).fetchone()[0]
    candidates=search_venues(db,query or name,25)
    out=['<div class="box"><b>Confirm a venue identity</b><p>Advertised name: <strong>'+h(name)+'</strong>. Select a venue to save its alias for future imports.</p>',
         '<p><a href="#new-venue">Not in the catalog? Create a new venue</a></p><form method="get" action="/review/venue">'
         +'<input type="hidden" name="workspace" value="'+str(wid)+'"><input type="hidden" name="event" value="'+h(eid)+'">'
         +'<input type="hidden" name="source" value="'+h(source)+'">'
         +'<label>Search venues <input name="q" value="'+h(query or name)+'"></label> <button>Search</button></form></div>']
    if target and not any(r['id']==target for r in candidates):
        targetrow=db.execute('SELECT id,source_name,display_name FROM venues WHERE id=?',(target,)).fetchone()
        if targetrow:candidates.insert(0,dict(zip(('id','name','display_name'),targetrow)))
    for c in candidates:
        cid=c['id'];fields={'workspace':wid,'canonical':cid,'alias':name,'source':source,'event':eid}
        preview=''
        if db.execute('PRAGMA user_version').fetchone()[0]>=8:
            from .matching_pages import image_preview
            filename=db.execute('SELECT image_filename FROM venues WHERE id=?',(cid,)).fetchone()[0]
            preview=image_preview(filename,c['name'])
        out.append('<div class="box review-heading"><div style="display:flex;align-items:center;gap:12px">'+preview+
                   '<div><b>'+h(c['display_name'] or c['name'])+'</b><br><small>'+h(c['name'])+'</small></div></div>'
                   +_form(csrf,'/review/venue-confirm',fields,'Use this venue','secondary',
                          'Confirm this advertised name refers to the selected venue?')+'</div>')
    if eid and event and not event['venue_id']:
        if db.execute('PRAGMA user_version').fetchone()[0]>=8:
            out.append('<div class="box">This is a new venue? <a href="/metadata?workspace='+str(wid)+'#new-venues">'
                       'Create and enrich it in Workspace metadata, including its thumbnail</a>.</div>')
        else:
            from .performer_review_pages import venue_create_form
            out.append(venue_create_form(csrf,wid,eid,name))
    if not candidates:out.append('<div class="box">No existing match found. Search again or create a new venue below.</div>')
    return _wrap(''.join(out),'Match venue')


def venues_page(db,params):
    wid=core.workspace(db,int((params.get('workspace') or [''])[0]) if (params.get('workspace') or [''])[0].isdecimal() else None)['id']
    rows=db.execute('''SELECT va.alias_text,v.display_name,va.review_status FROM venue_aliases va
      JOIN venues v ON v.id=va.venue_id WHERE va.review_status='confirmed'
      ORDER BY va.id DESC LIMIT 80''').fetchall()
    out=['<div class="box"><b>Confirmed venue aliases</b><p>Confirmed aliases are used for future imports.</p></div>']
    for name,display,status in rows:out.append('<div class="box">'+h(name)+' → <b>'+h(display)+'</b></div>')
    return _wrap(''.join(out),'Venue aliases')


def history_page(db,csrf,params):
    wid=core.workspace(db,int((params.get('workspace') or [''])[0]) if (params.get('workspace') or [''])[0].isdecimal() else None)['id']
    out=['<div class="box"><b>Recent review actions</b><p>Undo is available unless conflicting edits have been made.</p></div>']
    rows=db.execute('''SELECT a.id,e.title,a.old_state,a.new_state,a.undone_at_utc
       FROM event_review_actions a JOIN events e ON e.id=a.event_id WHERE a.workspace_id=? ORDER BY a.id DESC LIMIT 60''',(wid,)).fetchall()
    out.append('<h2>Event decisions</h2>')
    for aid,title,old,new,undone in rows:
        out.append('<div class="box review-heading"><div>'+h(title)+' · '+h(old)+' → '+h(new)
                   +(' · <small>undone</small>' if undone else '')+'</div>')
        if not undone:out.append(_form(csrf,'/review/undo-event',{'action_id':aid,'workspace':wid},'Undo'))
        out.append('</div>')
    rows=db.execute('''SELECT m.id,a.title,b.title,m.reversed_at_utc FROM event_reconciliations m
      JOIN events a ON a.id=m.keeper_event_id JOIN events b ON b.id=m.absorbed_event_id
      WHERE m.workspace_id=? ORDER BY m.id DESC LIMIT 60''',(wid,)).fetchall()
    out.append('<h2>Event merges</h2>')
    for aid,keep,absorb,reversed_at in rows:
        out.append('<div class="box review-heading"><div>Kept <b>'+h(keep)+'</b> · absorbed '+h(absorb)
                   +(' · <small>undone</small>' if reversed_at else '')+'</div>')
        if not reversed_at:out.append(_form(csrf,'/review/undo-merge',{'action_id':aid,'workspace':wid},'Undo merge','secondary',
                                        'Reverse this merge and restore the original observation links?'))
        out.append('</div>')
    rows=db.execute("""SELECT id,alias_text,canonical_venue_id,undone_at_utc FROM venue_review_actions
              ORDER BY id DESC LIMIT 60""").fetchall()
    out.append('<h2>Venue matches</h2>')
    for aid,alias,target,undone in rows:
        venue=db.execute('SELECT display_name FROM venues WHERE id=?',(target,)).fetchone()
        out.append('<div class="box review-heading"><div>'+h(alias)+' → '+h(venue[0] if venue else target)
                  +(' · <small>undone</small>' if undone else '')+'</div>')
        if not undone:out.append(_form(csrf,'/review/undo-venue',{'action_id':aid,'workspace':wid},'Undo venue alias'))
        out.append('</div>')
    if db.execute('PRAGMA user_version').fetchone()[0]>=6:
        rows=db.execute('''SELECT a.id,e.title,act.advertised_name,a.undone_at_utc
          FROM artist_review_actions a JOIN events e ON e.id=a.event_id
          JOIN event_acts act ON act.id=a.act_id WHERE a.workspace_id=? ORDER BY a.id DESC LIMIT 60''',(wid,)).fetchall()
        out.append('<h2>Artist matches</h2>')
        for aid,title,act,undone in rows:
            out.append('<div class="box review-heading"><div>'+h(title)+' · '+h(act)+(' · undone' if undone else '')+'</div>')
            if not undone:out.append(_form(csrf,'/review/undo-artist',{'action_id':aid,'workspace':wid},'Undo artist match'))
            out.append('</div>')
        rows=db.execute('''SELECT a.id,e.title,a.old_start,a.new_start,a.undone_at_utc
          FROM event_time_actions a JOIN events e ON e.id=a.event_id WHERE a.workspace_id=? ORDER BY a.id DESC LIMIT 60''',(wid,)).fetchall()
        out.append('<h2>Time corrections</h2>')
        for aid,title,before,after,undone in rows:
            out.append('<div class="box review-heading"><div>'+h(title)+' · '+h(before)+' → '+h(after)+(' · undone' if undone else '')+'</div>')
            if not undone:out.append(_form(csrf,'/review/undo-time',{'action_id':aid,'workspace':wid},'Undo time fix'))
            out.append('</div>')
        rows=db.execute('''SELECT a.id,e.title,a.venue_id,a.undone_at_utc
          FROM venue_creation_actions a JOIN events e ON e.id=a.event_id WHERE a.workspace_id=? ORDER BY a.id DESC LIMIT 60''',(wid,)).fetchall()
        out.append('<h2>Newly created venues</h2>')
        for aid,title,vid,undone in rows:
            venue=db.execute('SELECT display_name FROM venues WHERE id=?',(vid,)).fetchone()
            out.append('<div class="box review-heading"><div>'+h(title)+' · '+h(venue[0] if venue else vid)+(' · undone' if undone else '')+'</div>')
            if not undone:out.append(_form(csrf,'/review/undo-venue-create',{'action_id':aid,'workspace':wid},'Undo venue creation'))
            out.append('</div>')
    return _wrap(''.join(out),'Review history')
