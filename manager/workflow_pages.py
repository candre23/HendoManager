"""Three-page weekly workflow. Reuses Manager forms and action handlers.

No database writes occur while rendering. The existing feature pages remain
available under Maintenance. This module is a presentation/composition layer.
"""
from __future__ import annotations
import datetime as dt
import html
import json
import re
from pathlib import Path
from urllib.parse import urlencode, quote
from .canonical import normalize_name
from . import configuration, plugin_groups
from . import (import_inspection_pages, event_reconciliation_pages, matching_pages, catalog_metadata,
               artist_matching, artist_review_workflow, agent_pages, agent_api,
               static_publisher, site_settings, workflow_jobs, existing_artist_triage, sftp_pages)


def e(x):return html.escape(str(x if x is not None else ''),quote=True)

def active_workspace(db,params):
    allws=db.execute('SELECT id,start_date,end_date FROM workspaces ORDER BY id DESC').fetchall()
    raw=(params.get('workspace') or [''])[0]
    wid=int(raw) if str(raw).isdecimal() else (allws[0][0] if allws else None)
    if wid is not None and wid not in (r[0] for r in allws):raise ValueError('Workspace not found')
    return wid,allws

def _raw_body(htmlpage):
    """Use existing form renderers without nesting a second document/nav."""
    m=re.search(r'<body\b[^>]*>(.*?)</body\s*>',htmlpage,re.S|re.I)
    if not m:raise ValueError('Embedded page has no HTML body')
    body=m.group(1)
    body=re.sub(r'<nav\b[^>]*>.*?</nav\s*>','',body,flags=re.S|re.I)
    body=re.sub(r'^\s*<h1>HendoMusic Manager \| .*?</h1>','',body,count=1,flags=re.S|re.I)
    body=re.sub(r'^\s*<p class="muted">Local-only inspection\..*?</p>','',body,count=1,flags=re.S|re.I)
    body=re.sub(r'^\s*<h1>[^<]*</h1>','',body,count=1,flags=re.S|re.I)
    head=htmlpage.split('</head>',1)[0]
    extra=''.join(re.findall(r'<style\b[^>]*>.*?</style>|<script\b[^>]*\bsrc="[^"]+"[^>]*></script>',head,flags=re.S|re.I))
    return body,extra

def _return_to_forms(body,route,wid,extra=None):
    """Existing handlers should return to a workflow tab after a POST.

    Form action routing, CSRF and original action payloads stay unchanged.
    """
    destination=({'workspace':wid} if wid else {})
    if extra:destination.update(extra)
    url=route+('?' + urlencode(destination) if destination else '')
    hidden='<input type="hidden" name="workflow_return" value="'+e(url)+'">'
    return re.sub(r'(<form\b(?=[^>]*\bmethod="post")[^>]*>)(.*?</form>)',
                  lambda m:m.group(0) if 'name="workflow_return"' in m.group(2) else m.group(1)+hidden+m.group(2),
                  body,flags=re.I|re.S)

def _doc(body,title,extra='',route='',wid=None):
    # Workflow screens deliberately do not inherit legacy page headings and
    # explanatory paragraphs. The shared shell supplies consistent navigation.
    script='<script src="/assets/workflow.js" defer></script>' if route else ''
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>'+e(title)+'</title><style>'+import_inspection_pages.CSS+'</style>'+
            (extra or '')+'</head><body>'+body+script+'</body></html>')

def _recovery_link(wid):
    return '<p><a class="hm-button hm-secondary" href="/workflow/recovery?workspace='+str(wid)+'">Find / revisit any event or artist</a></p>'

def _badge(n,what):
    return '<span class="hm-kpi"><strong>'+str(n)+'</strong><span>'+e(what)+'</span></span>'

def _intro(title,step,detail=''):
    return '<header class="hm-step-heading"><div><span class="hm-step-kicker">WEEKLY WORKFLOW · '+str(step)+' OF 3</span><h1>'+e(title)+'</h1>'+('<p>'+e(detail)+'</p>' if detail else '')+'</div></header>'

def _ws_options(allws,selected):
    return ''.join('<option value="'+str(wid)+'" data-start="'+e(start)+'" data-end="'+e(end)+'"'+
                   (' selected' if wid==selected else '')+'>'+e(f'#{wid} · {start} to {end}')+'</option>'
                   for wid,start,end in allws)

def collect(db,root,csrf,params):
    wid,allws=active_workspace(db,params)
    ws=next((row for row in allws if row[0]==wid),None)
    default_start,default_end=configuration.default_range(configuration.load(root))
    start=ws[1] if ws else default_start
    end=ws[2] if ws else default_end
    if (params.get('new') or [''])[0]=='1':
        start=default_start;end=default_end
    job=workflow_jobs.snapshot()
    groups=plugin_groups.load(root)['groups']
    selected=(params.get('group') or ['weekly'])[0]
    if selected not in {g['id'] for g in groups}:selected='weekly'
    ready,skipped=workflow_jobs.candidates(root,selected)
    options=[]
    for group in groups:
        gr,gs=workflow_jobs.candidates(root,group['id'])
        awaiting=[p['id'] for p in workflow_jobs.text_plugins(root) if p['venv_ready'] and p['id'] in group['plugins'] and not workflow_jobs.has_input(root,p)]
        options.append('<option value="'+e(group['id'])+'" data-ready="'+str(len(gr))+'"'
                       ' data-text-ids="'+e(' '.join(awaiting))+'"'
                       ' data-included="'+e(', '.join(p['name'] for p in gr) or 'None')+'"'
                       ' data-skipped="'+e(', '.join(p['name']+' ('+p['reason']+')' for p in gs) or 'None')+'"'
                       +(' selected' if group['id']==selected else '')+'>'+e(group['name'])+'</option>')
    manual_plugins=workflow_jobs.text_plugins(root)
    box=['<section class="hm-workbar" aria-label="Weekly workspace and scraper controls">',
         '<form class="hm-workbar-form" action="/workflow/run-all" method="post" id="hm-dates">',
         '<input type="hidden" name="csrf" value="'+e(csrf)+'">',
         '<label>Workspace<select id="hm-workspace-pick" name="workspace">',
         '<option value="">New date range</option>',_ws_options(allws,wid),'</select></label>',
         '<label>From<input type="date" name="start" required value="'+e(start)+'"></label>',
         '<label>Through<input type="date" name="end" required value="'+e(end)+'"></label>',
         '<label>Scraper group<select id="hm-scraper-group" name="group">'+''.join(options)+'</select></label>',
         '<button class="hm-primary" id="hm-run-group" type="submit"'+(' disabled' if not ready or job['state']=='running' else '')+
         ' name="run_mode" value="group">Run group ('+str(len(ready))+' ready)</button>',
         '<a class="hm-button hm-secondary" id="hm-open-workspace" href="/workflow/collect'+('?workspace='+str(wid) if wid else '')+'">Open</a>',
         '</form><div class="hm-runline"><span id="hm-batch-status" role="status" aria-live="polite" data-initial="'+e(job['state'])+'">',
         'Running scrapers' if job['state']=='running' else 'Ready' if job['state']=='idle' else 'Last batch: '+e(job['state']),
         '</span><span id="hm-batch-errors" class="hm-error"></span>',
         '<a id="hm-after-scrape" class="hm-button hm-secondary" href="/workflow/collect"'+(' hidden' if job['state']=='running' else '')+'>Refresh results</a>',
         '<details class="hm-inline-details"><summary>Scraper status</summary><div>',
         '<strong>Included:</strong> <span id="hm-group-included">'+e(', '.join(p['name'] for p in ready) or 'None')+'</span>',
         '<br><strong>Skipped:</strong> <span id="hm-group-skipped">'+e(', '.join(p['name']+' ('+p['reason']+')' for p in skipped) or 'None')+'</span>',
         ' · <a href="/plugins">Configure plugins</a></div></details></div></section>']
    text_boxes=[]
    for p in manual_plugins:
        pid=p['id'];path=workflow_jobs.input_path(root,p)
        saved=workflow_jobs.has_input(root,p)
        info=('Saved list available ('+str((path.stat().st_size+1023)//1024)+' KB). Paste new text to replace it.' if saved else 'No text saved. Paste a list before importing.')
        if not p['venv_ready']:info+=' Plugin needs setup.'
        text_boxes.append('<details class="hm-facebook-box"><summary>'+e(p['name'])+' · paste text '+('· saved' if saved else '· not yet provided')+'</summary>'
            '<label for="hm-text-'+e(pid)+'">'+e(p.get('input_hint') or 'Paste event text')+'</label>'
            '<textarea id="hm-text-'+e(pid)+'" form="hm-dates" name="text_'+e(pid)+'" rows="7" maxlength="500000" placeholder="Paste event list here..."></textarea>'
            '<div class="hm-facebook-footer"><span>'+e(info)+'</span>'
            '<button type="submit" form="hm-dates" name="run_mode" value="text:'+e(pid)+'" class="hm-secondary"'+
            (' disabled' if job['state']=='running' or not p['venv_ready'] else '')+'>Import '+e(p['name'])+' only</button></div></details>')
    body=[_intro('Collect & deduplicate',1),''.join(box),*text_boxes]
    if not wid:
        body.append('<section class="hm-empty">No workspace imported yet. Choose a date range and run the scrapers to create one.</section>')
        return _doc(''.join(body),'Collect & deduplicate',route='/workflow/collect')
    body.append(_recovery_link(wid))
    pairs=db.execute('''SELECT count(*) FROM event_match_suggestions m
         JOIN workspace_events a ON a.event_id=m.left_event_id AND a.workspace_id=?
         JOIN workspace_events b ON b.event_id=m.right_event_id AND b.workspace_id=?
         WHERE m.status='pending' AND a.review_state!='excluded' AND b.review_state!='excluded' ''',(wid,wid)).fetchone()[0]
    states=dict(db.execute('SELECT review_state,COUNT(*) FROM workspace_events WHERE workspace_id=? GROUP BY review_state',(wid,)))
    body.append('<div class="hm-kpis">'+_badge(pairs,'duplicate pairs')+_badge(states.get('needs_review',0),'flagged events')+
                _badge(sum(states.values()),'events imported')+'</div>')
    from .quality_audit import latest_quality_report
    scan=latest_quality_report(root,wid)
    if scan and 'candidate_review_status' in scan:
        counts=scan['candidate_review_status']
        found=len(scan.get('possible_duplicate_pairs',[]))
        decided=int(counts.get('previously_merged',0))+int(counts.get('previously_rejected',0))
        deferred=int(counts.get('deferred',0))
        if found:
            message=f'Latest duplicate scan: {found} candidate pairs checked; {pairs} awaiting review'
            if decided or deferred:
                message+=f' ({decided} previously decided'+(f', {deferred} deferred' if deferred else '')+')'
            body.append('<p class="hm-compact-help">'+e(message)+'. '
                '<a href="/review/duplicates?'+e(urlencode({'workspace':wid,'status':'all'}))+
                '">View all duplicate decisions</a></p>')
    body.append('<form method="post" action="/workflow/rescan-duplicates" class="hm-review-actions">'
                '<input type="hidden" name="csrf" value="'+e(csrf)+'">'
                '<input type="hidden" name="workspace" value="'+str(wid)+'">'
                '<button class="hm-secondary" type="submit"'+(' disabled' if job['state']=='running' else '')+
                '>Recheck duplicates</button> <small>Scan this workspace without rerunning scrapers.</small></form>')
    if pairs:
        page=event_reconciliation_pages.duplicate_page(db,csrf,{'workspace':[str(wid)]})
        fragment,styles=_raw_body(page)
        fragment=re.sub(r'^\s*<div class="box">.*?</div>', '', fragment, count=1, flags=re.S)
        body.append('<section class="hm-work-section"><div class="hm-section-top"><h2>Likely duplicates</h2><span class="hm-count">'+str(pairs)+' to review</span></div>'+
                    _return_to_forms(fragment,'/workflow/collect',wid)+'</section>')
    else:
        styles=''
        body.append('<section class="hm-empty">No pending duplicate pairs in this workspace.</section>')
    queue_page=event_reconciliation_pages.queue_page(db,csrf,{'workspace':[str(wid)]})
    queue,queue_style=_raw_body(queue_page)
    queue=re.sub(r'^\s*<form class="box".*?</form>', '', queue, count=1, flags=re.S)
    body.append('<details class="hm-subtask"><summary>Other flagged events and keep/exclude review ('+
                str(states.get('needs_review',0))+')</summary>'+_return_to_forms(queue,'/workflow/collect',wid)+'</details>')
    body.append('<div class="hm-next"><a class="hm-button hm-primary" href="/workflow/review?workspace='+str(wid)+'">Continue to artist matching</a></div>')
    return _doc(''.join(body),'Collect & deduplicate',styles+queue_style,route='/workflow/collect',wid=wid)

def pending_agent_research_count(db,wid):
    """Count CURRENT deferred unmatched names lacking a live or approved agent response.

    Triage rows record the user's historical choice to defer and intentionally
    survive approval. Counting those alone produces an ever-growing number.
    Match the actual unmatched keys in this workspace to artist proposals.
    """
    return len(agent_api.pending_new_artist_keys(db,wid))+existing_artist_triage.pending_requests(db,workspace_id=wid)['total']


def match_and_approve(db,root,csrf,params):
    wid,allws=active_workspace(db,params)
    body=[_intro('Match & approve',2)]
    if not wid:return _doc(''.join(body)+'<section class="hm-empty">Import a workspace first.</section>', 'Match & approve')

    body.append(_recovery_link(wid))
    # Count the same entries the rendered quick-match page will show. The old
    # workflow counter included event-like names which the quick-match renderer
    # excluded, making phantom "names to match" and hiding all proposals.
    items=artist_matching.suggested_workspace_acts(db,wid,limit_each=5,include_non_likely=True)
    deferred=artist_review_workflow.deferred_names(db,wid)
    outstanding=[item for item in items if item['key'] not in deferred]
    pending=db.execute('SELECT count(*) FROM agent_proposals WHERE workspace_id=? AND status="pending"',(wid,)).fetchone()[0]

    requested=(params.get('view') or [''])[0]
    view=requested if requested in ('matches','proposals') else ('matches' if outstanding else 'proposals')
    selected_status=(params.get('status') or ['pending'])[0]
    # These are deliberately navigation choices, not a validation lock. Users
    # must never be blocked from inspecting proposals by an unmatched name.
    body.append('<div class="hm-review-switch" role="navigation" aria-label="Match and approve sections">'+
                '<a class="hm-button '+('hm-primary' if view=='matches' else 'hm-secondary')+'" '
                'href="/workflow/review?'+e(urlencode({'workspace':wid,'view':'matches'}))+'"'+
                (' aria-current="page"' if view=='matches' else '')+'>Quick matching ('+str(len(outstanding))+')</a>'+
                '<a class="hm-button '+('hm-primary' if view=='proposals' else 'hm-secondary')+'" '
                'href="/workflow/review?'+e(urlencode({'workspace':wid,'view':'proposals','status':'pending'}))+'"'+
                (' aria-current="page"' if view=='proposals' else '')+'>Agent proposals ('+str(pending)+')</a></div>')
    body.append('<div class="hm-research-tally">Pending Agent Research: <strong>'+str(pending_agent_research_count(db,wid))+'</strong></div>')
    existing_requests=existing_artist_triage.workspace_queued(db,wid)
    if existing_requests:
        body.append('<details class="hm-subtask"><summary>Existing artists queued for research ('+str(len(existing_requests))+')</summary>'
                    '<p class="hm-compact-help">'
                    'Results appear under Agent proposals.</p>')
        for aid,name,stamp,revision in existing_requests:
            body.append('<form method="post" action="/metadata/cancel-existing-artist-research">'
                        '<input type="hidden" name="csrf" value="'+e(csrf)+'">'
                        '<input type="hidden" name="workspace" value="'+str(wid)+'">'
                        '<input type="hidden" name="artist_id" value="'+e(aid)+'">'
                        '<input type="hidden" name="workflow_return" value="'+e('/workflow/review?'+urlencode({'workspace':wid,'view':view}))+'">'
                        +e(name)+' <button type="submit" class="secondary">Remove from queue</button> '+
                        '<a href="/workflow/recovery?'+e(urlencode({'workspace':wid,'artist':aid}))+'">Edit artist / linked events</a></form>')
        body.append('</details>')

    if view=='matches':
        if outstanding or deferred or db.execute('SELECT 1 FROM workspace_artist_rejections WHERE workspace_id=? LIMIT 1',(wid,)).fetchone():
            match=matching_pages.matches_page(db,csrf,{'workspace':[str(wid)],'include_non_likely':['1']})
            fragment,styles=_raw_body(match)
            fragment=re.sub(r'^\s*<div class="box">.*?</div>', '', fragment, count=1, flags=re.S)
            eventlike=sum(1 for item in outstanding if item.get('classification')!='likely_artist')
            body.append('<div class="hm-status-note">'+str(len(outstanding))+' names need a decision.'+
                        (' '+str(eventlike)+' flagged as possible event wording; their full event context is shown below.' if eventlike else '')+
                        '</div>')
            body.append('<section class="hm-work-section hm-match-work">'+
                        _return_to_forms(fragment,'/workflow/review',wid,{'view':'matches'})+'</section>')
        else:
            styles=''
            body.append('<div class="hm-status-note hm-success">No pending quick matches. '
                        '<a href="/workflow/review?'+e(urlencode({'workspace':wid,'view':'proposals'}))+'">Review agent proposals</a>.</div>')
    else:
        proposals=agent_pages.page(db,csrf,{'_root':root,'workspace':[str(wid)],'status':[selected_status],'_embedded':True,'review_error':params.get('review_error',[]),'error_proposal':params.get('error_proposal',[])})
        fragment,styles=_raw_body(proposals)
        if outstanding:
            body.append('<div class="hm-status-note hm-warning">'+str(len(outstanding))+
                        ' names still need matching.</div>')
        else:
            body.append('<div class="hm-status-note hm-success">Quick matching is clear.</div>')
        body.append('<section class="hm-work-section hm-agent-work">'+
                    _return_to_forms(fragment,'/workflow/review',wid,
                                     {'view':'proposals','status':selected_status})+'</section>')
        body.append('<div class="hm-next"><a class="hm-button hm-primary" href="/workflow/finish?workspace='+str(wid)+'">Continue to Complete &amp; publish</a></div>')
    return _doc(''.join(body),'Match & approve',styles,route='/workflow/review',wid=wid)

def _manual_artist(db,csrf,wid,key,items):
    name=items[0][2]; count=len(items)
    return ('<details class="hm-entity"><summary>'+e(name)+' <span class="hm-count">'+str(count)+' show(s)</span></summary>'
      '<div class="hm-entity-actions"><form method="post" action="/metadata/return-to-matching">'+
      matching_pages.hidden(csrf,wid,{'name':name})+
      '<button type="submit" class="secondary">Return to matching / split</button></form>'+
      '<a class="hm-button hm-secondary" href="/review/artist?'+e(urlencode({'workspace':wid,'event':items[0][1],'act':items[0][0]}))+'">Search catalog</a></div>'
      '<form method="post" action="/metadata/create-artist">'+matching_pages.hidden(csrf,wid,{'name':name})+
      '<div class="prep-grid">'+matching_pages.inputfield('display_name',name,'Artist name',maxlength=200)+
      matching_pages.inputfield('website','','Website','url')+matching_pages.inputfield('genre','','Genre',maxlength=200)+
      matching_pages.editor()+'</div><button type="submit">Create / update artist</button>'+
      '<p class="muted">If this artist already exists, this updates its details and links unmatched appearances. <a href="/workflow/recovery?'+e(urlencode({'workspace':wid,'q':name}))+'">Find existing artist</a></p></form>'+
      '<form class="hm-inline" method="post" action="/metadata/no-info">'+matching_pages.hidden(csrf,wid,{'name':name,'return_to':'metadata'})+
      '<button class="secondary">Real artist, no info available</button></form>'+
      matching_pages.old.group_skip(csrf,wid,'artist',key)+'</details>')

def _manual_venue(db,csrf,wid,key,items):
    eid,title,date,name=items[0]
    return ('<details class="hm-entity"><summary>'+e(name)+' <span class="hm-count">'+str(len(items))+' event(s)</span></summary>'
      '<div class="hm-entity-actions"><a class="hm-button hm-secondary" href="/review/venue?'+e(urlencode({'workspace':wid,'event':eid}))+'">Search catalog</a></div>'
      '<form method="post" action="/metadata/create-venue">'+matching_pages.hidden(csrf,wid,{'name':name})+
      '<div class="prep-grid">'+matching_pages.inputfield('display_name',name,'Venue name',maxlength=200)+
      matching_pages.inputfield('town','','Town',maxlength=100)+matching_pages.inputfield('website','','Website','url')+
      matching_pages.inputfield('maps','','Directions URL','url')+matching_pages.editor()+'</div>'+
      '<button type="submit">Create venue</button></form>'+matching_pages.old.group_skip(csrf,wid,'venue',key)+'</details>')

# Existing catalog records imported from legacy CSVs can have an intentionally
# empty display_name even though original_name/source_name is populated.
# Never use display_name alone for the final-workflow review list.
def _existing_catalog_identity(db,kind,entity_id,item,examples):
    column='original_name' if kind=='artist' else 'source_name'
    table='artists' if kind=='artist' else 'venues'
    row=db.execute(f'SELECT {column} FROM {table} WHERE id=?',(entity_id,)).fetchone()
    stored=(row[0] if row else '') or ''
    if kind=='artist':
        advertised=next((ex[1] for ex in examples if len(ex)>1 and ex[1].strip()),'')
    else:
        advertised=''
        for eid,*_ in examples:
            ev=db.execute('SELECT advertised_venue FROM events WHERE id=?',(eid,)).fetchone()
            if ev and ev[0] and ev[0].strip():
                advertised=ev[0]
                break
    return (item.get('display_name') or stored or advertised or '').strip()


def _existing_catalog_events(db,kind,examples,name):
    out=['<div class="hm-linked-events"><strong>Linked appearances</strong><ul>']
    seen=set()
    for record in examples:
        eid=record[0]
        if eid in seen:
            continue
        seen.add(eid)
        row=db.execute("""SELECT e.title,e.event_date,e.start_time,
                    COALESCE(NULLIF(v.display_name,''),NULLIF(v.source_name,''),e.advertised_venue,'')
                    FROM events e LEFT JOIN venues v ON v.id=e.venue_id
                    WHERE e.id=?""",(eid,)).fetchone()
        if not row:
            continue
        title,day,time,venue=row
        advertised=record[1] if kind=='artist' and len(record)>1 else ''
        line='<a href="/events/edit?id='+e(quote(str(eid),safe=''))+'">'+e(title or 'Untitled event')+'</a>'
        parts=[day or '',time or '',venue or '']
        parts=[e(x) for x in parts if x]
        if parts:line+=' <span class="hm-event-caption">· '+' · '.join(parts)+'</span>'
        if advertised and advertised.casefold()!=name.casefold():
            line+=' <span class="hm-event-caption">· Advertised performer: '+e(advertised)+'</span>'
        out.append('<li>'+line+'</li>')
    if not seen:
        out.append('<li>No event context found for this record.</li>')
    out.append('</ul></div>')
    return ''.join(out)

_FINISH_IDENTITY_CSS="""<style>
.hm-linked-events{margin:10px 0 12px;padding:10px 13px;background:#f4f8fc;border:1px solid #dce7f1;border-radius:8px;font-size:13px}
.hm-linked-events strong{color:#214761}.hm-linked-events ul{padding-left:19px;margin:6px 0 0}
.hm-linked-events li{margin:5px 0;line-height:1.5;overflow-wrap:anywhere}
.hm-event-caption{color:#526c82}
.hm-catalog-missing-name{color:#9b4d26;font-size:12px}
</style>"""

def _artist_metadata_actions(csrf,wid,artist_id,revision):
    fields=('<input type="hidden" name="csrf" value="'+e(csrf)+'">'
            '<input type="hidden" name="workspace" value="'+str(wid)+'">'
            '<input type="hidden" name="artist_id" value="'+e(artist_id)+'">'
            '<input type="hidden" name="revision" value="'+str(revision)+'">')
    return ('<div class="hm-artist-triage" style="display:flex;flex-wrap:wrap;gap:8px;margin:12px 0">'
            '<form method="post" action="/metadata/classify-event">'+fields+
            '<button type="submit" class="secondary">Event / lineup, not an artist</button></form>'
            '<form method="post" action="/metadata/queue-existing-artist">'+fields+
            '<input type="hidden" name="workflow_return" value="'+e('/workflow/review?'+urlencode({'workspace':wid,'view':'proposals'}))+'">'+
            '<button type="submit" class="secondary">Send to agent for research</button></form>'
            '<a href="/review/return-artist?workspace='+str(wid)+'&amp;artist='+e(artist_id)+'">Revisit artist research</a></div>')

def finish(db,root,csrf,params):
    wid,allws=active_workspace(db,params)
    body=[_intro('Complete & publish',3,'Finish only the records that need attention, then generate the site.')]
    if not wid:return _doc(''.join(body)+'<section class="hm-empty">Import a workspace first.</section>', 'Complete & publish')
    info=catalog_metadata.workspace_catalog(db,wid)
    # Explicitly deferred names remain in the normal unmatched artist queue.
    unmatched=info['unlinked_acts']; venues=info['unlinked_venues']
    artists=info['artist_items']; existing_venues=info['venue_items']
    total=len(unmatched)+len(venues)+len(artists)+len(existing_venues)
    body.append('<div class="hm-kpis">'+_badge(len(unmatched),'new artists')+_badge(len(venues),'new venues')+
                _badge(len(artists)+len(existing_venues),'existing needing research')+'</div>')
    body.append('<section class="hm-work-section" data-hm-finish-workspace="'+str(wid)+'"><div class="hm-section-top"><h2>Unfinished metadata</h2><span class="hm-count">'+str(total)+' entries</span></div>')
    if not total:body.append('<div class="hm-status-note hm-success">All workspace metadata review items are cleared.</div>')
    for label,kind,items in (('New artists','artist',unmatched),('New venues','venue',venues)):
        accordion_key='new-artists' if kind=='artist' else 'new-venues'
        body.append('<details class="hm-subtask" data-hm-finish-accordion="'+accordion_key+'"'+(' open' if items else '')+'><summary>'+e(label)+' ('+str(len(items))+')</summary>')
        for key,entries in sorted(items.items(),key=lambda item:item[0]):
            body.append(_manual_artist(db,csrf,wid,key,entries) if kind=='artist' else _manual_venue(db,csrf,wid,key,entries))
        body.append('</details>')
    for label,kind,items in (('Existing artists missing information','artist',artists),('Existing venues missing information','venue',existing_venues)):
        accordion_key='existing-artists' if kind=='artist' else 'existing-venues'
        body.append('<details class="hm-subtask" data-hm-finish-accordion="'+accordion_key+'"><summary>'+e(label)+' ('+str(len(items))+')</summary>')
        labeled=[(_existing_catalog_identity(db,kind,entity_id,item,examples),entity_id,item,examples)
                 for entity_id,item,examples in items]
        for name,entity_id,item,examples in sorted(labeled,key=lambda r:(r[0].casefold(),r[1])):
            table='artists' if kind=='artist' else 'venues'
            row=db.execute('SELECT image_filename FROM '+table+' WHERE id=?',(entity_id,)).fetchone()
            thumb=row[0] if row else ''
            # Prefill the edit form from the original catalog identity (or the
            # advertised act/venue) so "No info found" can be saved immediately.
            editable={**item,'display_name':name} if name else item
            caption=name or ('Unnamed catalog '+kind+' ['+str(entity_id)[:8]+']')
            warning='' if name else '<p class="hm-catalog-missing-name">No name stored. Check the linked event before saving.</p>'
            body.append('<details class="hm-entity"><summary>'+matching_pages.image_preview(thumb,caption)+
                        '<strong>'+e(caption)+'</strong> <span class="hm-count">'+str(len(examples))+
                        (' appearance(s)' if kind=='artist' else ' event(s)')+'</span></summary>'+warning+
                        _existing_catalog_events(db,kind,examples,name)+
                        ('' if kind!='artist' else _artist_metadata_actions(csrf,wid,entity_id,item['revision']))+
                        matching_pages.catalog_form(csrf,wid,kind,entity_id,editable,thumb)+'</details>')
        body.append('</details>')
    # Classification and requests are durable; provide reversible controls
    # without putting those records back in the unfinished metadata count.
    body.append(_recovery_link(wid))
    classified=existing_artist_triage.workspace_classified(db,wid)
    body.append('<details class="hm-subtask"><summary>Event/lineup identities ('+str(len(classified))+')</summary>'
                '<p class="hm-compact-help">These are preserved historical records, not individual artist identities.</p>')
    for aid,name,revision in classified:
        body.append('<form method="post" action="/metadata/restore-existing-artist">'
                    '<input type="hidden" name="csrf" value="'+e(csrf)+'">'
                    '<input type="hidden" name="workspace" value="'+str(wid)+'">'
                    '<input type="hidden" name="artist_id" value="'+e(aid)+'">'
                    '<input type="hidden" name="revision" value="'+str(revision)+'">'
                    +e(name)+' <button type="submit" class="secondary">Restore as artist</button></form>')
    body.append('</details>')
    body.append('<details class="hm-subtask"><summary>Event artwork &amp; metadata</summary>'
                '<p><a class="hm-button hm-secondary" href="/metadata?workspace='+str(wid)+'#events-special">Manage event artwork / metadata</a></p></details>')
    body.append('</section>')
    counts=dict(db.execute('SELECT review_state,COUNT(*) FROM workspace_events WHERE workspace_id=? GROUP BY review_state',(wid,)))
    count=db.execute('''SELECT count(*) FROM workspace_events we JOIN events e ON we.event_id=e.id
      WHERE we.workspace_id=? AND we.review_state!='excluded' AND NOT EXISTS
      (SELECT 1 FROM event_reconciliations m WHERE m.absorbed_event_id=e.id AND m.reversed_at_utc IS NULL)''',(wid,)).fetchone()[0]
    latest=static_publisher.latest_publication(root)
    body.append('<section class="hm-work-section hm-publish"><div class="hm-section-top"><h2>Build & upload</h2><span class="hm-count">'+str(count)+' eligible events</span></div>')
    if total:body.append('<p class="hm-status-note">'+str(total)+' metadata items remain. You can still publish without them.</p>')
    if counts.get('needs_review',0):body.append('<p class="hm-status-note hm-warning">'+str(counts['needs_review'])+' event(s) still flagged for review. Check your preview.</p>')
    # Associate the build button with the announcement editor even when it is
    # collapsed. The browser submits the current checkbox and draft fields.
    body.append('<div class="hm-publish-controls"><button class="hm-primary" type="submit" form="announcement-form" formaction="/publish/build">Generate website package</button>')
    if latest:body.append('<a class="hm-button hm-secondary" href="/site-preview/" target="_blank" rel="noopener">Preview latest package</a>')
    body.append('</div>')
    if latest:body.append('<p class="hm-location">Latest package: <code>'+e(latest)+'</code></p>')
    body.append(sftp_pages.panel(root,csrf,wid,params))
    ann=site_settings.load(root)['announcement']
    body.append('<details class="hm-subtask"><summary>Special announcement '+('· enabled' if ann['enabled'] else '· off')+'</summary>'
      '<p class="hm-compact-help">Changes are saved when you build. Uncheck to remove the announcement.</p>'
      '<form id="announcement-form" method="post" action="/publish/settings">'
      '<input type="hidden" name="announcement_form" value="1">'
      '<input type="hidden" name="csrf" value="'+e(csrf)+'"><input type="hidden" name="workspace" value="'+str(wid)+'">'
      '<label><input type="checkbox" name="enabled" value="1"'+(' checked' if ann['enabled'] else '')+'> Show announcement on website</label>'
      '<label>Message<textarea name="text" rows="2" maxlength="1800">'+e(ann['text'])+'</textarea></label>'
      '<label>Optional link<input type="url" name="url" value="'+e(ann['url'])+'" placeholder="https://..."></label>'
      '<label>Optional flyer<input id="announcement-file" type="file" accept="image/*"></label>'
      '<input id="announcement-data" type="hidden" name="image_data" value="">'
      '<p id="announcement-upload-status" class="hm-compact-help"></p>')
    flyer=site_settings.image_path(root,ann['image_filename'])
    if flyer:
        body.append('<img id="announcement-preview" class="flyer-preview" src="/publish/image/'+e(ann['image_filename'])+'" alt="Current flyer">'
                    '<label><input type="checkbox" name="remove_image" value="1"> Remove flyer</label>')
    else:body.append('<img id="announcement-preview" class="flyer-preview" alt="Flyer preview" hidden>')
    body.append('<button type="submit">Save announcement</button></form></details>')
    body.append('</section>')
    body.append('<script src="/assets/publish_announcement.js" defer></script>')
    return _doc(_return_to_forms(''.join(body),'/workflow/finish',wid),'Complete & publish',
                matching_pages.CSS+_FINISH_IDENTITY_CSS+'<script defer src="/assets/metadata_image.js"></script>',route='/workflow/finish',wid=wid)
