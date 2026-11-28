"""Standalone event pages mounted inside the existing localhost review server."""
from __future__ import annotations
import json
from urllib.parse import quote, urlencode
from . import event_extension as ev

CSS='''
body{font:16px system-ui,sans-serif;color:#262f3b;background:#f4f5f7;max-width:1100px;margin:24px auto;padding:0 18px}
a{color:#235282}header,.row,.acthead{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
.box{border:1px solid #d8dde6;background:white;border-radius:9px;padding:18px;margin:14px 0}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
label{display:block;font-weight:550;margin:6px 0}label input:not([type=checkbox]):not([type=radio]),select,textarea{display:block;width:100%;box-sizing:border-box;padding:8px;margin-top:6px;font:inherit;border:1px solid #acb5c2;border-radius:5px}
textarea{min-height:90px}button{background:#294b70;border:0;color:white;padding:9px 13px;border-radius:5px;font:inherit;cursor:pointer}
button.secondary{background:#e5eaf0;color:#283a4b}.act{border:1px solid #dae0e6;border-radius:7px;padding:12px;margin:10px 0}
.act.removed{display:none}.checks{display:flex;gap:18px;flex-wrap:wrap;margin-top:10px}.checks label{font-size:14px;font-weight:400}
.hint{font-size:13px;color:#586476}.bad{padding:12px;background:#fff2ea;border:1px solid #e7be99;border-radius:6px}
.results{max-height:180px;overflow:auto;background:white;border:1px solid #bec7d1;position:relative;z-index:2}.results:empty{display:none}
.results button{display:block;width:100%;text-align:left;color:#263d56;background:white;border-radius:0;border-bottom:1px solid #e4e9ee}
.results button:hover{background:#edf3fb}.image{width:150px;height:150px;object-fit:cover;border-radius:7px;border:1px solid #ccc}
@media(max-width:690px){.grid{grid-template-columns:1fr}}
'''

def layout(body,title='Event review'):
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{ev.escaped(title)}</title><style>{CSS}</style></head><body><header>'
            '<h1>HendoMusic Manager | Event review</h1><nav><a href="/">Identity matches</a> · <a href="/events">Event drafts</a> · <a href="/imports">Imports</a> · <a href="/review-events">Imported events</a></nav></header>'
            +body+'</body></html>')

def event_list(db):
    out=['<p><a href="/events/new">Create a new event draft</a></p>']
    rows=db.execute('''SELECT e.id,e.title,e.event_date,e.advertised_venue,e.revision,
        (SELECT count(*) FROM event_acts a WHERE a.event_id=e.id) FROM events e
        ORDER BY e.event_date DESC,e.title LIMIT 100''').fetchall()
    if not rows:out.append('<div class="box">No events in the database yet.</div>')
    for id,title,date,venue,rev,act_count in rows:
        from .record_recovery import event_workspaces
        options=event_workspaces(db,id)
        recovery=(' · <a href="/review/return?'+ev.escaped(urlencode({'workspace':options[0][0],'event':id}))+'">Return to review / matching</a>' if options else '')
        out.append(f'<div class="box row"><div><strong>{ev.escaped(title)}</strong><p class="hint">'
                   f'{ev.escaped(date)} · {ev.escaped(venue)} · {act_count} act(s) · revision {rev}</p></div>'
                   f'<div><a href="/events/edit?id={quote(id)}">Edit / preview</a>'+recovery+'</div></div>')
    return layout(''.join(out))

def option(value,label,selected):
    return f'<option value="{ev.escaped(value)}"'+(' selected' if value==selected else '')+f'>{ev.escaped(label)}</option>'

def act_row(i,act):
    a=act or {}
    title_link=bool(a.get('title_link')) if 'title_link' in a else a.get('title_start') is not None
    featured=a.get('featured',a.get('featured_image',0))
    return f'''<div class="act" data-index="{i}">
      <div class="acthead"><strong>Performer #{i+1 if isinstance(i,int) else 'NEW'}</strong><button type="button" class="secondary remove-act">Remove</button></div>
      <input type="hidden" name="act_{i}_id" value="{ev.escaped(a.get('id',''))}">
      <input type="hidden" name="act_{i}_remove" class="remove-flag" value="0">
      <div class="grid">
        <label>Advertised name<input name="act_{i}_name" value="{ev.escaped(a.get('name',a.get('advertised_name','')))}" maxlength="200" placeholder="Exact act name as advertised"></label>
        <label>Link to catalog artist (search)<input class="artist-search" type="search" autocomplete="off" value="{ev.escaped(a.get('artist_name') or a.get('advertised_name',''))}" placeholder="Search at least 2 characters">
          <input type="hidden" class="artist-id" name="act_{i}_artist_id" value="{ev.escaped(a.get('artist_id',''))}"><div class="results"></div></label>
        <label>Optional direct artist website<input type="url" name="act_{i}_link_override" maxlength="2048" value="{ev.escaped(a.get('url',a.get('link_override','')))}" placeholder="https://..."></label>
      </div><div class="checks">
        <label><input type="checkbox" name="act_{i}_title_link" value="1"{' checked' if title_link else ''}> Link this exact name inside event title</label>
        <label><input type="radio" name="featured_slot" value="{i}"{' checked' if featured else ''}> Preferred artist thumbnail</label>
      </div></div>'''

def preview(db,event):
    venue_image=''
    if event.get('venue_id'):
        if db.execute('PRAGMA user_version').fetchone()[0]>=8:
            row=db.execute('SELECT image_filename,image_url FROM venues WHERE id=?',(event['venue_id'],)).fetchone()
            if row and row[0]:
                from .media_assets import image_url
                venue_image=image_url(row[0])
            elif row:venue_image=row[1]
        else:
            row=db.execute('SELECT image_url FROM venues WHERE id=?',(event['venue_id'],)).fetchone()
            if row:venue_image=row[0]
    source,src=ev.image_for(event,venue_image)
    out=['<div class="box"><h2>Saved-event preview</h2><div class="grid"><div>',
         '<strong>',ev.linked_title(event),'</strong>',
         f'<p class="hint">{ev.escaped(event["event_date"])} · {ev.escaped(event.get("advertised_venue"))}</p>']
    if ev.url(event.get('event_url')):
        out.append(f'<p><a href="{ev.escaped(event["event_url"])}" target="_blank" rel="noopener noreferrer">Event website</a></p>')
    out.append('<p>Performers: ')
    links=[]
    for a in event['acts']:
        name=ev.escaped(a['advertised_name']);href=ev.act_url(a)
        links.append(f'<a href="{ev.escaped(href)}" target="_blank" rel="noopener noreferrer">{name}</a>' if href else name)
    out.append(', '.join(links) if links else 'Not specified')
    out.append('</p></div><div>')
    if ev.url(src) or src.startswith('/media/thumbnail/'):out.append(f'<img class="image" alt="Chosen event image" referrerpolicy="no-referrer" src="{ev.escaped(src)}">')
    elif src:out.append(f'<p class="hint">Managed image asset: {ev.escaped(src)}</p>')
    else:out.append('<div class="image" style="display:grid;place-items:center;background:#eaeef2">No image</div>')
    out.append(f'<p class="hint">Image chosen from: {ev.escaped(source)}</p></div></div></div>')
    return ''.join(out)

def source_provenance(db,event_id):
    """Read-only original source evidence visible next to an imported event."""
    records=db.execute("""SELECT o.source_key,o.payload_json
        FROM event_observations eo JOIN observations o ON o.id=eo.observation_id
        WHERE eo.event_id=? ORDER BY o.source_key""",(event_id,)).fetchall()
    if not records:return ''
    out=['<div class="box"><h2>Original source observations</h2>',
         '<p class="hint">Source observations are preserved when you edit an event.</p>']
    for source,payload in records:
        data=json.loads(payload)
        ctx=data.get('source_context') or {}
        out.append('<div class="act"><strong>'+ev.escaped(source)+'</strong>')
        if ctx.get('line_number'):
            out.append('<p class="hint">Source line '+ev.escaped(ctx['line_number'])+'</p>')
        out.append('<p>'+ev.escaped(data.get('raw_text'))+'</p>')
        if data.get('time_text'):
            out.append('<p class="hint">Original time: '+ev.escaped(data['time_text'])+'</p>')
        if data.get('description'):
            out.append('<p class="hint">Context: '+ev.escaped(data['description'])+'</p>')
        if data.get('warnings'):
            out.append('<p class="hint">Parser notes: '+ev.escaped(', '.join(data['warnings']))+'</p>')
        out.append('</div>')
    out.append('</div>')
    return ''.join(out)

def edit_form(db,csrf,id='',error=''):
    event=ev.get_event(db,id) if id else None
    if id and event is None:raise ValueError('Event does not exist')
    event=event or {'id':'','title':'','event_date':'','advertised_venue':'','venue_id':'','start_time':'','end_time':'',
                    'event_type_json':'["ordinary"]','description':'','event_url':'','artwork_url':'',
                    'image_preference':'auto','revision':0,'acts':[]}
    typ=json.loads(event['event_type_json'])[0] if event['event_type_json'] else 'ordinary'
    out=[]
    if error:out.append(f'<div class="bad">Not saved: {ev.escaped(error)}</div>')
    if id:
        out.append(preview(db,event))
        from .record_recovery import event_workspaces
        choices=event_workspaces(db,id)
        if choices:
            out.append('<div class="box"><h2>Workflow recovery</h2>'
                       '<p class="hint">Return to review or re-match performers.</p>')
            for workspace_id,review_state,*_ in choices:
                out.append('<a href="/review/return?workspace='+str(workspace_id)+'&amp;event='+quote(id,safe='')+'">'
                           'Return to review / re-match (workspace '+str(workspace_id)+')</a> ')
            from . import record_recovery
            linked={a.get('artist_id') for a in event['acts'] if a.get('artist_id')}
            if linked:
                out.append('<p><strong>Revisit an artist:</strong> ')
                for artist_id in sorted(linked):
                    artist=db.execute("SELECT COALESCE(NULLIF(display_name,''),original_name) FROM artists WHERE id=?",(artist_id,)).fetchone()
                    if artist:
                        out.append('<a href="/review/return-artist?'+urlencode({'workspace':choices[0][0],'artist':artist_id})+'">'
                                   +ev.escaped(artist[0])+'</a> ')
                out.append('</p>')
            history=db.execute("""SELECT id,revision_after,before_json FROM event_edit_history
                                   WHERE event_id=? AND actor='local_user:return_to_matching' ORDER BY id DESC LIMIT 1""",(id,)).fetchone()
            latest=db.execute('SELECT id FROM event_edit_history WHERE event_id=? ORDER BY id DESC LIMIT 1',(id,)).fetchone()
            if history and latest and latest[0]==history[0] and event['revision']==history[1]:
                try:
                    meta=json.loads(history[2]).get('_recovery') or {}
                    wid=meta.get('workspace_id')
                except (ValueError,TypeError):wid=None
                if wid and any(r[0]==wid for r in choices):
                    out.append('<form action="/review/undo-return" method="post">'
                               '<input type="hidden" name="csrf" value="'+ev.escaped(csrf)+'">'
                               '<input type="hidden" name="workspace" value="'+str(wid)+'">'
                               '<input type="hidden" name="event" value="'+ev.escaped(id)+'">'
                               '<input type="hidden" name="history" value="'+str(history[0])+'">'
                               '<button type="submit" class="secondary">Undo last return to matching</button></form>')
            out.append('</div>')
        out.append(source_provenance(db,id))
    out += [f'<form action="/events/save" method="post"><input type="hidden" name="csrf" value="{ev.escaped(csrf)}">',
            f'<input type="hidden" name="event_id" value="{ev.escaped(id)}">',
            f'<input type="hidden" name="revision" value="{event["revision"]}">',
            '<div class="box"><h2>Event information</h2><div class="grid">',
            f'<label>Advertised event title<input name="title" required maxlength="300" value="{ev.escaped(event["title"])}"></label>',
            f'<label>Event date<input type="date" name="date" required value="{ev.escaped(event["event_date"])}"></label>',
            f'<label>Venue name<input name="venue" maxlength="200" value="{ev.escaped(event.get("advertised_venue"))}"></label>',
            f'<label>Catalog venue (optional)<input class="venue-search" type="search" placeholder="Find venue" autocomplete="off" value="{ev.escaped(venue_name(db,event))}">',
            f'<input class="venue-id" type="hidden" name="venue_id" value="{ev.escaped(event.get("venue_id"))}"><div class="results"></div></label>',
            f'<label>Start time<input type="time" name="start_time" value="{ev.escaped(event.get("start_time"))}"></label>',
            f'<label>End time<input type="time" name="end_time" value="{ev.escaped(event.get("end_time"))}"></label>',
            '<label>Event type<select name="type">',
            ''.join(option(k,v,typ) for k,v in [('ordinary','Regular show'),('multi_act','Multi-act show'),('festival','Festival'),('generic','Generic/unknown performers'),('special','Special event')]),
            '</select></label>',
            f'<label>Event-specific website<input type="url" name="event_url" maxlength="2048" placeholder="https://..." value="{ev.escaped(event.get("event_url"))}"></label>',
            f'<label>Event-specific poster/image URL<input type="url" name="artwork_url" maxlength="2048" placeholder="https://..." value="{ev.escaped(event.get("artwork_url"))}"></label>',
            '<label>Thumbnail selection<select name="image_preference">',
            ''.join(option(k,v,event.get('image_preference','auto')) for k,v in [('auto','Automatic (poster → artist → venue)'),('event','Poster if available'),('artist','Featured/first available artist'),('venue','Venue image'),('none','Placeholder')]),
            '</select></label></div>',
            f'<label>Description / notes<textarea name="description" maxlength="5000">{ev.escaped(event.get("description"))}</textarea></label></div>',
            '<div class="box"><h2>Participating acts</h2><p class="hint">Match each performer independently. Enable title links only for names appearing exactly once in the title.</p>',
            '<div id="acts">']
    for i,a in enumerate(event['acts']):out.append(act_row(i,a))
    out += ['</div>',f'<input type="hidden" name="act_count" id="act-count" value="{len(event["acts"])}">',
            '<div class="row"><button type="button" id="add-act" class="secondary">Add performer</button>',
            '<label><input type="radio" name="featured_slot" value=""'+(' checked' if not any(a.get('featured_image') for a in event['acts']) else '')+'> Automatic artist image</label></div>',
            '<p class="hint">Generic events may have no named performers. Manage local posters under Metadata &amp; event artwork.</p>',
            '</div><div class="row"><button type="submit">Save draft</button><a href="/events">Cancel</a></div></form>',
            '<template id="act-template">',act_row('__N__',{}),'</template>',
            '<script src="/assets/event_review.js" defer></script>']
    return layout(''.join(out), 'Edit event')

def venue_name(db,event):
    if not event.get('venue_id'):return ''
    row=db.execute('SELECT display_name FROM venues WHERE id=?',(event['venue_id'],)).fetchone()
    return row[0] if row else ''

def parse_form(data):
    def get(k,default=''):
        return data.get(k,[default])[0]
    count=int(get('act_count','0'))
    if not 0<=count<=ev.MAX_ACTS:raise ValueError('Invalid act count')
    featured=get('featured_slot')
    acts=[]
    for i in range(count):
        if get(f'act_{i}_remove')=='1':continue
        acts.append({'id':get(f'act_{i}_id'), 'name':get(f'act_{i}_name'),
            'artist_id':get(f'act_{i}_artist_id'), 'link_override':get(f'act_{i}_link_override'),
            'title_link':get(f'act_{i}_title_link')=='1', 'featured':featured==str(i)})
    return get('event_id'),int(get('revision','0')), {
         'title':get('title'),'date':get('date'),'type':get('type','ordinary'),
         'venue':get('venue'),'venue_id':get('venue_id'),'start_time':get('start_time'),
         'end_time':get('end_time'),'event_url':get('event_url'),'artwork_url':get('artwork_url'),
         'image_preference':get('image_preference','auto'),'description':get('description'),'acts':acts}
