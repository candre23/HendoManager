"""Artist matching and catalog metadata review pages."""
from __future__ import annotations
import hashlib
from urllib.parse import urlencode,quote

from . import catalog_metadata_pages as old
from . import catalog_metadata as meta
from . import artist_matching as matching
from . import artist_review_workflow as jworkflow
from .media_assets import image_url
from .event_reconciliation import workspace
from . import event_reconciliation_pages as ui

h=ui.h
CSS='''<style>
.prep-summary{display:flex;flex-wrap:wrap;gap:12px;align-items:center}
.prep-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:10px 0}
.prep-grid label{font-size:13px;display:block}.prep-grid input,.prep-grid textarea,.prep-grid select{display:block;width:100%;min-width:0;padding:8px;box-sizing:border-box}
.prep-card{background:#fff;border:1px solid #d7dce5;border-radius:10px;padding:13px;margin:12px 0;clear:both}
.prep-card summary{cursor:pointer}.prep-person{display:flex;gap:12px;align-items:center}
.prep-person img,.prep-small-img{width:68px;height:68px;border-radius:6px;object-fit:cover;background:#e8e8e8;border:1px solid #d4d9e0}
.prep-small-img{width:55px;height:55px}.prep-candidates{border-top:1px solid #eee;margin-top:12px;padding-top:10px}
.prep-candidate{display:flex;gap:12px;align-items:center;border:1px solid #e7eaf0;border-radius:7px;padding:8px;margin:6px 0;flex-wrap:wrap}
.prep-candidate .details{flex:1;min-width:150px}.prep-candidate .details small{display:block;color:#637184}
.prep-candidate form{display:inline;margin:0}.prep-research{margin-top:13px;padding-top:10px;border-top:1px solid #e5eaf0}
.thumb-editor{padding:10px;border:1px solid #dce1e8;background:#f6f8fb;border-radius:7px;grid-column:1/-1}
.thumb-editor .thumb-row{display:flex;gap:15px;align-items:flex-start;flex-wrap:wrap}
.thumb-editor canvas{width:200px;height:200px;max-width:100%;border:1px solid #ccd3dd;background:white;touch-action:none;cursor:grab}
.thumb-editor label{min-width:160px}.thumb-editor input[type=range]{width:150px}
.thumb-editor .thumb-note{font-size:12px;color:#5f6771}.prep-actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0}

.prep-event-context{margin:10px 0 12px;padding:11px 13px;background:#f5f8fc;border:1px solid #d9e2ed;border-radius:8px}
.prep-event-context .prep-context-heading{font-weight:700;margin:0 0 8px}
.prep-event-entry{border-top:1px solid #e1e6ee;padding:9px 0 3px}
.prep-event-entry:first-of-type{border-top:0}
.prep-event-meta{font-size:12px;color:#50647d;margin-bottom:4px}
.prep-event-title{font-size:14px;overflow-wrap:anywhere;margin:4px 0}
.prep-original-listing{margin-top:6px;white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px;color:#33475f}
.prep-original-listing .source-label{font-size:12px;font-weight:600;color:#526a81}
.triage-buttons .prep-actions form{margin:0}.triage-confirm{border:1px solid #d7dce5;border-radius:7px;padding:10px 12px;margin:8px 0 12px;background:#f8f9fb}.triage-confirm[hidden]{display:none}.triage-confirm p{margin:0 0 10px}.triage-confirm form{margin:0}
@media(max-width:700px){.prep-grid{grid-template-columns:1fr}}
</style>'''


def wrap(body,title):
    out=ui._wrap(body,title)
    out=out.replace('</head>',CSS+'<script defer src="/assets/metadata_image.js"></script></head>')
    return out


def inputfield(name,value='',label=None,typ='text',maxlength=2048):
    return '<label>'+h(label or name.replace('_',' ').title())+'<input name="'+h(name)+'" type="'+h(typ)+'" maxlength="'+str(maxlength)+'" value="'+h(value or '')+'"></label>'


def image_preview(filename,title='Thumbnail'):
    if not filename:return '<div class="prep-small-img" title="No thumbnail yet"></div>'
    try:url=image_url(filename)
    except ValueError:return '<div class="prep-small-img"></div>'
    return '<img src="'+h(url)+'" class="prep-small-img" alt="'+h(title)+'" loading="lazy">'


def editor(filename='',field='image_filename'):
    return ('<section class="thumb-editor" tabindex="0" aria-label="Thumbnail editor"'+(' data-existing-url="'+h(image_url(filename))+'"' if filename else '')+'> '
          '<div class="thumb-row"><div><canvas width="200" height="200" aria-label="Crop preview"></canvas>'
          '<div class="thumb-note">Square crop · 200 × 200 JPEG</div></div>'
          '<div>'+inputfield(field,filename,'Thumbnail filename (not a URL)',maxlength=180)
          +'<label>Select image (JPG, PNG, WebP, AVIF)<input type="file" accept="image/*" class="crop-file"></label>'
          '<label>Zoom<input type="range" class="crop-zoom" min="1" max="3" value="1" step="0.05"></label>'
          '<p class="thumb-note">Drag image to position crop. Paste an image with Ctrl+V while focused here, or select an image file. Save to attach the cropped image.</p>'
          '<input type="hidden" name="image_data" value="" class="crop-result">'
          '</div></div></section>')


def hidden(csrf,wid,extra=None):return old.hidden(csrf,wid,extra or {})


def matching_candidates(csrf,wid,name,candidates,compact=False,db=None):
    if not candidates:return '<p><small>No confident shortlist. Use the full artist search or create a new record.</small></p>'
    out=['<div class="prep-candidates"><b>Possible existing artists</b> <small>(suggestions only)</small>']
    from .canonical import normalize_name
    verified={r[0] for r in db.execute("SELECT artist_id FROM artist_aliases WHERE normalized_text=? AND review_status='confirmed'",(normalize_name(name),))} if db is not None else set()
    for candidate in candidates:
        data={'name':name,'artist':candidate['id']}
        out.append('<div class="prep-candidate">'+image_preview(candidate.get('image_filename',''),candidate['name'])+
                   '<div class="details"><b>'+h(candidate['display_name'] or candidate['name'])+'</b> '
                   '<small>'+h(candidate['name'])+' · similarity '+str(candidate['score'])+'/100</small>'
                   +('<small>'+h(candidate['website'])+'</small>' if candidate['website'] else '')
                   +('<small>'+h(candidate['genre'])+'</small>' if candidate['genre'] else '')+'</div>'
                   '<form method="post" action="/metadata/match-artist">'+hidden(csrf,wid,({**data,'remember_alias':'0'} if verified-{candidate['id']} else data))+
                   '<button type="submit" class="secondary">'+('Match without changing saved alias' if verified-{candidate['id']} else 'Match all occurrences')+'</button></form> '
                   '<form method="post" action="/metadata/reject-artist">'+hidden(csrf,wid,data)+
                   '<button type="submit">Not a match</button></form></div>')
    out.append('</div>')
    return ''.join(out)



def triage_buttons(csrf,wid,name,from_page='metadata'):
    """Aligned actions, with a separate confirmation for destructive triage."""
    fields=hidden(csrf,wid,{'name':name,'return_to':from_page})
    confirm_id='triage-confirm-'+hashlib.sha256(
        f'{wid}:{from_page}:{name}'.encode('utf-8')).hexdigest()[:16]
    return ('<div class="triage-buttons">'
            '<div class="prep-actions">'
            '<form method="post" action="/metadata/no-info">'+fields+
            '<button type="submit" class="secondary">Real artist — no metadata available</button></form>'
            '<button type="button" class="secondary triage-toggle" aria-expanded="false" aria-controls="'+confirm_id+'">'
            'Not a performer / event wording</button></div>'
            '<div class="triage-confirm" id="'+confirm_id+'" hidden>'
            '<p class="hint">Remove this descriptive phrase from the event performer list. '
            'Keep the event title and original scraped text. Future imports of this exact phrase will also be ignored. '
            'This can be undone in Metadata history.</p>'
            '<form method="post" action="/metadata/not-performer">'+fields+
            '<button type="submit">Confirm: not a performer</button></form>'
            '</div></div>')


def nav(wid,info,migration_complete=False):
    return ('<div class="prep-actions"><a href="/metadata/matches?workspace='+str(wid)+'">'
            'Quick artist matching ('+str(len(info['unlinked_acts']))+')</a>'
            '<a href="#new-acts">Create performers</a> · <a href="#new-venues">Venues</a> · '
            '<a href="#artists">Existing artists</a> · <a href="#venues">Existing venues</a> · '
            '<a href="#events-special">Event posters</a>'
            + ('' if migration_complete else ' · <a href="/metadata/url-groups?workspace='+str(wid)+'">Shared websites</a>')+'</div>')


def _existing_artist_buttons(csrf,wid,aid,revision):
    fields=hidden(csrf,wid,{'artist_id':aid,'revision':revision})
    return ('<div class="prep-actions">'
            '<form method="post" action="/metadata/classify-event">'+fields+
            '<button type="submit" class="secondary">Event / lineup, not an artist</button></form>'
            '<form method="post" action="/metadata/queue-existing-artist">'+fields+
            '<button type="submit" class="secondary">Send to agent for research</button></form>'
            '<a href="/review/return-artist?workspace='+str(wid)+'&amp;artist='+h(aid)+'">Revisit artist research</a></div>')

def page(db,csrf,params,migration_complete=False):
    raw=(params.get('workspace') or [''])[0]
    wid=workspace(db,int(raw) if raw.isdecimal() else None)['id']
    allmode=(params.get('show') or ['needs'])[0]=='all'
    info=meta.workspace_catalog(db,wid,include_all=allmode)
    from .artist_matching import ArtistIndex
    index=ArtistIndex(db)
    rejected={}
    for key,aid in db.execute('SELECT name_key,artist_id FROM workspace_artist_rejections WHERE workspace_id=?',(wid,)):
        rejected.setdefault(key,set()).add(aid)
    out=['<div class="box"><h2>Workspace metadata</h2><p>Edit artists, venues and event artwork. '
         'All optional data can remain unknown.</p>',
         '<form action="/metadata" method="get">Workspace <select name="workspace">']
    for id,start,end in db.execute('SELECT id,start_date,end_date FROM workspaces ORDER BY id DESC'):
        out.append('<option value="'+str(id)+'"'+(' selected' if id==wid else '')+'>'+h(start)+' to '+h(end)+'</option>')
    out.append('</select><button>View workspace</button></form></div>')
    out.append(nav(wid,info,migration_complete))
    deferred=jworkflow.deferred_names(db,wid) & set(info['unlinked_acts'])
    # Keep one list of unmatched performers with the actual editable forms.
    # Names already marked "new, research later" are sorted to the top.
    out.append('<h2 id="new-acts">Unmatched performers ('+str(len(info['unlinked_acts']))+')</h2>'
               '<p>'+str(len(deferred))+' marked new, awaiting metadata.</p>')
    for key,occ in sorted(info['unlinked_acts'].items(),key=lambda p:(p[0] not in deferred,p[0]))[:250]:
        name=occ[0][2]; eid=occ[0][1]; act=occ[0][0]
        candidates=index.suggest(name,rejected.get(key,set()),limit=3)
        out.append('<details class="prep-card" id="artist-'+h(key.replace(' ','-'))+'"><summary><b>'+h(name)+'</b> · '+str(len(occ))+' appearance(s) · '
                   +str(len(candidates))+' candidate(s)</summary>'+matching_candidates(csrf,wid,name,candidates,db=db)
                   +'<p><a href="/review/artist?'+h(urlencode({'workspace':wid,'event':eid,'act':act}))+'">Search the full artist catalog</a> · '
                   '<a href="/events/edit?id='+quote(eid)+'">View event</a></p>'
                   +split_controls(db,csrf,wid,occ)+triage_buttons(csrf,wid,name)+'<div class="prep-research"><b>Create new artist</b><form method="post" action="/metadata/create-artist">'
                   +hidden(csrf,wid,{'name':name})+'<div class="prep-grid">'
                   +inputfield('display_name',name,'Display name',maxlength=200)
                   +inputfield('website','','Artist website','url')
                   +inputfield('genre','','Genre / style',maxlength=200)
                   +editor()+'</div><button>Create artist and link all '+str(len(occ))+' appearances</button></form>'
                   +old.group_skip(csrf,wid,'artist',key)+'</div></details>')
    out.append('<h2 id="new-venues">Unmatched venues ('+str(len(info['unlinked_venues']))+')</h2>')
    for key,entries in sorted(info['unlinked_venues'].items(),key=lambda p:p[0])[:120]:
        eid,title,date,name=entries[0]
        out.append('<details class="prep-card"><summary><b>'+h(name)+'</b> · '+str(len(entries))+' event(s)</summary>'
                  '<p><a href="/review/venue?'+h(urlencode({'workspace':wid,'event':eid}))+'">Match existing venue</a></p>'
                  '<form method="post" action="/metadata/create-venue">'+hidden(csrf,wid,{'name':name})+
                  '<div class="prep-grid">'+inputfield('display_name',name,'Display name',maxlength=200)+inputfield('town','','Town',maxlength=100)
                  +inputfield('website','','Venue website','url')+inputfield('maps','','Map URL','url')+editor()+'</div>'
                  '<button>Create venue and link '+str(len(entries))+' events</button></form>'
                  +old.group_skip(csrf,wid,'venue',key)+'</details>')
    out.append('<h2 id="artists">Existing artists</h2><p>Show linked artists with incomplete metadata, or '
               '<a href="/metadata?'+h(urlencode({'workspace':wid,'show':'needs' if allmode else 'all'}))+'">'+
               ('show only unresearched' if allmode else 'show all linked artists')+'</a>.</p>')
    for aid,item,examples in sorted(info['artist_items'],key=lambda r:(r[1]['display_name'].casefold(),r[0]))[:130]:
        filename=db.execute('SELECT image_filename FROM artists WHERE id=?',(aid,)).fetchone()[0]
        name=item['display_name'] or db.execute('SELECT original_name FROM artists WHERE id=?',(aid,)).fetchone()[0]
        out.append('<details class="prep-card"><summary class="prep-person">'+image_preview(filename,name)+'<b>'+h(name)+'</b> · '
                   +str(len(examples))+' appearance(s)</summary>'
                   +_existing_artist_buttons(csrf,wid,aid,item['revision'])
                   +catalog_form(csrf,wid,'artist',aid,item,filename)+'</details>')
    out.append('<h2 id="venues">Existing venues</h2>')
    for vid,item,examples in sorted(info['venue_items'],key=lambda r:(r[1]['display_name'].casefold(),r[0]))[:120]:
        filename=db.execute('SELECT image_filename FROM venues WHERE id=?',(vid,)).fetchone()[0]
        out.append('<details class="prep-card"><summary class="prep-person">'+image_preview(filename,item['display_name'])+'<b>'+h(item['display_name'])+'</b> · '
                   +str(len(examples))+' events</summary>'+catalog_form(csrf,wid,'venue',vid,item,filename)+'</details>')
    all_artwork=(params.get('event_artwork') or [''])[0]=='all'
    lookup=(params.get('artwork_q') or [''])[0].strip().casefold()[:100]
    event_items=info['events'] if all_artwork else info['special']
    if lookup:event_items=[item for item in event_items if lookup in item[1].casefold() or lookup in (item[3] or '').casefold()]
    out.append('<h2 id="events-special">Event posters and special events ('+str(len(event_items))+')</h2>'
               '<p>Posters can be attached to any event, not only festivals. '
               '<a href="/metadata?'+h(urlencode({'workspace':wid,'event_artwork':'all' if not all_artwork else 'special'}))+'#events-special">'
               +('Browse all workspace events' if not all_artwork else 'Show only special events')+'</a>.</p>'
               '<form action="/metadata" method="get"><input type="hidden" name="workspace" value="'+str(wid)+'">'
               +'<input type="hidden" name="event_artwork" value="'+('all' if all_artwork else 'special')+'">'
               '<label>Search event title or venue <input type="search" name="artwork_q" value="'+h(lookup)+'"></label>'
               '<button>Find event</button></form>')
    for eid,title,date,venue,vid,tags,evurl,arturl,description,pref,rev in event_items[:120]:
        filename=db.execute('SELECT artwork_filename FROM events WHERE id=?',(eid,)).fetchone()[0]
        out.append('<details class="prep-card"><summary class="prep-person">'+image_preview(filename,title)+'<b>'+h(title)+'</b> · '+h(date)+'</summary>'
                   '<form method="post" action="/metadata/event">'+hidden(csrf,wid,{'event':eid,'revision':rev})+
                   '<div class="prep-grid">'+inputfield('event_url',evurl,'Event website','url')
                   +'<label>Thumbnail preference<select name="image_preference">'+''.join('<option value="'+h(x)+'"'+(' selected' if x==pref else '')+'>'+h(x.title())+'</option>' for x in ('auto','event','artist','venue','none'))+'</select></label>'
                   +'<label style="grid-column:1/-1">Description<textarea name="description" maxlength="5000" rows="2">'+h(description)+'</textarea></label>'
                   +editor(filename,'artwork_filename')+'</div><button>Save event metadata</button></form>'
                   +old.group_skip(csrf,wid,'event',eid)+'</details>')
    out.append('<p><a href="/metadata/history?workspace='+str(wid)+'">Metadata history and undo</a></p>')
    return wrap(''.join(out),'Workspace metadata')


def catalog_form(csrf,wid,kind,aid,item,filename):
    fields=['display_name','website_url','style_text'] if kind=='artist' else ['display_name','town','website_url','maps_url']
    labels={'style_text':'Genre / style','website_url':'Website','maps_url':'Map URL','display_name':'Display name','town':'Town'}
    out=['<form method="post" action="/metadata/catalog">'+hidden(csrf,wid,{'entity_type':kind,'entity_id':aid,'revision':item['revision']}),
         '<div class="prep-grid">']
    for f in fields:out.append(inputfield(f,item.get(f,''),labels[f],'url' if f.endswith('_url') else 'text'))
    out.append('<label>Research status<select name="research_status">')
    for val,label in (('unreviewed','Needs research'),('confirmed','Checked'),('no_reliable_information_found','No info found'),('not_applicable','N/A'),('intentionally_skipped','Skip research')):
        out.append('<option value="'+val+'"'+(' selected' if val==item['research_status'] else '')+'>'+h(label)+'</option>')
    out.append('</select></label>'+editor(filename)+'</div><button>Save '+kind+' metadata</button></form>')
    return ''.join(out)



def event_context(db,occ):
    """Show full event and original source text before any artist-match decision.

    One entry per distinct event, even if the name occurs in multiple act rows.
    Source text is the preserved observation, not a guessed reconstruction.
    """
    seen=set()
    out=['<section class="prep-event-context"><div class="prep-context-heading">Event context</div>']
    for _act_id,eid,_name in occ:
        if eid in seen:
            continue
        seen.add(eid)
        row=db.execute("""SELECT e.title,e.event_date,e.start_time,
                   COALESCE(NULLIF(v.display_name,''),e.advertised_venue)
                   FROM events e LEFT JOIN venues v ON v.id=e.venue_id
                   WHERE e.id=?""",(eid,)).fetchone()
        if not row:
            continue
        title,day,start,venue=row
        out.append('<div class="prep-event-entry"><div class="prep-event-meta">'
                   +h(day)+((' · '+h(start)) if start else '')
                   +((' · '+h(venue)) if venue else '')+' · '
                   '<a href="/events/edit?id='+quote(eid)+'">View event</a></div>'
                   '<div class="prep-event-title"><b>Full event title:</b> '+h(title)+'</div>')
        sources=db.execute("""SELECT o.source_key,
                    json_extract(o.payload_json,'$.source_title'),
                    json_extract(o.payload_json,'$.raw_text')
                    FROM event_observations eo JOIN observations o ON o.id=eo.observation_id
                    WHERE eo.event_id=? ORDER BY o.source_key,o.id""",(eid,)).fetchall()
        # Several scrapers can describe the same show. Show each distinct
        # original listing, but avoid exact duplicate text from reimports.
        shown=set()
        for source,source_title,raw in sources:
            listing=(raw or source_title or '').strip()
            if not listing or listing in shown:
                continue
            shown.add(listing)
            out.append('<div class="prep-original-listing"><span class="source-label">Original listing ('
                       +h(source)+'):</span> '+h(listing)+'</div>')
        out.append('</div>')
    if not seen:
        out.append('<p><small>No event occurrences found.</small></p>')
    return ''.join(out)+'</section>'


def matches_page(db,csrf,params):
    raw=(params.get('workspace') or [''])[0]
    wid=workspace(db,int(raw) if raw.isdecimal() else None)['id']
    include_non_likely=(params.get('include_non_likely') or [''])[0]=='1'
    items=matching.suggested_workspace_acts(db,wid,limit_each=5,include_non_likely=include_non_likely)
    deferred=jworkflow.deferred_names(db,wid)
    deferred &= {item['key'] for item in items}
    items=[item for item in items if item['key'] not in deferred]
    out=['<div class="box"><h2>Quick artist matching</h2><p>Confirm suggested matches. '
         'Match applies to the current workspace; Not a match rejects only that candidate.</p>'
         '<p><a href="/metadata?workspace='+str(wid)+'">Return to metadata workspace</a></p>'
         '<p><b>'+str(len(items))+' names left to match</b> · '+str(len(deferred))+' marked new, awaiting metadata</p></div>']
    for item in items[:180]:
        name=item['name'];occ=item['occurrences'];key=item['key']
        out.append('<div class="prep-card" id="act-'+h(key.replace(' ','-'))+'"><div class="prep-summary"><b>'+h(name)+'</b> · '
                   +str(len(occ))+' appearances</div>')
        if item.get('classification','likely_artist')!='likely_artist':
            out.append('<p class="prep-classification-warning"><strong>Possible event wording / combined listing.</strong> '
                       'Check the event context. '
                       '</p>')
        out.append(event_context(db,occ))
        out.append(matching_candidates(csrf,wid,name,item['suggestions'],db=db))
        out.append('<form method="post" action="/metadata/defer-new">'+hidden(csrf,wid,{'name':name})+
                   '<button type="submit" class="secondary">New artist, research later</button></form>')
        out.append(split_controls(db,csrf,wid,occ))
        out.append(triage_buttons(csrf,wid,name,from_page='matches'))
        out.append('<p><a href="/review/artist?'+h(urlencode({'workspace':wid,'event':occ[0][1],'act':occ[0][0]}))+'">More search results</a> · '
                   '<a href="/metadata?workspace='+str(wid)+'#new-acts">Create new / metadata editor</a></p></div>')
    if deferred:
        out.append('<details class="prep-card"><summary>New artists awaiting metadata ('+str(len(deferred))+')</summary>'
                   '<p>Deferred names remain available in metadata.</p>')
        for key in sorted(deferred):
            out.append('<div class="prep-candidate"><b>'+h(key)+'</b> '
                       '<a href="/metadata?workspace='+str(wid)+'#artist-'+h(key.replace(' ','-'))+'">Edit metadata</a>'
                       '<form method="post" action="/metadata/return-to-matching">'
                       +hidden(csrf,wid,{'name':key})+'<button>Return to matching</button></form>')
            out.append('</div>')
        out.append('</details>')
    rejected=db.execute('''SELECT r.name_key,r.artist_id,a.display_name,a.original_name
          FROM workspace_artist_rejections r JOIN artists a ON a.id=r.artist_id
          WHERE r.workspace_id=? ORDER BY r.created_at_utc DESC LIMIT 100''',(wid,)).fetchall()
    if rejected:
        out.append('<details class="prep-card"><summary>Rejected candidates ('+str(len(rejected))+')</summary>')
        for key,aid,display,name in rejected:
            out.append('<div class="prep-candidate"><div class="details"><b>'+h(key)+'</b> · '+h(display or name)+'</div>'
                       '<form method="post" action="/metadata/restore-rejected">'+hidden(csrf,wid,{'name':key,'artist':aid})+
                       '<button>Restore candidate</button></form></div>')
        out.append('</details>')
    return wrap(''.join(out),'Quick artist matching')


def history_page(db,csrf,params):
    raw=(params.get('workspace') or [''])[0]
    wid=workspace(db,int(raw) if raw.isdecimal() else None)['id']
    base=old.history_page(db,csrf,params)
    out=['<h2>Quick artist matching history</h2>']
    for bid,name,artist_id,actions,created,undone in db.execute('''SELECT id,name_key,artist_id,actions_json,created_at_utc,undone_at_utc
         FROM workspace_artist_match_batches WHERE workspace_id=? ORDER BY id DESC LIMIT 100''',(wid,)):
        artist=db.execute('SELECT COALESCE(NULLIF(display_name,\'\'),original_name) FROM artists WHERE id=?',(artist_id,)).fetchone()
        from json import loads
        count=len(loads(actions))
        out.append('<div class="prep-card"><b>'+h(name)+'</b> → '+h(artist[0] if artist else artist_id)+' · '+str(count)+' performer link(s) · '+h(created)
                   +(' · Undone' if undone else ' · '+ui._form(csrf,'/metadata/undo-match',{'workspace':wid,'action':bid},'Undo entire match batch'))+'</div>')
    out.append('<h2>Performer splits and new-artist decisions</h2>')
    for action,eid,original,stamp,undone in db.execute('''SELECT id,event_id,original_name,created_at_utc,undone_at_utc
          FROM workspace_artist_act_splits WHERE workspace_id=? ORDER BY id DESC LIMIT 100''',(wid,)) if db.execute('PRAGMA user_version').fetchone()[0]>=10 else []:
        out.append('<div class="prep-card"><b>Split:</b> '+h(original)+' · <a href="/events/edit?id='+quote(eid)+'">View event</a> · '+h(stamp))
        if undone:out.append(' · Undone')
        else:out.append(' · '+ui._form(csrf,'/metadata/undo-split',{'workspace':wid,'action':action},'Undo split'))
        out.append('</div>')
    for action,key,stamp,undone in db.execute('''SELECT id,name_key,created_at_utc,undone_at_utc FROM workspace_artist_triage_actions
          WHERE workspace_id=? ORDER BY id DESC LIMIT 100''',(wid,)) if db.execute('PRAGMA user_version').fetchone()[0]>=10 else []:
        out.append('<div class="prep-card"><b>New artist, research later:</b> '+h(key)+' · '+h(stamp))
        if undone:out.append(' · Undone')
        else:out.append(' · '+ui._form(csrf,'/metadata/undo-defer',{'workspace':wid,'action':action},'Return to matching'))
        out.append('</div>')
    if db.execute('PRAGMA user_version').fetchone()[0]>=11:
        out.append('<h2>Not-a-performer decisions</h2>')
        for action,name,stamp,undone in db.execute("SELECT id,advertised_name,created_at_utc,undone_at_utc FROM workspace_non_performer_actions WHERE workspace_id=? ORDER BY id DESC LIMIT 100",(wid,)):
            out.append('<div class="prep-card"><b>Not a performer:</b> '+h(name)+' · '+h(stamp))
            if undone:out.append(' · Undone')
            else:out.append(' · '+ui._form(csrf,'/metadata/undo-not-performer',
                             {'workspace':wid,'action':action},'Undo not-a-performer decision'))
            out.append('</div>')
    return base.replace('</body>',''.join(out)+'</body>')



def split_controls(db,csrf,wid,occ):
    """Manual in-place act splitting. Never guess that an ampersand is a lineup."""
    out=['<details class="prep-research"><summary><b>Split combined performer into separate acts</b></summary>',
         '<p class="hint">Enter one performer per line. The event title is unchanged.</p>']
    for act_id,eid,name in occ[:20]:
        row=db.execute('SELECT title,revision FROM events WHERE id=?',(eid,)).fetchone()
        if not row:continue
        guesses=jworkflow.suggested_parts(name)
        starting='\n'.join(guesses) if len(guesses)>=2 else name+'\n'
        out.append('<form method="post" action="/metadata/split-act">'+hidden(csrf,wid,{'act':act_id,'revision':row[1]})+
                   '<p><small>Event: <a href="/events/edit?id='+quote(eid)+'">'+h(row[0])+'</a></small></p>'+
                   '<label>Separate performer names (one per line)<textarea name="performers" rows="3" maxlength="2500" style="display:block;width:100%">'+h(starting)+'</textarea></label>'+
                   '<button type="submit" class="secondary">Split this event act</button></form>')
    if len(occ)>20:out.append('<p>Showing the first 20 appearances; split further ones from the event editor.</p>')
    return ''.join(out)+'</details>'
