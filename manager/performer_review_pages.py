"""Review forms for event performers and venue corrections."""
from __future__ import annotations

from urllib.parse import quote
from . import event_reconciliation_pages as ui
from . import event_reconciliation as core
from . import event_performer_workflow as workflow
from .event_extension import search_artists
from .canonical import normalize_name, name_for_matching

h=ui.h


def _workspace_event(db,params):
    raw=(params.get('workspace') or [''])[0]
    w=core.workspace(db,int(raw) if raw.isdecimal() else None)
    eid=(params.get('event') or [''])[0]
    core._require_event(db,w['id'],eid)
    return w['id'],eid


def artist_page(db,csrf,params):
    wid,eid=_workspace_event(db,params)
    detail=core.event_detail(db,eid)
    acts=db.execute('SELECT id,advertised_name,artist_id FROM event_acts WHERE event_id=? ORDER BY position',(eid,)).fetchall()
    if not acts:return ui._wrap('<div class="box">This event has no named performers. <a href="/events/edit?id='+quote(eid)+'">Open the event editor to add one.</a></div>','Match artist')
    act=(params.get('act') or [''])[0]
    if act not in {r[0] for r in acts}:
        act=next((r[0] for r in acts if not r[2]),acts[0][0])
    name=next(r[1] for r in acts if r[0]==act)
    q=(params.get('q') or [name])[0][:100].strip()
    if db.execute('PRAGMA user_version').fetchone()[0]>=8:
        from .artist_matching import ArtistIndex
        candidates=ArtistIndex(db).suggest(q,limit=45)
        found={item['id'] for item in candidates}
        candidates.extend(item for item in search_artists(db,q,45) if item['id'] not in found)
    else:candidates=search_artists(db,q,45)
    compare=name_for_matching(q)
    candidates.sort(key=lambda row:(
        0 if name_for_matching(row['name'])==compare else 1,
        0 if normalize_name(row['name'])==normalize_name(q) else 1,
        0 if row['kind']=='likely_artist' else 1,
        0 if row['website'] else 1,
        len(row['name'])
    ))
    out=['<div class="box"><b>Match an individual performer</b><p>Event: <b>'+h(detail['title'])+'</b><br>Only this performer is matched; the event title is unchanged. A new alias may be saved for future imports.</p>',
         '<p>Performers: '+', '.join('<a href="/review/artist?workspace='+str(wid)+'&event='+quote(eid)+'&act='+quote(aid)+'">'+h(n)+(' (linked)' if artist else '')+'</a>' for aid,n,artist in acts)+'</p>',
         '<form method="get" action="/review/artist"><input type="hidden" name="workspace" value="'+str(wid)+'"><input type="hidden" name="event" value="'+h(eid)+'"><input type="hidden" name="act" value="'+h(act)+'"><label>Search artist <input name="q" value="'+h(q)+'" maxlength="100"></label> <button>Search</button></form>',
         '</div>']
    verified={r[0] for r in db.execute("SELECT artist_id FROM artist_aliases WHERE normalized_text=? AND review_status='confirmed'",(normalize_name(name),))}
    for artist in candidates:
        fields={'workspace':wid,'event':eid,'act':act,'artist':artist['id']}
        preview=''
        if db.execute('PRAGMA user_version').fetchone()[0]>=8:
            from .matching_pages import image_preview
            filename=artist.get('image_filename')
            if filename is None:
                rec=db.execute('SELECT image_filename FROM artists WHERE id=?',(artist['id'],)).fetchone()
                filename=rec[0] if rec else ''
            preview=image_preview(filename,artist['name'])
        out.append('<div class="box review-heading"><div style="display:flex;align-items:center;gap:12px">'+preview+
                   '<div><b>'+h(artist['display_name'] or artist['name'])+'</b> '
                   +'<small>('+h(artist['kind'])+')</small><br><small>'+h(artist['name'])+'</small>'
                   +('<br><small>'+h(artist['website'])+'</small>' if artist['website'] else '')+'</div></div>'
                   +ui._form(csrf,'/review/artist-confirm',({**fields,'remember_alias':'0'} if verified-{artist['id']} else fields),
                             'Use for this event only (keep saved alias)' if verified-{artist['id']} else 'Use this artist','secondary',
                             'Link this performer to the selected catalog artist?')+'</div>')
    if not candidates:out.append('<div class="box">No catalog match found. Create a new artist in Complete &amp; publish, or leave this performer unmatched.</div>')
    out.append('<p><a href="/review/queue?workspace='+str(wid)+'">Back to review queue</a></p>')
    return ui._wrap(''.join(out),'Match artist')


def venue_create_form(csrf,wid,eid,advertised):
    return ('<div class="box" id="new-venue"><h3>Create a venue</h3>'
            '<p>Only the display name is required. '
            'The advertised name will be retained as an alias.</p>'
            '<form method="post" action="/review/venue-create">'
            '<input type="hidden" name="csrf" value="'+h(csrf)+'">'
            '<input type="hidden" name="workspace" value="'+str(wid)+'">'
            '<input type="hidden" name="event" value="'+h(eid)+'">'
            '<p><label>Display name <input name="display_name" maxlength="200" required value="'+h(advertised)+'"></label> '
            '<label>Town <input name="town" maxlength="100"></label></p>'
            '<p><label>Website <input name="website" type="url" maxlength="2048" placeholder="https://..."></label></p>'
            '<p><label>Maps link <input name="maps" type="url" maxlength="2048" placeholder="https://..."></label></p>'
            '<p><label>Image URL <input name="image" type="url" maxlength="2048" placeholder="https://..."></label></p>'
            '<button type="submit" data-confirm="Create this new catalog venue and assign it to this event?">Create new venue</button>'
            '</form></div>')


def timed_fix_button(db,csrf,wid,eid):
    row=db.execute('SELECT start_time,end_time,revision FROM events WHERE id=?',(eid,)).fetchone()
    if not row:return ''
    try:start,end=workflow.preview_daypart(row[0],row[1])
    except ValueError:return ''
    display=f'{row[0]}'+(f'–{row[1]}' if row[1] else '')
    new=f'{start}'+(f'–{end}' if end else '')
    return ui._form(csrf,'/review/time-fix',{'workspace':wid,'event':eid,'revision':row[2]},
                    'Fix AM/PM: '+new,'secondary',
                    f'Change event time from {display} to {new}? You can undo this from Review History.')
