"""Read-only pages for inspecting imported source events."""
from __future__ import annotations
import html
import json
from urllib.parse import urlencode,quote


def esc(value):return html.escape(str(value if value is not None else ''),quote=True)
CSS='''
body{font:15px system-ui,sans-serif;max-width:1150px;margin:25px auto;padding:0 18px;background:#f5f6f9;color:#25303c}
h1{font-size:1.65rem}a{color:#264d7c}nav{display:flex;gap:15px;flex-wrap:wrap}
.box{background:#fff;border:1px solid #dce0e7;border-radius:8px;margin:12px 0;padding:14px}
small,.muted{color:#657183}.row{display:flex;justify-content:space-between;gap:18px;flex-wrap:wrap}
.tag{display:inline-block;border-radius:15px;background:#edf1f6;padding:3px 9px;font-size:12px}
button{padding:7px 12px;background:#274969;color:#fff;border:0;border-radius:5px;cursor:pointer}
input,select{font:inherit;padding:7px;border:1px solid #bdc8d5;border-radius:4px}
form.inline{display:inline}code{white-space:pre-wrap}table{border-collapse:collapse;width:100%}td,th{padding:8px;text-align:left;border-bottom:1px solid #e5e9ee;vertical-align:top}
'''
def layout(body,title):
    return '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+esc(title)+'</title><style>'+CSS+'</style></head><body><h1>HendoMusic Manager | '+esc(title)+'</h1><nav><a href="/metadata">Workspace metadata</a><a href="/metadata/matches">Quick artist matches</a><a href="/review/queue">Review queue</a><a href="/review/duplicates">Reconcile duplicates</a><a href="/">Identity matches</a><a href="/events">Event drafts</a><a href="/imports">Import workspaces</a><a href="/review-events">Imported events</a><a href="/review-events/issues">Parser issues</a><a href="/diagnostics">Event audit</a><a href="/plugins">Scraper plugins</a><a href="/quality">Data quality</a></nav>'+body+'</body></html>'


def workspaces(db):
    rows=db.execute('''SELECT w.id,w.start_date,w.end_date,
        (SELECT COUNT(*) FROM workspace_events we WHERE we.workspace_id=w.id),
        (SELECT COUNT(*) FROM source_runs r WHERE r.workspace_id=w.id)
        FROM workspaces w ORDER BY w.id DESC''').fetchall()
    out=[]
    for wid,start,end,events,sources in rows:
        out.append(f'<div class="box row"><div><b>{esc(start)} through {esc(end)}</b><br><small>{events} event drafts · {sources} source runs · Workspace #{wid}</small></div><a href="/review-events?workspace={wid}">Review events</a></div>')
        reports=db.execute('''SELECT source_key,total_observations,total_issues,imported_at_utc FROM source_runs
                            WHERE workspace_id=? ORDER BY source_key''',(wid,)).fetchall()
        if reports:
            out.append('<div class="box"><table><tr><th>Source</th><th>Observations</th><th>Issues</th></tr>')
            for source,obs,issues,_ in reports:
                out.append(f'<tr><td>{esc(source)}</td><td>{obs}</td><td>{issues}</td></tr>')
            out.append('</table></div>')
    if not rows:out.append('<div class="box">No workspaces yet. Collect events to get started.</div>')
    return layout(''.join(out),'Import workspaces')


def imported_events(db,args):
    value=(args.get('workspace') or [''])[0]
    wid=int(value) if value.isdecimal() else None
    status=(args.get('status') or ['all'])[0]
    if status not in ('all','imported','needs_review','confirmed','excluded'):status='all'
    page_str=(args.get('page') or ['1'])[0]
    page=max(1,min(100000,int(page_str) if page_str.isdecimal() else 1))
    if wid is None:
        row=db.execute('SELECT id FROM workspaces ORDER BY id DESC LIMIT 1').fetchone()
        wid=row[0] if row else None
    out=[]
    if wid is None:return layout('<div class="box">No imported workspace yet.</div>','Imported events')
    params=[wid]
    where='WHERE we.workspace_id=?'
    if status!='all':
        where+=' AND we.review_state=?';params.append(status)
    total=db.execute('SELECT COUNT(*) FROM workspace_events we '+where,params).fetchone()[0]
    pages=max(1,(total+49)//50);page=min(page,pages)
    counts=dict(db.execute('SELECT review_state,COUNT(*) FROM workspace_events WHERE workspace_id=? GROUP BY review_state',(wid,)))
    out.append(f'<div class="box">Workspace #{wid} · {total} matching events. '+', '.join(f'{esc(k)}: {n}' for k,n in counts.items())+'</div>')
    out.append('<form method="get"><input type="hidden" name="workspace" value="'+str(wid)+'"><label>Filter: <select name="status">')
    for option in ('all','imported','needs_review','confirmed','excluded'):
        out.append(f'<option value="{option}"'+(' selected' if option==status else '')+'>'+option.replace('_',' ').title()+'</option>')
    out.append('</select></label> <button>Apply</button></form>')
    rows=db.execute('''SELECT e.id,e.event_date,e.start_time,e.title,e.advertised_venue,
        we.review_state,(SELECT COUNT(*) FROM event_observations eo WHERE eo.event_id=e.id),
        (SELECT COUNT(*) FROM event_acts ea WHERE ea.event_id=e.id)
        FROM workspace_events we JOIN events e ON e.id=we.event_id '''+where+
        ' ORDER BY e.event_date,e.start_time,e.advertised_venue,e.title LIMIT ? OFFSET ?',
        [*params,50,(page-1)*50]).fetchall()
    for eid,date,start,title,venue,review,observations,acts in rows:
        out.append('<div class="box row"><div><b>'+esc(title)+'</b><br><small>'+esc(date)+' '+esc(start or '(time unknown)')+' | '+esc(venue)+' | '+str(acts)+' acts | '+str(observations)+' sources | '+esc(review)+'</small></div><a href="/events/edit?id='+quote(eid)+'">Edit / inspect</a></div>')
    query={'workspace':str(wid),'status':status}
    out.append('<div class="box row">')
    if page>1:out.append('<a href="/review-events?'+esc(urlencode({**query,'page':page-1}))+'">Previous</a>')
    out.append(f'<span>Page {page} of {pages}</span>')
    if page<pages:out.append('<a href="/review-events?'+esc(urlencode({**query,'page':page+1}))+'">Next</a>')
    out.append('</div>')
    return layout(''.join(out),'Imported events')


def duplicate_page(db,csrf,args):
    state=(args.get('status') or ['pending'])[0]
    if state not in ('pending','same','different','deferred','all'):state='pending'
    where='' if state=='all' else 'WHERE m.status=?'
    rows=db.execute('''SELECT m.id,m.score,m.reason,m.status,
            a.id,a.title,a.event_date,a.advertised_venue,a.start_time,
            b.id,b.title,b.event_date,b.advertised_venue,b.start_time
        FROM event_match_suggestions m JOIN events a ON m.left_event_id=a.id
        JOIN events b ON m.right_event_id=b.id '''+where+' ORDER BY m.score DESC,m.id LIMIT 150',(() if state=='all' else (state,))).fetchall()
    out=['<div class="box"><b>Decisions here do not combine records.</b> Same/Different/Defer records your review for the future controlled event merge workflow.</div>']
    for row in rows:
        id,score,reason,status,*data=row
        a=data[:5];b=data[5:]
        out.append(f'<div class="box"><span class="tag">#{id}: {score}/100 · {esc(reason)} · {esc(status)}</span>')
        for event in (a,b):
            eid,title,date,venue,start=event
            out.append(f'<p><a href="/events/edit?id={quote(eid)}">{esc(title)}</a> · {esc(date)} {esc(start)} · {esc(venue)}</p>')
        for choice in ('same','different','deferred','pending'):
            if choice==status:continue
            out.append(f'<form class="inline" method="post" action="/event-match/decision"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="id" value="{id}"><input type="hidden" name="decision" value="{choice}"><button>{esc(choice.title())}</button></form> ')
        out.append('</div>')
    if not rows:out.append('<div class="box">No suggestions in this category.</div>')
    out.append('<p>Show status: '+', '.join('<a href="/review-events/duplicates?status='+q+'">'+q+'</a>' for q in ('pending','same','different','deferred','all'))+'</p>')
    return layout(''.join(out),'Possible event duplicates')


def issues_page(db):
    rows=db.execute('''SELECT s.source_key,i.line_number,i.raw_text,i.reason,w.start_date,w.end_date
        FROM import_issues i JOIN source_runs s ON i.source_run_id=s.id
        JOIN workspaces w ON w.id=s.workspace_id ORDER BY s.id DESC,i.line_number LIMIT 250''').fetchall()
    out=['<div class="box">Source lines are retained even when they cannot be normalized. Notes inside multi-show blocks are preserved as context.</div>']
    if rows:
        out.append('<div class="box"><table><tr><th>Source / line</th><th>Original text</th><th>Issue</th></tr>')
        for key,line,raw,reason,start,end in rows:
            out.append(f'<tr><td>{esc(key)}<br><small>Line {line} · {esc(start)}–{esc(end)}</small></td><td>{esc(raw)}</td><td>{esc(reason)}</td></tr>')
        out.append('</table></div>')
    else:out.append('<div class="box">No parser issues recorded.</div>')
    return layout(''.join(out),'Parser issues')
