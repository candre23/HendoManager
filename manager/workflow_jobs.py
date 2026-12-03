"""One at a time, local-only weekly scraper batches; no browser thread blocking."""
from __future__ import annotations
import datetime as dt
import os
import tempfile
import threading
from pathlib import Path
from .plugin_runner import list_plugins, run_plugin
from . import quality_audit, storage, configuration, plugin_groups

_LOCK = threading.RLock()
_JOB = {'state': 'idle', 'completed': [], 'skipped': [], 'errors': [], 'total': 0}

def snapshot():
    with _LOCK:
        return {k:(list(v) if isinstance(v,list) else v) for k,v in _JOB.items()}

def input_path(root,p):
    filename=p.get('input_filename')
    if not filename:return None
    folder=Path(root)/'incoming';target=folder/filename
    if folder.is_symlink() or target.is_symlink():raise ValueError('Text input cannot be a symlink')
    return target

def has_input(root,p):
    path=input_path(root,p)
    return path is None or (path.is_file() and path.stat().st_size>0)

def text_plugins(root):
    return [p for p in list_plugins(root) if p['kind']=='manual_text']


def candidates(root,group_id='weekly'):
    members=set(plugin_groups.resolve(root,group_id)['plugins'])
    selected=[p for p in list_plugins(root) if p['id'] in members]
    ready=[p for p in selected if p['venv_ready'] and has_input(root,p)]
    skipped=[{'name':p['name'],'reason':('Needs setup' if not p['venv_ready'] else 'Pasted text missing')} for p in selected if p not in ready]
    return ready,skipped

def _validate_text(text):
    if not isinstance(text,str) or not text.strip():raise ValueError('Paste nonempty event text first')
    raw=text.encode('utf-8')
    if len(raw)>1_000_000 or len(text)>500_000:raise ValueError('Pasted text exceeds the 1 MB input limit')
    return raw

def save_text(root,p,text):
    raw=_validate_text(text)
    target=input_path(root,p)
    if target is None:raise ValueError('Plugin does not accept pasted text')
    target.parent.mkdir(parents=True,exist_ok=True)
    temp_path=None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent,prefix='.text_',suffix='.tmp',delete=False) as stream:
            temp_path=Path(stream.name);stream.write(raw)
        os.replace(temp_path,target)
    finally:
        if temp_path and temp_path.exists():temp_path.unlink()
    return target

def save_facebook_text(root,text):
    # Compatibility for scripts written against the original helper.
    return save_text(root,{'input_filename':'facebook_raw.txt'},text)

def start(root,start_date,end_date,facebook_text=None,only_facebook=False,*,text_inputs=None,only_plugin=None,group_id='weekly'):
    a=dt.date.fromisoformat(start_date);b=dt.date.fromisoformat(end_date)
    if b<a or (b-a).days>35:raise ValueError('Date range must be between 1 and 36 days')
    with _LOCK:
        if _JOB['state']=='running':raise ValueError('A scraper batch is already running')
        rows=list_plugins(root)
        manual={p['id']:p for p in rows if p.get('kind')=='manual_text'}
        inputs=dict(text_inputs or {})
        if facebook_text is not None:inputs['facebook-text']=facebook_text
        if only_facebook:only_plugin='facebook-text'
        if only_plugin is not None and only_plugin not in manual:raise ValueError('Unknown text plugin')
        if only_plugin is not None:inputs={pid:text for pid,text in inputs.items() if pid==only_plugin}
        for pid,text in inputs.items():
            if pid not in manual:raise ValueError('Unknown text plugin: '+pid)
            _validate_text(text);input_path(root,manual[pid])
        if only_plugin is not None:
            p=manual[only_plugin]
            if not p['venv_ready'] or (only_plugin not in inputs and not has_input(root,p)):
                raise ValueError('Text plugin needs setup or pasted text')
        # Save only the submitted parser for a single-plugin run. Other unsent drafts
        # are not accidentally imported when clicking a different parser's button.
        for pid,text in inputs.items():
            if only_plugin is None or pid==only_plugin:save_text(root,manual[pid],text)
        selected_group=plugin_groups.resolve(root,group_id)
        enabled,skipped=candidates(root,group_id)
        if only_plugin is not None:
            p=manual[only_plugin]
            enabled=[p]
            skipped=[]
            selected_group={'id':'manual','name':p['name']}
        if not enabled:raise ValueError('No ready scrapers in this group. Check Scraper plugins / setup.')
        _JOB.clear()
        _JOB.update(state='running', start=start_date, end=end_date, group=selected_group['name'], group_id=selected_group['id'], current='', completed=[], errors=[],
                    skipped=skipped, quality=None, total=len(enabled), started_utc=dt.datetime.now(dt.timezone.utc).isoformat())
    worker=threading.Thread(target=_execute,args=(root,start_date,end_date,[p['id'] for p in enabled]),
                            name='hendomusic-scraper-batch',daemon=True)
    worker.start()
    return snapshot()

def _execute(root,start_date,end_date,plugin_ids):
    for pid in plugin_ids:
        with _LOCK:_JOB['current']=pid
        try:
            result=run_plugin(root,pid,start_date,end_date)
            with _LOCK:_JOB['completed'].append({'plugin':pid,'status':result.get('status','finished'),
                 'observations':result.get('observations',0), 'report':Path(result['run_report_path']).name})
        except Exception as exc:
            with _LOCK:_JOB['errors'].append({'plugin':pid,'error':str(exc)[:500]})
    # Duplication suggestions are created by the Manager quality scan, not the
    # individual scraper import. Run it once after ALL imports have finished.
    # Re-running is safe: existing decisions are retained, and new suggestions
    # are inserted only when they do not already exist.
    try:
        with _LOCK:_JOB['current']='Checking duplicates'
        with storage.open_database(Path(root)/'instance'/'db'/'hendomusic.sqlite3') as db:
            row=db.execute('''SELECT id FROM workspaces WHERE start_date=? AND end_date=?
                  AND timezone=? ORDER BY id DESC LIMIT 1''',
                  (start_date,end_date,configuration.load(root)['timezone'])).fetchone()
        if row:
            report=quality_audit.quality_scan(root,row[0],record_suggestions=True)
            with _LOCK:_JOB['quality']={'workspace_id':row[0],
                 'suggestions_recorded':report['suggestions_recorded'],
                 'possible_duplicate_pairs':len(report['possible_duplicate_pairs']),
                 'pending_candidate_pairs':report['pending_candidate_pairs'],
                 'pending_workspace_pairs':report['pending_workspace_pairs'],
                 'candidate_review_status':report['candidate_review_status'],
                 'events_flagged':report['events_flagged']}
        else:
            with _LOCK:_JOB['errors'].append({'plugin':'duplicate scan',
                'error':'No workspace was created for the selected dates.'})
    except Exception as exc:
        with _LOCK:_JOB['errors'].append({'plugin':'duplicate scan','error':str(exc)[:500]})
    with _LOCK:
        _JOB['state']='completed_with_errors' if _JOB['errors'] else 'completed'
        _JOB['current']=''
        _JOB['finished_utc']=dt.datetime.now(dt.timezone.utc).isoformat()
