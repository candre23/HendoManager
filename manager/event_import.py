"""Import and reconcile event observations from staged source data."""
from __future__ import annotations
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import uuid
from collections import Counter,defaultdict
from pathlib import Path
from . import storage, configuration
from .canonical import normalize_name, name_for_matching, name_for_matching
from .event_text_parser import PARSER_VERSION, envelope_from_text
from .event_extension import url
from .workspace_event_schema import migrate
from .quality_match import event_key, candidate_pair

NAMESPACE=uuid.UUID('0c855f7b-59c7-4d44-8fd0-b6c97e913bb2')


def _stamp():
    return dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')


def read_week_config(root,db,batch_id):
    """Read, never execute, the original .bat; require its exact staged checksum."""
    rel='global_week-config.bat'
    row=db.execute('SELECT content_sha256 FROM batch_files WHERE batch_id=? AND relative_path=?',(batch_id,rel)).fetchone()
    if not row:raise RuntimeError('Week configuration absent from Phase 1 source manifest. Specify --start-date and --end-date.')
    path=root/'OldSiteData'/rel
    if not path.is_file():raise FileNotFoundError(f'Missing legacy week config {path}; specify --start-date/--end-date')
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=row[0]:
        raise RuntimeError('Legacy week config changed since Phase 1 staging. Re-run Phase 1 to capture the new week, or specify --start-date and --end-date.')
    text=raw.decode('utf-8-sig',errors='replace')
    dates={}
    for line in text.splitlines():
        m=re.fullmatch(r'\s*set\s+(START_DATE|END_DATE)\s*=\s*(\d{4}-\d{2}-\d{2})\s*',line,re.I)
        if m:dates[m.group(1).upper()]=m.group(2)
    if not all(k in dates for k in ('START_DATE','END_DATE')):raise ValueError('Legacy week config has no valid START_DATE/END_DATE')
    return dates['START_DATE'],dates['END_DATE']


def latest_batch_sources(db,batch_id):
    return [(rel,sha,raw) for rel,sha,raw in db.execute('''SELECT bf.relative_path,bf.content_sha256,ls.content_bytes
       FROM batch_files bf JOIN legacy_sources ls ON ls.relative_path=bf.relative_path
       AND ls.content_sha256=bf.content_sha256
       WHERE bf.batch_id=? AND LOWER(bf.relative_path) LIKE 'tomerge/%.txt'
       ORDER BY bf.relative_path''',(batch_id,))]


def _indexes(db):
    venue_aliases=defaultdict(set);venue_exact=defaultdict(set);venue_confirmed=defaultdict(set)
    artist_aliases=defaultdict(set);artist_exact=defaultdict(set);artist_kind={}
    artist_confirmed=defaultdict(set);artist_article_keys=defaultdict(set)
    for id,source,display in db.execute('SELECT id,source_name,display_name FROM venues'):
        if normalize_name(source):venue_exact[normalize_name(source)].add(id)
        for name in (source,display):
            if normalize_name(name):venue_aliases[normalize_name(name)].add(id)
    for artist_id,alias,key,status in db.execute('SELECT artist_id,alias_text,normalized_text,review_status FROM artist_aliases'):
        if key:artist_aliases[key].add(artist_id)
        if key and status=='confirmed':
            artist_confirmed[key].add(artist_id)
            stripped=name_for_matching(alias)
            if stripped:artist_article_keys[stripped].add(artist_id)
    artist_sql="SELECT id,original_name,display_name,kind_hint FROM artists WHERE catalog_status='active'" if db.execute('PRAGMA user_version').fetchone()[0]>=9 else 'SELECT id,original_name,display_name,kind_hint FROM artists'
    active_artist_ids=set()
    for aid,name,display,kind in db.execute(artist_sql):
        active_artist_ids.add(aid)
        artist_kind[aid]=kind
        if kind=='likely_artist' and normalize_name(name):artist_exact[normalize_name(name)].add(aid)
        for val in (name,display):
            key=normalize_name(val)
            if key:artist_aliases[key].add(aid)
            stripped=name_for_matching(val)
            if stripped and kind=='likely_artist':artist_article_keys[stripped].add(aid)
    if db.execute('PRAGMA user_version').fetchone()[0]>=9:
        for alias_index in (artist_aliases,artist_confirmed,artist_article_keys):
            for key in list(alias_index):
                alias_index[key].intersection_update(active_artist_ids)
                if not alias_index[key]:del alias_index[key]
    # Shared-website identity links are non-destructive: collapse
    # candidate artist IDs only inside the in-memory matcher.
    version=db.execute('PRAGMA user_version').fetchone()[0]
    if version>=7:
        artist_redirects=dict(db.execute('SELECT source_artist_id,canonical_artist_id FROM artist_identity_redirects'))
        def resolve_artist_id(aid):
            seen=set()
            while aid in artist_redirects and aid not in seen:
                seen.add(aid);aid=artist_redirects[aid]
            return aid
        for index in (artist_aliases,artist_exact,artist_confirmed,artist_article_keys):
            for key,ids in list(index.items()):
                index[key]={resolve_artist_id(aid) for aid in ids}
    if version>=9:
        for alias_index in (artist_aliases,artist_exact,artist_confirmed,artist_article_keys):
            for key in list(alias_index):
                alias_index[key].intersection_update(active_artist_ids)
                if not alias_index[key]:del alias_index[key]
    # Schema 5 keeps old venue rows but redirects confirmed duplicate identities.
    redirects=dict(db.execute('SELECT source_venue_id,canonical_venue_id FROM venue_redirects')) if version>=5 else {}
    def canonical(id):
        seen=set()
        while id in redirects and id not in seen:
            seen.add(id);id=redirects[id]
        return id
    for venue_id,key,status in db.execute('SELECT venue_id,normalized_text,review_status FROM venue_aliases'):
        if key:
            venue_aliases[key].add(canonical(venue_id))
            if status=='confirmed':venue_confirmed[key].add(canonical(venue_id))
    # Old canonical names should follow confirmed redirect identities too.
    for key,ids in list(venue_exact.items()):venue_exact[key]={canonical(id) for id in ids}
    for key,ids in list(venue_aliases.items()):venue_aliases[key]={canonical(id) for id in ids}
    return (venue_aliases,venue_exact,venue_confirmed),(artist_aliases,artist_exact,artist_confirmed,artist_article_keys),artist_kind


def _resolve_venue(name,index):
    aliases,exact,confirmed=index
    key=normalize_name(name)
    verified=confirmed.get(key,set())
    if len(verified)==1:return next(iter(verified)),False
    if len(verified)>1:return None,True
    exact_ids=exact.get(key,set())
    if len(exact_ids)==1:return next(iter(exact_ids)),False
    ids=aliases.get(key,set())
    return (next(iter(ids)) if len(ids)==1 else None),len(ids)>1


def _resolve_artist(name,index,kinds):
    aliases,exact,confirmed,articles=index
    key=normalize_name(name)  # case-folded, diacritic and punctuation tolerant
    # Explicit reviewer-confirmed identity wins over duplicate unverified
    # legacy catalog rows with the same advertised spelling.
    verified={i for i in confirmed.get(key,()) if kinds.get(i)=='likely_artist'}
    if len(verified)==1:return next(iter(verified)),False
    if len(verified)>1:return None,True
    direct=exact.get(key,set())
    if len(direct)==1:return next(iter(direct)),False
    ids={i for i in aliases.get(key,()) if kinds.get(i)=='likely_artist'}
    if len(ids)==1:return next(iter(ids)),False
    if len(ids)>1:return None,True
    # Optional leading "The" is safe only if it resolves to ONE canonical
    # catalog artist; multiple records must still be reviewed.
    stripped=name_for_matching(name)
    candidates={i for i in articles.get(stripped,()) if kinds.get(i)=='likely_artist'}
    return (next(iter(candidates)) if len(candidates)==1 else None),len(candidates)>1


def _potential_event_matches(db,date,venue_id,raw_venue,title,start):
    if venue_id:
        venue_ids=[venue_id]
        if db.execute('PRAGMA user_version').fetchone()[0]>=5:
            venue_ids += [r[0] for r in db.execute('SELECT source_venue_id FROM venue_redirects WHERE canonical_venue_id=?',(venue_id,))]
        marks=','.join('?' for _ in venue_ids)
        rows=db.execute(f'SELECT id,title,start_time,end_time FROM events WHERE event_date=? AND venue_id IN ({marks})',
                        (date,*venue_ids)).fetchall()
    else:
        # Do not match a previously resolved venue event to an unknown venue.
        rows=db.execute('''SELECT id,title,start_time,end_time FROM events
                           WHERE event_date=? AND venue_id IS NULL''',(date,)).fetchall()
        rows=[r for r in rows if normalize_name(db.execute('SELECT advertised_venue FROM events WHERE id=?',(r[0],)).fetchone()[0])==normalize_name(raw_venue)]
    if db.execute('PRAGMA user_version').fetchone()[0]>=5:
        absorbed={r[0] for r in db.execute('SELECT absorbed_event_id FROM event_reconciliations WHERE reversed_at_utc IS NULL')}
        rows=[r for r in rows if r[0] not in absorbed]
    return rows


def _match_decision(candidates,title,start,end):
    exact=[];suggested=[]
    norm_title=event_key(title)
    for eid,known_title,known_start,known_end in candidates:
        norm_known=event_key(known_title)
        same_time=bool(known_start and start) and known_start==start
        # Exact title, date, venue and start is sufficient. Avoid merging two
        # performances whose known end times are incompatible.
        if same_time and norm_title==norm_known and (not end or not known_end or end==known_end):
            exact.append(eid)
            continue
        if start and known_start:
            similarity=difflib.SequenceMatcher(None,name_for_matching(title),name_for_matching(known_title)).ratio()
            diff=abs((int(start[:2])*60+int(start[3:]))-(int(known_start[:2])*60+int(known_start[3:])))
            if start==known_start and similarity>=.67:
                suggested.append((eid,round(similarity*100),'same_venue_time_similar_title'))
            elif diff<=60 and norm_title==norm_known:
                suggested.append((eid,85,'same_venue_title_time_conflict'))
    return (exact[0] if len(exact)==1 else None),suggested, len(exact)>1


def _atomic_json(path,payload):
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists():return
    fd,tmp=tempfile.mkstemp(prefix='.tmp_',suffix='.json',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8',newline='\n') as h:
            json.dump(payload,h,indent=2,ensure_ascii=False);h.write('\n');h.flush();os.fsync(h.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def _db_event(db,obs,venue_id,artist_index,artist_kinds,now):
    event_id=str(uuid.uuid4())
    tags=obs.get('tags') or []
    typ=tags if tags else ['ordinary']
    db.execute('''INSERT INTO events(id,title,event_date,venue_id,advertised_venue,start_time,end_time,
        event_type_json,description,research_status,created_at_utc,event_url,artwork_url,
        image_preference,revision,updated_at_utc) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
        (event_id,obs['source_title'][:300],obs['date'],venue_id,obs['source_venue_name'][:200],
         obs.get('start_time'),obs.get('end_time'),json.dumps(typ),obs.get('description'),
         'unreviewed',now,url(obs.get('event_url')),url(obs.get('image_url')),'auto',0,now))
    problems=[]
    for pos,act in enumerate((obs.get('advertised_acts') or [])[:24],1):
        name=(act.get('name') or '').strip()[:200]
        if not name:continue
        # Human-confirmed descriptive phrases are not participating acts.
        # Only exact normalized labels are suppressed, never fuzzy similarities.
        if db.execute('PRAGMA user_version').fetchone()[0]>=11:
            from .performer_triage import is_non_performer
            if is_non_performer(db,name):continue
        artist_id,ambiguous=_resolve_artist(name,artist_index,artist_kinds)
        if ambiguous:problems.append('ambiguous_artist:'+name)
        # Exact name should only turn into title links when unambiguous spans exist.
        title=obs['source_title'];spans=list(re.finditer(r'(?<!\w)'+re.escape(name)+r'(?!\w)',title,re.I))
        span=spans[0].span() if len(spans)==1 else (None,None)
        db.execute('''INSERT INTO event_acts(id,event_id,position,advertised_name,artist_id,
                     link_override,title_start,title_end,featured_image) VALUES(?,?,?,?,?,?,?,?,?)''',
                   (str(uuid.uuid4()),event_id,pos,name,artist_id,'',*span,0))
    return event_id,problems


def _link_observation(db,source_run_id,source_key,obs,venue_index,artist_index,artist_kinds,workspace_id,now,*,place_suffixes=None):
    data=json.dumps(obs,sort_keys=True,ensure_ascii=False,separators=(',',':'))
    obs_id=str(uuid.uuid5(NAMESPACE,source_key+'\n'+obs['source_event_id']+'\n'+hashlib.sha256(data.encode()).hexdigest()))
    db.execute('''INSERT OR IGNORE INTO observations(id,source_key,source_record_key,payload_json,observed_at_utc)
                  VALUES(?,?,?,?,?)''',(obs_id,source_key,obs['source_event_id'],data,now))
    db.execute('INSERT OR IGNORE INTO source_run_observations(source_run_id,observation_id) VALUES(?,?)',(source_run_id,obs_id))
    resolved=db.execute('SELECT event_id FROM observation_resolutions WHERE observation_id=?',(obs_id,)).fetchone()
    if resolved:
        eid=resolved[0]
        if eid:db.execute('INSERT OR IGNORE INTO workspace_events(workspace_id,event_id,created_at_utc) VALUES(?,?,?)',(workspace_id,eid,now))
        return 'existing_observation',eid,[]
    venue_id,ambiguous_venue=_resolve_venue(obs['source_venue_name'],venue_index)
    problems=[]
    if not venue_id:problems.append('ambiguous_venue' if ambiguous_venue else 'unmatched_venue')
    if obs.get('start_time') is None:problems.append('unknown_start_time')
    # Ordinary 12-hour time inference is informational; contradictory daytime
    # descriptions or other explicit high-risk warnings require a review.
    problems.extend(w for w in obs.get('warnings',[]) if w in ('daypart_conflict_needs_review','suspicious_overnight_time'))
    candidates=_potential_event_matches(db,obs['date'],venue_id,obs['source_venue_name'],obs['source_title'],obs.get('start_time'))
    matched,suggestions,multiple=_match_decision(candidates,obs['source_title'],obs.get('start_time'),obs.get('end_time'))
    if multiple:problems.append('multiple_exact_event_candidates')
    if matched:
        event_id=matched; outcome='linked_to_existing'
    else:
        event_id,art_problems=_db_event(db,obs,venue_id,artist_index,artist_kinds,now)
        problems.extend(art_problems);outcome='new_event'
        # Suspected venue aliases may refer to identical shows. Suggest, never
        # auto-merge across distinct canonical venue identities.
        if obs.get('start_time'):
            current={'id':event_id,'event_date':obs['date'],'title':obs['source_title'],
                     'advertised_venue':obs['source_venue_name'],'venue_id':venue_id,
                     'start_time':obs['start_time'],'end_time':obs.get('end_time')}
            redirects=dict(db.execute('SELECT source_venue_id,canonical_venue_id FROM venue_redirects')) if db.execute('PRAGMA user_version').fetchone()[0]>=5 else {}
            absorbed={r[0] for r in db.execute('SELECT absorbed_event_id FROM event_reconciliations WHERE reversed_at_utc IS NULL')} if db.execute('PRAGMA user_version').fetchone()[0]>=5 else set()
            for other in db.execute('''SELECT id,event_date,title,advertised_venue,venue_id,start_time,end_time
                    FROM events WHERE event_date=? AND start_time IS NOT NULL AND id<>?''',
                    (obs['date'],event_id)).fetchall():
                cand=dict(zip(('id','event_date','title','advertised_venue','venue_id','start_time','end_time'),other))
                if cand['id'] in absorbed:continue
                if db.execute("SELECT 1 FROM workspace_events WHERE workspace_id=? AND event_id=? AND review_state='excluded'",(workspace_id,cand['id'])).fetchone():continue
                seen=set()
                while cand['venue_id'] in redirects and cand['venue_id'] not in seen:
                    seen.add(cand['venue_id']);cand['venue_id']=redirects[cand['venue_id']]
                proposed=candidate_pair(current,cand,place_suffixes=place_suffixes)
                if proposed and cand['id'] not in {i for i,_,_ in suggestions}:
                    suggestions.append((cand['id'],*proposed))
        for other,score,reason in suggestions:
            left,right=sorted([event_id,other])
            db.execute('''INSERT OR IGNORE INTO event_match_suggestions
               (left_event_id,right_event_id,reason,score,created_at_utc) VALUES(?,?,?,?,?)''',
               (left,right,reason,score,now))
        if suggestions:problems.append('possible_duplicate_event')
    db.execute('INSERT OR IGNORE INTO event_observations(event_id,observation_id) VALUES(?,?)',(event_id,obs_id))
    db.execute('''INSERT INTO observation_resolutions(observation_id,event_id,venue_id,disposition,warnings_json,matched_at_utc)
       VALUES(?,?,?,?,?,?)''',(obs_id,event_id,venue_id,'needs_review' if problems else 'linked',json.dumps(problems+obs.get('warnings',[])),now))
    db.execute('INSERT OR IGNORE INTO workspace_events(workspace_id,event_id,created_at_utc) VALUES(?,?,?)',(workspace_id,event_id,now))
    if problems:
        db.execute("UPDATE workspace_events SET review_state='needs_review' WHERE workspace_id=? AND event_id=? AND review_state='imported'",(workspace_id,event_id))
    return outcome,event_id,problems


def _validate_envelope(env,start,end):
    if not isinstance(env,dict) or env.get('schema_version')!='1.0':raise ValueError('Unsupported event JSON schema (expected 1.0)')
    rng=env.get('requested_range') or {}
    if rng.get('start_date')!=start or rng.get('end_date')!=end or rng.get('end_inclusive') is not True:
        raise ValueError('JSON range differs from the requested import range')
    if env.get('status')!='success' or not isinstance(env.get('observations'),list):raise ValueError('JSON source did not report successful observations')
    if len(env['observations'])>25000:raise ValueError('Unreasonably large source result')
    for i,ob in enumerate(env['observations']):
        if not isinstance(ob,dict):raise ValueError(f'Invalid observation {i}')
        if not all(ob.get(k) for k in ('source_event_id','source_title','source_venue_name','date','raw_text')):
            raise ValueError(f'Observation {i} missing required traceability')
        day=dt.date.fromisoformat(ob['date'])
        if not dt.date.fromisoformat(start)<=day<=dt.date.fromisoformat(end):raise ValueError(f'Observation {i} outside range')
        if len(ob['source_title'])>300 or len(ob['source_venue_name'])>200:raise ValueError(f'Observation {i} has oversized title or venue')
        if len(ob.get('advertised_acts',[]))>24:raise ValueError(f'Observation {i} has too many acts')
    return env


def _source_inputs(db,batch,extra_file=None):
    items=latest_batch_sources(db,batch)
    if extra_file:
        file=Path(extra_file).resolve()
        if not file.is_file() or file.stat().st_size>4*1024*1024:raise ValueError('Extra source must be an existing text file <=4 MB')
        raw=file.read_bytes()
        items.append((f'manual:{file.name}',hashlib.sha256(raw).hexdigest(),raw))
    return items


def phase2b_import(root,start_date=None,end_date=None,extra_file=None):
    root=Path(root).resolve();dbpath=root/'instance'/'db'/'hendomusic.sqlite3'
    settings=configuration.load(root);zone=settings['timezone']
    if not dbpath.is_file():raise FileNotFoundError('Phase 1 database missing')
    stamp=_stamp();backupdir=root/'instance'/'backups';reportdir=root/'instance'/'reports'
    with storage.open_database(dbpath) as db:
        storage.integrity_check(db)
        current=db.execute('PRAGMA user_version').fetchone()[0]
        if current not in (3,4,5,6,7,8,9,10,11,12,13):raise RuntimeError(f'Phase 2B requires schema 3 or 4; found {current}')
        batch=db.execute('SELECT id FROM import_batches ORDER BY id DESC LIMIT 1').fetchone()
        if not batch:raise RuntimeError('No Phase 1 staged source files')
        batch_id=batch[0]
        if start_date is None or end_date is None:
            if start_date is not None or end_date is not None:raise ValueError('Supply both start and end dates')
            start_date,end_date=read_week_config(root,db,batch_id)
        first=dt.date.fromisoformat(start_date);last=dt.date.fromisoformat(end_date)
        if last<first or (last-first).days>35:raise ValueError('Date range must be chronological, up to 36 inclusive days')
        inputs=_source_inputs(db,batch_id,extra_file)
        if not inputs:raise RuntimeError('No tomerge/*.txt files staged. Re-run Phase 1 on a source folder containing the weekly text files.')
        # Parse all sources and validate before opening a write transaction.
        parsed=[]
        for key,sha,raw in inputs:
            env,issues,skipped=envelope_from_text(raw,key,start_date,end_date,zone)
            _validate_envelope(env,start_date,end_date)
            parsed.append((key,sha,env,issues,skipped))
        backupdir.mkdir(parents=True,exist_ok=True)
        before=backupdir/f'hendomusic_before_event_import_{stamp}.sqlite3'
        storage.backup_database(db,before)
        applied=migrate(db)
        venues,artists,kinds=_indexes(db)
        with db:
            db.execute('''INSERT OR IGNORE INTO workspaces(start_date,end_date,timezone,created_at_utc)
               VALUES(?,?,?,?)''',(start_date,end_date,zone,storage.utc_now()))
            workspace_id=db.execute('''SELECT id FROM workspaces WHERE start_date=? AND end_date=? AND timezone=?''',
                                    (start_date,end_date,zone)).fetchone()[0]
        stats=Counter();source_summary=[]
        for key,sha,env,issues,skipped in parsed:
            found=db.execute('''SELECT id FROM source_runs WHERE workspace_id=? AND source_key=? AND content_sha256=? AND parser_version=?''',
                             (workspace_id,key,sha,PARSER_VERSION)).fetchone()
            if found:
                stats['already_imported_sources']+=1
                source_summary.append({'source':key,'status':'already_imported','observations':len(env['observations']),'issues':len(issues)})
                continue
            envelope_path=root/'instance'/'imports'/f'{workspace_id}_{hashlib.sha256((key+sha+PARSER_VERSION).encode()).hexdigest()[:24]}.json'
            _atomic_json(envelope_path,env)
            counters=Counter();now=storage.utc_now()
            with db:
                run_id=db.execute('''INSERT INTO source_runs(workspace_id,source_key,content_sha256,
                  parser_version,status,total_observations,total_issues,imported_at_utc,envelope_path)
                  VALUES(?,?,?,?,?,?,?,?,?)''',(workspace_id,key,sha,PARSER_VERSION,'success',len(env['observations']),len(issues),now,str(envelope_path))).lastrowid
                for issue in issues:
                    db.execute('INSERT INTO import_issues(source_run_id,line_number,raw_text,reason) VALUES(?,?,?,?)',
                               (run_id,issue['line_number'],issue['raw_text'],issue['reason']))
                for obs in env['observations']:
                    result,_,problems=_link_observation(db,run_id,key,obs,venues,artists,kinds,workspace_id,now,place_suffixes=settings['venue_place_suffixes'])
                    counters[result]+=1
                    counters['flagged_observations']+=bool(problems)
                stats.update(counters)
                stats['new_sources']+=1
                stats['parser_issues']+=len(issues)
                stats['out_of_range_lines']+=skipped
            source_summary.append({'source':key,'status':'imported','observations':len(env['observations']),
                                   'issues':len(issues),'out_of_range_lines':skipped,'counts':dict(counters)})
        after=backupdir/f'hendomusic_after_event_import_{stamp}.sqlite3'
        storage.integrity_check(db)
        storage.backup_database(db,after)
        counts={name:db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0] for name in
                ('workspaces','source_runs','events','event_acts','observations','event_observations','import_issues','event_match_suggestions')}
        by_review=dict(db.execute('SELECT review_state,COUNT(*) FROM workspace_events WHERE workspace_id=? GROUP BY review_state',(workspace_id,)).fetchall())
        result={'phase':'phase2b_legacy_event_import','schema_version':db.execute('PRAGMA user_version').fetchone()[0],'imported_at_utc':storage.utc_now(),
                'project_root':str(root),'database_path':str(dbpath),'source_import_batch':batch_id,
                'requested_range':{'start_date':start_date,'end_date':end_date},'workspace_id':workspace_id,
                'migration_applied':applied,'summary':dict(stats),'sources':source_summary,
                'database_counts':counts,'workspace_review_states':by_review,'integrity':'ok',
                'pre_import_backup':str(before),'post_import_backup':str(after),
                'scope':'Legacy event import, source observations and suggestions only; no scraper execution, identity merges, event publication or edits to legacy files.'}
    reportdir.mkdir(parents=True,exist_ok=True)
    report=reportdir/f'phase2b_import_{stamp}.json'
    report.write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    result['report_path']=str(report)
    return result


def review_event_match(db,suggestion_id,decision,actor='local_user'):
    if decision not in ('same','different','deferred','pending'):raise ValueError('Invalid decision')
    with db:
        row=db.execute('SELECT status FROM event_match_suggestions WHERE id=?',(suggestion_id,)).fetchone()
        if not row:raise ValueError('Match suggestion not found')
        old=row[0]
        if old!=decision:
            db.execute('UPDATE event_match_suggestions SET status=?,reviewed_at_utc=? WHERE id=?',
                       (decision,storage.utc_now() if decision!='pending' else None,suggestion_id))
            db.execute('INSERT INTO event_match_actions(suggestion_id,old_status,new_status,actor,changed_at_utc) VALUES(?,?,?,?,?)',
                       (suggestion_id,old,decision,actor,storage.utc_now()))
    return {'id':suggestion_id,'status':decision,'merged':False}
