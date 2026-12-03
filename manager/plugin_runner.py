"""Manager-controlled plugin execution and schema-4 event import.

Plugins receive only a request file and write JSON; Manager exclusively opens
SQLite. A per-plugin venv isolates dependencies, NOT filesystem permissions.
"""
from __future__ import annotations
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import uuid
import time
from collections import Counter
from pathlib import Path
from . import storage, configuration
from .event_import import _indexes,_link_observation,_validate_envelope,_atomic_json

ID_RE=re.compile(r'^[a-z][a-z0-9_-]{1,40}$')
MAX_OUTPUT=10_000_000


def _stamp():return dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')


def discover_plugins(root):
    root=Path(root).resolve();base=root/'plugins'
    if not base.is_dir():return []
    results=[];seen=set();input_names=set()
    for directory in sorted(base.iterdir()):
        if not directory.is_dir() or directory.is_symlink() or directory.name.startswith('_'):continue
        manifest=directory/'plugin.json'
        if not manifest.is_file():continue
        if manifest.stat().st_size>32000:raise ValueError(f'Oversized plugin manifest: {manifest}')
        config=json.loads(manifest.read_text(encoding='utf-8-sig'))
        pid=config.get('id')
        if not isinstance(pid,str) or not ID_RE.fullmatch(pid) or directory.name!=pid or pid in seen:
            raise ValueError(f'Invalid or duplicate plugin ID: {directory.name}')
        seen.add(pid)
        entry=config.get('entrypoint','run.py')
        if not isinstance(entry,str) or not re.fullmatch(r'[A-Za-z0-9_-]+\.py',entry):raise ValueError(f'Invalid entrypoint for {pid}')
        if not (directory/entry).is_file() or (directory/entry).is_symlink():raise ValueError(f'Missing plugin executable: {pid}')
        required=('id','version','name','kind')
        if any(not isinstance(config.get(k),str) or not config[k] for k in required):raise ValueError(f'Missing plugin metadata: {pid}')
        requirements_file=directory/'requirements.txt'
        config['requirements']=[line.strip() for line in requirements_file.read_text(encoding='utf8').splitlines() if line.strip() and not line.strip().startswith('#')] if requirements_file.is_file() else []
        config['entrypoint']=entry;config['directory']=directory
        config['enabled']=config.get('enabled',True) is True
        if config['kind']=='manual_text':
            options=config.get('config',{})
            if not isinstance(options,dict):raise ValueError(f'Invalid configuration for {pid}')
            filename=options.get('filename',pid+'.txt')
            if not isinstance(filename,str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_. -]{0,119}\.txt',filename,re.I) or '..' in filename:
                raise ValueError(f'Invalid text input filename for {pid}')
            if config['enabled'] and filename.casefold() in input_names:
                raise ValueError(f'Multiple text plugins use {filename}; choose a distinct filename for each.')
            if config['enabled']:input_names.add(filename.casefold())
            config['config']={**options,'filename':filename}
            config['input_filename']=filename
        results.append(config)
    return results


def _select(root,plugin_id):
    for p in discover_plugins(root):
        if p['id']==plugin_id:return p
    raise ValueError('Unknown plugin: '+plugin_id)


def _venv_python(root,pid):
    base=Path(root).resolve()/'instance'/'plugin_venvs'/pid
    return base/('Scripts/python.exe' if os.name=='nt' else 'bin/python')


def venv_ready(interpreter, requirements=None):
    marker=interpreter.parent.parent/'.ready.json'
    if not interpreter.is_file() or not marker.is_file():return False
    try:data=json.loads(marker.read_text(encoding='utf8'))
    except (ValueError,OSError):return False
    return isinstance(data,dict) and (requirements is None or data.get('requirements')==requirements)


def list_plugins(root):
    rows=[]
    for p in discover_plugins(root):
        executable=_venv_python(root,p['id'])
        rows.append({'id':p['id'],'name':p['name'],'version':p['version'],
                     'enabled':p['enabled'],'kind':p['kind'],
                     'venv_ready':venv_ready(executable,p.get('requirements',[])),
                     'requirements':p.get('requirements',[]),
                     'description':p.get('description',''),
                     'input_filename':p.get('input_filename',''),
                     'input_hint':p.get('input_hint','Paste an event list in the format expected by this plugin.')})
    return rows


def setup_plugin(root,plugin_id,progress=None):
    root=Path(root).resolve();p=_select(root,plugin_id)
    interpreter=_venv_python(root,plugin_id);venv=interpreter.parent.parent
    report=progress if progress is not None else (lambda message:None)
    marker=venv/'.ready.json'
    if marker.is_file():marker.unlink()
    if not interpreter.is_file():
        report('Creating Python environment')
        subprocess.run([sys.executable,'-m','venv',str(venv)],check=True,timeout=120)
    requirements=p['directory']/'requirements.txt'
    if requirements.is_file() and p.get('requirements'):
        report('Installing plugin dependencies')
        if progress is None:
            subprocess.run([str(interpreter),'-m','pip','install','--disable-pip-version-check','-r',str(requirements)],check=True,timeout=600)
        else:
            try:
                result=subprocess.run([str(interpreter),'-m','pip','install','--disable-pip-version-check','-r',str(requirements)],
                                      capture_output=True,text=True,errors='replace',timeout=600)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError('Dependency installation timed out') from exc
            if result.returncode:
                details=(result.stderr or result.stdout or 'No diagnostic output').strip()[-900:]
                raise RuntimeError('Dependency installation failed: '+details)
    report('Finalizing plugin setup')
    marker.write_text(json.dumps({'plugin_id':plugin_id,'requirements':p.get('requirements',[]), 'installed_at':storage.utc_now()}),encoding='utf8')
    report('Plugin ready')
    return {'plugin_id':plugin_id,'interpreter':str(interpreter),'ready':True}


def _run_process(root,manifest,start,end):
    python=_venv_python(root,manifest['id'])
    if not venv_ready(python,manifest.get('requirements',[])):raise RuntimeError(f'Plugin {manifest["id"]} needs a venv. Run setup-plugin first.')
    scratch=Path(root)/'instance'/'plugin_runs';scratch.mkdir(parents=True,exist_ok=True)
    # Keep request/response and legacy generated text out of OldSiteData.
    with tempfile.TemporaryDirectory(prefix='run_'+manifest['id']+'_',dir=scratch) as temp:
        temp=Path(temp)
        request={
          'plugin_id':manifest['id'],'start_date':start,'end_date':end,
          'project_root':str(Path(root).resolve()),
          'timezone':configuration.load(root)['timezone'],
          'scratch_dir':str(temp/'work'),
          'config':manifest.get('config',{})}
        if manifest['kind']=='manual_text':
            source=Path(root)/'incoming'/manifest['input_filename']
            if source.is_symlink() or source.parent.is_symlink() or not source.is_file():
                raise ValueError(f'Missing or invalid pasted text for {manifest["id"]}')
            if source.stat().st_size>4_000_000:raise ValueError('Text input exceeds 4 MB')
            request['input_file']=str(source.resolve())
        (temp/'work').mkdir()
        request_path=temp/'request.json';response_path=temp/'response.json'
        request_path.write_text(json.dumps(request),encoding='utf8')
        env=os.environ.copy()
        for k in ('PYTHONPATH','PYTHONHOME','PYTHONSTARTUP','PYTHONUSERBASE'):env.pop(k,None)
        env['PYTHONNOUSERSITE']='1';env['PYTHONDONTWRITEBYTECODE']='1'
        entry=manifest['directory']/manifest['entrypoint']
        timeout=max(10,min(int(manifest.get('timeout_seconds',180)),900))
        try:
            run=subprocess.run([str(python),'-I',str(entry),str(request_path),str(response_path)],
              cwd=str(manifest['directory']),env=env,stdin=subprocess.DEVNULL,
              capture_output=True,timeout=timeout)
        except subprocess.TimeoutExpired:raise RuntimeError(f'{manifest["id"]} timed out after {timeout} seconds')
        if run.returncode:
            stderr=run.stderr.decode('utf8',errors='replace')[-1600:]
            raise RuntimeError(f'{manifest["id"]} exited {run.returncode}: {stderr}')
        if not response_path.is_file():raise RuntimeError(f'{manifest["id"]} produced no JSON response')
        if response_path.stat().st_size>MAX_OUTPUT:raise RuntimeError('Plugin JSON exceeds 10 MB')
        try:envelope=json.loads(response_path.read_text(encoding='utf8'))
        except (UnicodeDecodeError,json.JSONDecodeError) as exc:raise RuntimeError('Malformed plugin JSON') from exc
    return envelope


def _validate_timezone(envelope,zone):
    if not isinstance(envelope,dict):raise ValueError('Invalid plugin response')
    requested=envelope.get('requested_range') or {}
    if requested.get('timezone',zone)!=zone:raise ValueError('Plugin timezone differs from the configured Manager timezone')
    observations=envelope.get('observations',[])
    if isinstance(observations,list) and any(isinstance(ob,dict) and ob.get('timezone',zone)!=zone for ob in observations):
        raise ValueError('Observation timezone differs from the configured Manager timezone')


def _prepare(env,plugin_id,start,end):
    _validate_envelope(env,start,end)
    if env.get('plugin_id')!=plugin_id:raise ValueError('Plugin identity mismatch')
    if env.get('status')!='success':raise ValueError('Plugin did not report success')
    # Ensure plugins cannot smuggle arbitrary large or unsafe special content.
    for i,obs in enumerate(env['observations']):
        for key in ('start_time','end_time'):
            val=obs.get(key)
            if val is not None and (not isinstance(val,str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',val)):
                raise ValueError(f'Invalid {key} at {i}')
        acts=obs.get('advertised_acts',[])
        if not isinstance(acts,list) or any(not isinstance(act,dict) or not isinstance(act.get('name'),str) or len(act['name'])>200 for act in acts):
            raise ValueError(f'Invalid advertised acts at {i}')
        if not isinstance(obs['source_event_id'],str) or len(obs['source_event_id'])>200:
            raise ValueError(f'Invalid source ID at {i}')
        if not isinstance(obs['raw_text'],str) or len(obs['raw_text'])>20000:
            raise ValueError(f'Raw source too long at {i}')
    issues=env.get('parser_issues',[])
    if not isinstance(issues,list) or len(issues)>5000:raise ValueError('Invalid parser issues')
    for item in issues:
        if not isinstance(item,dict) or not isinstance(item.get('line_number'),int) or item['line_number']<0:
            raise ValueError('Invalid parser issue line')
        if not isinstance(item.get('raw_text'),str) or len(item['raw_text'])>10000:
            raise ValueError('Invalid parser issue text')
        if not isinstance(item.get('reason'),str) or len(item['reason'])>120:
            raise ValueError('Invalid parser issue reason')
    canonical={'observations':env['observations'],'parser_issues':issues,
               'plugin_id':plugin_id,'schema_version':env['schema_version'],
               'plugin_version':env.get('plugin_version',''),
               'warnings':env.get('warnings',[])}
    digest=hashlib.sha256(json.dumps(canonical,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    return digest,issues


def import_plugin_envelope(root,plugin_id,start,end,envelope):
    root=Path(root).resolve()
    dbfile=root/'instance'/'db'/'hendomusic.sqlite3'
    settings=configuration.load(root);zone=settings['timezone']
    _validate_timezone(envelope,zone)
    sha,issues=_prepare(envelope,plugin_id,start,end)
    if not dbfile.is_file():raise FileNotFoundError(dbfile)
    source_key='plugin:'+plugin_id
    parser_version='json/1.0:'+str(envelope.get('plugin_version',''))[:80]
    stamp=_stamp();bdir=root/'instance'/'backups';bdir.mkdir(parents=True,exist_ok=True)
    with storage.open_database(dbfile) as db:
        storage.integrity_check(db)
        if db.execute('PRAGMA user_version').fetchone()[0] not in (4,5,6,7,8,9,10,11,12,13):
            raise RuntimeError('Phase 2C requires database schema 4')
        found=db.execute('''SELECT sr.id,sr.workspace_id FROM source_runs sr JOIN workspaces w ON w.id=sr.workspace_id
                  WHERE w.start_date=? AND w.end_date=? AND w.timezone=? AND sr.source_key=?
                    AND sr.content_sha256=? AND sr.parser_version=?''',
                  (start,end,zone,source_key,sha,parser_version)).fetchone()
        if found:
            return {'phase':'phase2c_plugin_import','status':'already_imported',
                    'plugin':plugin_id,'workspace_id':found[1],'observations':len(envelope['observations']),
                    'counts':{},'database_integrity':'ok','report_path':None}
        backup=bdir/f'hendomusic_before_plugin_{plugin_id}_{stamp}.sqlite3'
        storage.backup_database(db,backup)
        venues,artists,kinds=_indexes(db)
        counts=Counter();now=storage.utc_now()
        # Archive first. An orphaned JSON after a failed transaction is safe;
        # a committed database row pointing to absent JSON would not be.
        archive=root/'instance'/'imports'/f'plugin_{plugin_id}_{start}_{end}_{sha[:20]}.json'
        _atomic_json(archive,envelope)
        # Keep this transaction atomic: invalid records cannot partially populate DB.
        with db:
            db.execute('''INSERT OR IGNORE INTO workspaces(start_date,end_date,timezone,created_at_utc)
                       VALUES(?,?,?,?)''',(start,end,zone,now))
            wid=db.execute('''SELECT id FROM workspaces WHERE start_date=? AND end_date=? AND timezone=?''',
                           (start,end,zone)).fetchone()[0]
            rid=db.execute('''INSERT INTO source_runs(workspace_id,source_key,content_sha256,parser_version,status,
                      total_observations,total_issues,imported_at_utc,envelope_path)
                      VALUES(?,?,?,?,?,?,?,?,?)''',
                      (wid,source_key,sha,parser_version,'success',len(envelope['observations']),len(issues),now,str(archive))).lastrowid
            for issue in issues:
                db.execute('INSERT INTO import_issues(source_run_id,line_number,raw_text,reason) VALUES(?,?,?,?)',
                           (rid,issue['line_number'],issue['raw_text'],issue['reason']))
            for ob in envelope['observations']:
                outcome,eid,problems=_link_observation(db,rid,source_key,ob,venues,artists,kinds,wid,now,place_suffixes=settings['venue_place_suffixes'])
                counts[outcome]+=1
                if problems:counts['flagged_observations']+=1
        storage.integrity_check(db)
        after=bdir/f'hendomusic_after_plugin_{plugin_id}_{stamp}.sqlite3'
        storage.backup_database(db,after)
        result={'phase':'phase2c_plugin_import','status':'imported','plugin':plugin_id,
                'workspace_id':wid,'date_range':[start,end],
                'observations':len(envelope['observations']),'parser_issues':len(issues),
                'source_warnings':envelope.get('warnings',[]),
                'counts':dict(counts),'source_sha256':sha,'archive':str(archive),
                'database_integrity':'ok','backup_before':str(backup),'backup_after':str(after)}
    reports=root/'instance'/'reports';reports.mkdir(parents=True,exist_ok=True)
    report=reports/f'phase2c_plugin_{plugin_id}_{stamp}.json'
    report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    result['report_path']=str(report)
    return result


def write_run_report(root, result):
    """Persist dry runs, completed runs and failures independently of DB writes."""
    root=Path(root).resolve()
    folder=root/'instance'/'reports';folder.mkdir(parents=True,exist_ok=True)
    pid=str(result.get('plugin','unknown'))
    if not ID_RE.fullmatch(pid):pid='invalid'
    name=f'phase2d_plugin_run_{pid}_{_stamp()}.json'
    dest=folder/name
    dest.write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n',encoding='utf8')
    return dest


def run_plugin(root,plugin_id,start,end,dry_run=False):
    root=Path(root).resolve()
    p=_select(root,plugin_id)
    if not p['enabled']:raise ValueError('Plugin disabled: '+plugin_id)
    a=dt.date.fromisoformat(start);b=dt.date.fromisoformat(end)
    if b<a or (b-a).days>35:raise ValueError('Date range must span 1–36 days')
    t0=time.monotonic()
    env=_run_process(root,p,start,end)
    _validate_timezone(env,configuration.load(root)['timezone'])
    sha,issues=_prepare(env,plugin_id,start,end)
    if dry_run:
        result={'phase':'phase2d_plugin_run','plugin':plugin_id,'date_range':[start,end],
                'observations':len(env['observations']),'parser_issues':len(issues),
                'quality_exclusions':env.get('quality_exclusions',[]),
                'source_warnings':env.get('warnings',[]),
                'sha256':sha,'status':'validated_no_database_changes',
                'duration_seconds':round(time.monotonic()-t0,1),
                'database_changed':False,
                'note':'Dry run. No database records were imported or modified.'}
    else:
        result=import_plugin_envelope(root,plugin_id,start,end,env)
        result['quality_exclusions']=env.get('quality_exclusions',[])
        result['duration_seconds']=round(time.monotonic()-t0,1)
        result['database_changed']=result['status']=='imported'
        result['source_warnings']=env.get('warnings',[])
    run_file=write_run_report(root,result)
    result['run_report_path']=str(run_file)
    # Return the same shape as before for CLI backwards compatibility.
    return result
