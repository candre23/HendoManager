"""Searchable, human-only recovery controls for all workspace states.

Existing action handlers retain revision, CSRF and undo checks. No schema changes.
"""
from urllib.parse import urlencode
import html
import json
from . import catalog_metadata as meta, matching_pages
from .canonical import normalize_name


def h(value):
    return html.escape(str(value if value is not None else ''),quote=True)


def url(path, **args):
    return h(path+'?'+urlencode(args))


def form(csrf,wid,action,label,fields=None,back=None):
    fields={**(fields or {}),'csrf':csrf,'workspace':wid}
    if back:fields['workflow_return']=back
    return '<form method="post" action="'+h(action)+'" style="display:inline-block;margin:4px 8px 4px 0">'+''.join('<input type="hidden" name="'+h(k)+'" value="'+h(v)+'">' for k,v in fields.items())+'<button type="submit" class="secondary">'+h(label)+'</button></form>'


def event_row(db,csrf,wid,eid,title,date,state):
    merge=db.execute('SELECT id,keeper_event_id FROM event_reconciliations WHERE absorbed_event_id=? AND reversed_at_utc IS NULL ORDER BY id DESC LIMIT 1',(eid,)).fetchone()
    back='/workflow/recovery?'+urlencode({'workspace':wid})
    out=['<div class="prep-card"><strong>'+h(title)+'</strong> · '+h(date)+' · '+h('merged' if merge else state or 'not in workspace'),'<div>']
    if merge:
        out.append('<a href="'+url('/events/edit',id=merge[1])+'">Edit kept event</a> · <a href="'+url('/review/return',workspace=wid,event=eid)+'">Restore merged event</a>')
    else:
        out.append('<a href="'+url('/events/edit',id=eid)+'">Edit event / performers / venue</a>')
        if state is not None:
            out.append(' · <a href="'+url('/review/return',workspace=wid,event=eid)+'">Return to review / re-match</a>')
            if state=='excluded':
                out.append(form(csrf,wid,'/review/event','Restore to review',{'event':eid,'decision':'needs_review'},'/workflow/collect?'+urlencode({'workspace':wid})))
    return ''.join(out)+'</div></div>'


def artist_detail(db,csrf,wid,aid):
    from .finalize_legacy import canonical_id
    # Retired lineups must remain independently restorable.
    if db.execute("SELECT 1 FROM artists WHERE id=? AND catalog_status='active'",(aid,)).fetchone():aid=canonical_id(db,'artist',aid)
    row=db.execute('SELECT original_name,display_name,image_filename,kind_hint,catalog_status,revision,research_status FROM artists WHERE id=?',(aid,)).fetchone()
    if not row:raise ValueError('Artist not found')
    name,display,image,kind,catalog,rev,research=row
    back='/workflow/recovery?'+urlencode({'workspace':wid,'artist':aid})
    out=['<section class="prep-card"><h2>'+h(display or name)+'</h2><p>Catalog: '+h(catalog)+' · '+h(research)+'</p>']
    if catalog=='active':
        item=meta._catalog_row(db,'artist',aid)
        item['display_name']=display or name
        markup=matching_pages.catalog_form(csrf,wid,'artist',aid,item,image)
        markup=markup.replace('<form method="post" action="/metadata/catalog">','<form method="post" action="/metadata/catalog"><input type="hidden" name="workflow_return" value="'+h(back)+'">',1)
        out.append(markup)
        if kind=='possible_event' and research=='not_applicable':
            out.append(form(csrf,wid,'/metadata/restore-existing-artist','Restore as artist',{'artist_id':aid,'revision':rev},back))
        else:
            out.append('<p><a href="'+url('/review/return-artist',workspace=wid,artist=aid)+'">Send to agent for research</a></p>')
            if db.execute('SELECT 1 FROM artist_research_requests WHERE artist_id=? AND state=\'requested\' AND workspace_id=?',(aid,wid)).fetchone():
                out.append(form(csrf,wid,'/metadata/cancel-existing-artist-research','Remove from research queue',{'artist_id':aid},back))
            if db.execute('SELECT 1 FROM event_acts ea JOIN workspace_events we ON we.event_id=ea.event_id WHERE ea.artist_id=? AND we.workspace_id=? AND we.review_state!=\'excluded\'',(aid,wid)).fetchone():
                out.append(form(csrf,wid,'/metadata/classify-event','Event / lineup, not an artist',{'artist_id':aid,'revision':rev},back))
    else:
        out.append('<p><a href="/identity/retired">Restore retired identity</a> before editing or research.</p>')
    out.append('<h3>Appearances in this workspace (including excluded / merged)</h3>')
    rows=db.execute('''SELECT DISTINCT e.id,e.title,e.event_date,we.review_state FROM events e
        JOIN event_acts a ON a.event_id=e.id JOIN workspace_events we ON we.event_id=e.id AND we.workspace_id=?
        LEFT JOIN artist_identity_redirects r ON r.source_artist_id=a.artist_id
        WHERE a.artist_id=? OR r.canonical_artist_id=? ORDER BY e.event_date,e.title''',(wid,aid,aid)).fetchall()
    for record in rows:out.append(event_row(db,csrf,wid,*record))
    if not rows:out.append('<p>No linked appearances in this workspace. The catalog record can still be edited.</p>')
    return ''.join(out)+'</section>'


def page(db,csrf,params):
    from . import workflow_pages
    wid,allws=workflow_pages.active_workspace(db,params)
    if wid is None:return matching_pages.wrap('<p>No workspace available.</p>','Find / revisit')
    q=(params.get('q') or [''])[0].strip()[:200]; aid=(params.get('artist') or [''])[0]
    criteria=(params.get('state') or ['all'])[0]
    base='/workflow/recovery?'+urlencode({'workspace':wid})
    out=['<h1>Find / revisit any event or artist</h1><p>Find records in any review state. Re-match performers separately from editing artist metadata.</p>',
         '<p><a href="'+url('/workflow/collect',workspace=wid)+'">Collect &amp; deduplicate</a> · <a href="'+url('/workflow/review',workspace=wid,view='matches')+'">Quick matching</a> · <a href="'+url('/workflow/finish',workspace=wid)+'">Complete &amp; publish</a></p>',
         '<form method="get" action="/workflow/recovery"><input type="hidden" name="workspace" value="'+str(wid)+'"><label>Search event title, venue or artist name<input type="search" name="q" value="'+h(q)+'"></label><label>Event state<select name="state">'+''.join('<option value="'+s+'"'+(' selected' if criteria==s else '')+'>'+h(s.replace('_',' ').title())+'</option>' for s in ('all','needs_review','confirmed','imported','excluded','merged'))+'</select></label><button>Search</button></form>']
    if aid:
        out.append(artist_detail(db,csrf,wid,aid))
    # Include all events, not just the unfinished subset. Filter before output,
    # and use normal pagination instead of silently truncating recovery lists.
    rows=db.execute('''SELECT e.id,e.title,e.event_date,we.review_state,e.advertised_venue,
        EXISTS(SELECT 1 FROM event_reconciliations r WHERE r.absorbed_event_id=e.id AND r.reversed_at_utc IS NULL)
        FROM workspace_events we JOIN events e ON e.id=we.event_id WHERE we.workspace_id=? ORDER BY e.event_date,e.start_time,e.title''',(wid,)).fetchall()
    events=[]
    for eid,title,day,state,venue,merged in rows:
        if criteria!='all' and criteria!=('merged' if merged else state):continue
        if q and q.casefold() not in (title+' '+(venue or '')+' '+ ' '.join(r[0] for r in db.execute('SELECT advertised_name FROM event_acts WHERE event_id=?',(eid,)))).casefold():continue
        events.append((eid,title,day,state))
    try:offset=max(0,int((params.get('offset') or ['0'])[0]))
    except ValueError:offset=0
    out.append('<details class="prep-card"'+(' open' if not aid else '')+'><summary>Workspace events ('+str(len(events))+')</summary>')
    for row in events[offset:offset+75]:out.append(event_row(db,csrf,wid,*row))
    if offset:out.append('<a href="'+url('/workflow/recovery',workspace=wid,q=q,state=criteria,offset=max(0,offset-75))+'">Previous 75</a> · ')
    if offset+75<len(events):out.append('<a href="'+url('/workflow/recovery',workspace=wid,q=q,state=criteria,offset=offset+75)+'">Next 75</a>')
    out.append('</details>')
    out.append('<details class="prep-card"'+(' open' if q and not aid else '')+'><summary>Catalog artists (including completed, skipped and retired)</summary>')
    artists=db.execute('''SELECT DISTINCT a.id,a.original_name,a.display_name,a.research_status,a.catalog_status
        FROM artists a WHERE (?!='' AND (instr(lower(a.original_name),lower(?))>0 OR instr(lower(a.display_name),lower(?))>0))
        OR (?!='' AND EXISTS(SELECT 1 FROM artist_aliases al WHERE al.artist_id=a.id AND instr(lower(al.alias_text),lower(?))>0))
        OR (?='' AND EXISTS(SELECT 1 FROM event_acts ea JOIN workspace_events w ON w.event_id=ea.event_id WHERE w.workspace_id=? AND ea.artist_id=a.id))
        ORDER BY a.original_name COLLATE NOCASE''',(q,q,q,q,q,q,wid)).fetchall()
    for artist,name,display,status,catalog in artists:
        out.append('<div><a href="'+url('/workflow/recovery',workspace=wid,artist=artist)+'">'+h(display or name)+'</a> · '+h(status)+' · '+h(catalog)+'</div>')
    if not artists:out.append('<p>No matching catalog records.</p>')
    out.append('</details>')
    skips=db.execute('SELECT category,item_key,reason FROM metadata_workspace_skips WHERE workspace_id=? ORDER BY category,item_key',(wid,)).fetchall()
    out.append('<details class="prep-card"><summary>Skipped metadata ('+str(len(skips))+')</summary>')
    for category,key,reason in skips:
        title=key
        if category=='event':
            rec=db.execute('SELECT title FROM events WHERE id=?',(key,)).fetchone();title=rec[0] if rec else key
        out.append('<div>'+h(category+' · '+title+' · '+reason)+' '+form(csrf,wid,'/metadata/unskip','Restore to workflow',{'category':category,'item_key':key},base)+ (form(csrf,wid,'/metadata/return-to-matching','Return to matching / split',{'name':key},base) if category=='artist' else '')+'</div>')
    out.append('</details>')
    actions=db.execute('SELECT id,advertised_name,removed_acts_json,event_revisions_json FROM workspace_non_performer_actions WHERE workspace_id=? AND undone_at_utc IS NULL ORDER BY id DESC',(wid,)).fetchall()
    out.append('<details class="prep-card"><summary>Not-a-performer decisions ('+str(len(actions))+')</summary>')
    for action,name,removed,revisions in actions:
        out.append('<div><strong>'+h(name)+'</strong> ')
        snapshot=json.loads(revisions)
        can_undo=all(db.execute('SELECT revision FROM events WHERE id=?',(eid,)).fetchone()==(rev[1],) for eid,rev in snapshot.items())
        active=db.execute('SELECT active FROM non_performer_labels WHERE name_key=?',(normalize_name(name),)).fetchone()
        if can_undo and active==(1,):out.append(form(csrf,wid,'/metadata/undo-not-performer','Undo classification / restore names',{'action':action},base))
        else:out.append('<small>Events changed since classification. Edit the affected events directly to avoid undoing later work.</small>')
        for eid in snapshot:out.append('<div><a href="'+url('/events/edit',id=eid)+'">Edit affected event</a></div>')
        out.append('</div>')
    out.append('</details>')
    return matching_pages.wrap(''.join(out),'Find / revisit any event or artist')
