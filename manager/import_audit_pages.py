"""Local event import diagnostics and inspection pages."""
from __future__ import annotations
import html
import re
import json
from pathlib import Path
from urllib.parse import urlencode
from .import_inspection_pages import layout
from .plugin_runner import list_plugins
from . import plugin_groups
from .import_diagnostics import diagnostic_report
from .quality_audit import latest_quality_report


def e(s):return html.escape(str(s if s is not None else ''),quote=True)


def plugins_page(root,csrf,params):
    plugins=list_plugins(root)
    groups=plugin_groups.load(root)['groups']
    scrapers=plugins
    notice=(params.get('result') or [''])[0][:180]
    start=(params.get('start') or [''])[0]
    end=(params.get('end') or [''])[0]
    out=['<div class="box"><b>Run a scraper</b><p>Choose a scraper and date range.</p>',
         '<p>New plugins can be set up here. Dependency installation can take a few minutes.</p>']
    report_name=(params.get('report') or [''])[0]
    report=None
    if report_name and re.fullmatch(r'phase2d_plugin_run_[a-z0-9_-]+_\d{8}T\d{6}_\d+Z\.json',report_name):
        filepath=Path(root)/'instance'/'reports'/report_name
        if filepath.is_file() and filepath.stat().st_size<200_000:
            try:report=json.loads(filepath.read_text(encoding='utf8'))
            except (ValueError,OSError):pass
    if report:
        state=report.get('status','unknown')
        detail='<p><b>Result: '+e(state)+'</b> · '+e(report.get('plugin',''))+' · '+e(report.get('duration_seconds','?'))+' seconds</p>'
        if state=='failed':detail+='<p class="note"><b>Plugin failed:</b> '+e(report.get('error','Unknown failure'))+'</p>'
        else:
            detail+='<p>'+str(report.get('observations',0))+' observations · '+str(report.get('parser_issues',0))+' parser issues'
            if report.get('counts'):detail+=' · '+e(str(report['counts']))
            detail+='</p>'
            if report.get('quality_exclusions'):detail+='<p>'+str(len(report['quality_exclusions']))+' non-event entries quarantined; see Parser issues.</p>'
            if report.get('source_warnings'):detail+='<p><b>Warnings:</b> '+e('; '.join(report['source_warnings']))+'</p>'
        out.append('<div class="box" role="status">'+detail+'</div>')
    elif notice:out.append('<p><strong>Last action:</strong> '+e(notice)+'</p>')
    out.append('<form id="plugin-run-form" method="post" action="/plugins/run"><input type="hidden" name="csrf" value="'+e(csrf)+'">')
    out.append('<label>Plugin <select name="plugin">')
    for p in plugins:
        out.append('<option value="'+e(p['id'])+'"'+(' disabled' if not p['venv_ready'] else '')+'>'+e(p['name'])+(' (needs setup)' if not p['venv_ready'] else '')+'</option>')
    out.append('</select></label> <label>Start <input name="start" type="date" required value="'+e(start)+'"></label> '
               '<label>End <input name="end" type="date" required value="'+e(end)+'"></label> '
               '<label><input type="checkbox" name="dry_run" value="1"> Dry run (no database changes)</label> '
               '<button id="plugin-submit">Run selected plugin</button></form><p id="plugin-status" role="status" aria-live="polite"></p></div>')
    out.append('<div class="box"><h2>Scraper groups</h2><p>Choose which scrapers run together. A plugin can belong to several groups.</p>')
    for group in groups:
        gid=e(group['id'])
        out.append('<section class="box"><form method="post" action="/plugins/groups/save">'
                   '<input type="hidden" name="csrf" value="'+e(csrf)+'">'
                   '<input type="hidden" name="group" value="'+gid+'">')
        if group['id']=='weekly':
            out.append('<h3>Weekly (default)</h3><input type="hidden" name="name" value="Weekly">')
        else:
            out.append('<label>Group name <input name="name" required maxlength="80" value="'+e(group['name'])+'"></label>')
        for p in scrapers:
            out.append('<label style="display:inline-block;margin:6px 14px 6px 0">'
                       '<input type="checkbox" name="plugins" value="'+e(p['id'])+'"'
                       +(' checked' if p['id'] in group['plugins'] else '')+'>'+e(p['name'])+'</label>')
        if not scrapers:out.append('<p>No plugins installed.</p>')
        out.append('<p><button type="submit">Save group</button></p></form>')
        if group['id']!='weekly':
            out.append('<form method="post" action="/plugins/groups/delete">'
                       '<input type="hidden" name="csrf" value="'+e(csrf)+'">'
                       '<input type="hidden" name="group" value="'+gid+'">'
                       '<button class="secondary" type="submit">Delete group</button></form>')
        out.append('</section>')
    out.append('<details><summary>Create scraper group</summary><form method="post" action="/plugins/groups/save">'
               '<input type="hidden" name="csrf" value="'+e(csrf)+'">'
               '<input type="hidden" name="group" value="new">'
               '<label>Name <input name="name" maxlength="80" required></label><p>Include:</p>')
    for p in scrapers:
        out.append('<label style="display:inline-block;margin:6px 14px 6px 0">'
                   '<input type="checkbox" name="plugins" value="'+e(p['id'])+'">'+e(p['name'])+'</label>')
    out.append('<p><button type="submit">Create group</button></p></form></details></div>')
    out.append('<div class="box"><p id="plugin-setup-status" role="status" aria-live="polite"></p>')
    out.append('<p><small>Only set up plugins you trust. Setup installs dependencies from the plugin requirements.txt file.</small></p>')
    out.append('<table><tr><th>Plugin</th><th>Type</th><th>Groups</th><th>Dependencies</th><th>Status</th><th>Action</th></tr>')
    for p in plugins:
        pid=e(p['id'])
        status=('Ready' if p['venv_ready'] else 'Needs setup')
        action=''
        if not p['venv_ready']:
            action=('<form method="post" action="/plugins/setup"><input type="hidden" name="csrf" value="'+e(csrf)+'">'
                    '<input type="hidden" name="plugin" value="'+pid+'">'
                    '<button type="submit" data-plugin-setup="'+pid+'">Set up</button></form>')
        out.append('<tr data-plugin-id="'+pid+'"><td>'+e(p['name'])+'<br><small>'+pid+'</small></td><td>'+e(p['kind'])+'</td><td>'+e(', '.join(g['name'] for g in groups if p['id'] in g['plugins']) or ('Manual import' if p['kind']=='manual_text' else 'Unassigned'))+'</td><td>'+e(', '.join(p['requirements']) if p['requirements'] else 'stdlib only')+'</td><td data-plugin-state>'+e(status)+'</td><td>'+action+'</td></tr>')
    out.append('</table></div>')
    report_dir=Path(root)/'instance'/'reports'
    history=[]
    if report_dir.is_dir():
        for file in sorted(report_dir.glob('phase2d_plugin_run_*.json'),reverse=True)[:12]:
            try:
                if file.stat().st_size<200_000:
                    item=json.loads(file.read_text(encoding='utf8'))
                    if isinstance(item,dict):history.append((file.name,item))
            except (OSError,ValueError):continue
    out.append('<div class="box"><b>Recent plugin runs</b><table><tr><th>Plugin</th><th>Result</th><th>Details</th></tr>')
    for filename,row in history:
        out.append('<tr><td>'+e(row.get('plugin','unknown'))+'</td><td><a href="/plugins?report='+e(filename)+'">'+e(row.get('status','unknown'))+'</a></td><td>'+str(row.get('observations',0))+' observations · '+e(str(row.get('duration_seconds','?')))+' seconds</td></tr>')
    if not history:out.append('<tr><td colspan="3">No run history yet.</td></tr>')
    out.append('</table></div><script src="/assets/plugin_run.js" defer></script><script src="/assets/plugin_setup.js" defer></script><p>Paste event lists for installed text parsers on <a href="/workflow/collect">Collect &amp; deduplicate</a>.</p>')
    out.append('<p><a href="/imports">View workspaces</a> · <a href="/diagnostics">Review event diagnostics</a></p>')
    return layout(''.join(out),'Scraper plugins')


def audit_page(root,args):
    val=(args.get('workspace') or [''])[0]
    workspace=int(val) if val.isdecimal() else None
    try:report=diagnostic_report(root,workspace)
    except ValueError as exc:return layout('<div class="box">'+e(exc)+'</div>','Event audit')
    out=[]
    w=report['workspace']
    out.append('<div class="box"><strong>Workspace #'+str(w['id'])+'</strong> · '+e(w['start_date'])+' to '+e(w['end_date'])+'<br>'+str(report['event_count'])+' distinct events · '+e(str(report['workspace_review_states']))+'</div>')
    out.append('<div class="box"><b>Why events need review</b><table><tr><th>Reason</th><th>Observations</th></tr>')
    for key,count in sorted(report['review_reasons'].items(),key=lambda item:-item[1]):
        out.append('<tr><td>'+e(key)+'</td><td>'+str(count)+'</td></tr>')
    out.append('</table><p><small>Warnings include importer inference. Missing metadata is not automatically an error.</small></p></div>')
    overlap=report['source_overlap_event_counts']
    out.append('<div class="box"><b>Cross-source evidence</b><p>'+e(str(overlap))+' event counts by number of distinct sources.</p></div>')
    pub=report['published_html']
    out.append('<div class="box"><b>Archived HTML comparator</b><p>File: '+e(pub['file'] or 'None found')+'; event cards in range: '+str(pub['cards_in_range'])+'</p><p>See the diagnostic report for details.</p></div>')
    out.append('<div class="box"><b>Flagged event details</b><table><tr><th>Event</th><th>Review reasons</th></tr>')
    for event in report['flagged_events']:
        out.append('<tr><td><a href="/events/edit?id='+e(event['event_id'])+'">'+e(event['title'])+'</a><br><small>'+e(event['date'])+' · '+e(event['venue'])+'</small></td><td>'+e(', '.join(event['reasons']))+'</td></tr>')
    out.append('</table></div>')
    if report['parser_issues']:
        out.append('<div class="box"><b>Parser issues</b><table><tr><th>Source</th><th>Original</th><th>Reason</th></tr>')
        for issue in report['parser_issues']:
            out.append('<tr><td>'+e(issue['source'])+' line '+str(issue['line'])+'</td><td>'+e(issue['text'])+'</td><td>'+e(issue['reason'])+'</td></tr>')
        out.append('</table></div>')
    return layout(''.join(out),'Event audit')


def quality_page(root,params):
    raw=(params.get('workspace') or [''])[0]
    workspace=int(raw) if raw.isdecimal() else None
    report=latest_quality_report(root,workspace)
    if not report:
        return layout('<div class="box">No quality scan yet. Run <code>python -m manager quality-scan</code> first.</div>','Data quality')
    out=['<div class="box"><strong>Workspace #'+str(report['workspace']['id'])+'</strong> · '+str(report['event_count'])+' events checked · '+str(len(report['suspect_events']))+' suspect listings · '+str(len(report['possible_duplicate_pairs']))+' possible duplicate pairs</div>']
    out.append('<div class="box"><strong>Potential duplicates</strong><p>Suggestions only; no events have been merged automatically.</p><table><tr><th>Event A</th><th>Event B</th><th>Evidence</th></tr>')
    for pair in report['possible_duplicate_pairs'][:200]:
        out.append('<tr><td><a href="/events/edit?id='+e(pair['left_event_id'])+'">'+e(pair['left_title'])+'</a><br><small>'+e(pair['left_venue'])+'</small></td><td><a href="/events/edit?id='+e(pair['right_event_id'])+'">'+e(pair['right_title'])+'</a><br><small>'+e(pair['right_venue'])+'</small></td><td>'+e(pair['date'])+' '+e(pair['time'])+' · '+str(pair['score'])+'/100 · '+e(pair['reason'])+'</td></tr>')
    out.append('</table></div><div class="box"><strong>Suspect event entries</strong><table><tr><th>Event</th><th>Reason</th></tr>')
    for row in report['suspect_events']:
        out.append('<tr><td><a href="/events/edit?id='+e(row['event_id'])+'">'+e(row['title'])+'</a><br><small>'+e(row['date'])+' · '+e(row['venue'])+'</small></td><td>'+e(row['reason'])+'</td></tr>')
    out.append('</table></div>')
    return layout(''.join(out),'Data quality')
