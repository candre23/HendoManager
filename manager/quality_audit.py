"""Workspace quality rescanning (read-only by default).

Existing event titles, acts, links, artwork, and manually reviewed decisions
are never replaced. Optional --record-suggestions adds review proposals only.
"""
from __future__ import annotations
import csv
import datetime as dt
import json
import re
from collections import Counter,defaultdict
from pathlib import Path
from . import storage, configuration
from .quality_match import candidate_pair

WEEKDAY_RE=re.compile(r'^(?:mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs(?:day)?)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\s+(?:jan\w*|feb\w*|mar\w*|apr\w*|may|jun\w*|jul\w*|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*)\s+\d{1,2}(?:st|nd|rd|th)?$',re.I)
KNOWN_JUNK=re.compile(r'(?:^trivia\s+night\s*!?$|\bthemed\s+karaoke\s*!?$|^nfl\s+sundays?\s*!?$|^holiday\s+wine\s+dinner\s*!?$|\bipa\b.{0,85}\brelease\b)',re.I)
DAYTIME=re.compile(r'\b(?:brunch|breakfast|music at the market|tailgate market|farmers? market)\b',re.I)

def _stamp():return dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')

def _workspace(db,workspace_id=None):
    row=db.execute('''SELECT id,start_date,end_date FROM workspaces
             WHERE (? IS NULL OR id=?) ORDER BY id DESC LIMIT 1''',(workspace_id,workspace_id)).fetchone()
    if not row:raise ValueError('No matching workspace')
    return {'id':row[0],'start_date':row[1],'end_date':row[2]}

def _events(db,workspace_id):
    rows=db.execute('''SELECT e.id,e.title,e.event_date,e.advertised_venue,e.venue_id,
      e.start_time,e.end_time,we.review_state,e.revision,
      (SELECT GROUP_CONCAT(DISTINCT o.source_key) FROM observations o
          JOIN event_observations eo ON eo.observation_id=o.id WHERE eo.event_id=e.id)
      FROM workspace_events we JOIN events e ON e.id=we.event_id
      WHERE we.workspace_id=? ORDER BY e.event_date,e.start_time,e.title,e.id''',(workspace_id,)).fetchall()
    fields=('id','title','event_date','advertised_venue','venue_id','start_time','end_time','review_state','revision','sources')
    absorbed={r[0] for r in db.execute('SELECT absorbed_event_id FROM event_reconciliations WHERE reversed_at_utc IS NULL')} if db.execute('PRAGMA user_version').fetchone()[0]>=5 else set()
    events=[dict(zip(fields,r)) for r in rows if r[0] not in absorbed]
    if db.execute('PRAGMA user_version').fetchone()[0]>=5:
        redirects=dict(db.execute('SELECT source_venue_id,canonical_venue_id FROM venue_redirects'))
        for event in events:
            vid=event['venue_id'];seen=set()
            while vid in redirects and vid not in seen:
                seen.add(vid);vid=redirects[vid]
            event['venue_id']=vid
    return events

def assess_existing(events,*,place_suffixes=None):
    warnings=[];by_slot=defaultdict(list)
    for event in events:
        title=(event['title'] or '').strip();eid=event['id'];rs=[]
        if WEEKDAY_RE.match(title):rs.append('calendar_heading_not_performance')
        if KNOWN_JUNK.search(title):rs.append('likely_non_music_event')
        # Only flag unambiguously contradictory time-of-day descriptions.
        if event['start_time'] and DAYTIME.search(title) and int(event['start_time'][:2])>=21:
            rs.append('daytime_listing_at_night')
        if event['start_time'] and event['review_state']!='excluded':
            by_slot[event['event_date']].append(event)
        for reason in rs:
            warnings.append({'event_id':eid,'title':title,'date':event['event_date'],
                             'venue':event['advertised_venue'],'reason':reason,
                             'current_review_state':event['review_state']})
    pairs=[]
    for group in by_slot.values():
        for i,a in enumerate(group):
            for b in group[i+1:]:
                proposed=candidate_pair(a,b,place_suffixes=place_suffixes)
                if not proposed:continue
                # Source labels may differ but a same-source duplicate can matter too.
                score,reason=proposed
                pairs.append({'left_event_id':min(a['id'],b['id']),
                              'right_event_id':max(a['id'],b['id']),
                              'date':a['event_date'],'time':a['start_time'],
                              'left_title':a['title'],'right_title':b['title'],
                              'left_venue':a['advertised_venue'],'right_venue':b['advertised_venue'],
                              'left_sources':a['sources'],'right_sources':b['sources'],
                              'score':score,'reason':reason})
    pairs.sort(key=lambda p:(-p['score'],p['date'],p['time'],p['left_title']))
    return warnings,pairs

def quality_scan(root,workspace_id=None,record_suggestions=False):
    root=Path(root).resolve();path=root/'instance'/'db'/'hendomusic.sqlite3'
    if not path.is_file():raise FileNotFoundError(path)
    stamp=_stamp();report_dir=root/'instance'/'reports';report_dir.mkdir(parents=True,exist_ok=True)
    with storage.open_database(path) as db:
        if db.execute('PRAGMA user_version').fetchone()[0] not in (4,5,6,7,8,9,10,11,12,13):
            raise RuntimeError('Quality scan requires existing schema version 4')
        storage.integrity_check(db)
        workspace=_workspace(db,workspace_id)
        events=_events(db,workspace['id'])
        findings,pairs=assess_existing(events,place_suffixes=configuration.load(root)['venue_place_suffixes'])
        counts=Counter(e['review_state'] for e in events)
        report={'phase':'phase2d_quality_scan','generated_at_utc':storage.utc_now(),
                'workspace':workspace,'event_count':len(events),
                'review_state_counts':dict(counts),'suspect_events':findings,
                'possible_duplicate_pairs':pairs,'disclaimer':(
                'Suggestions are not confirmed duplicate events. A human must approve identity decisions. '
                'Previously published, confirmed, excluded, or manually edited records are never changed by this scan.'),
                'database_integrity':'ok','suggestions_recorded':0,'events_flagged':0}
        if record_suggestions:
            backups=root/'instance'/'backups';backups.mkdir(parents=True,exist_ok=True)
            before=backups/f'hendomusic_quality_before_{stamp}.sqlite3'
            storage.backup_database(db,before)
            now=storage.utc_now()
            with db:
                prior_status=Counter()
                for pair in pairs:
                    row=db.execute('''INSERT OR IGNORE INTO event_match_suggestions
                         (left_event_id,right_event_id,reason,score,created_at_utc)
                         VALUES(?,?,?,?,?)''',(pair['left_event_id'],pair['right_event_id'],pair['reason'],pair['score'],now))
                    if row.rowcount>0:
                        report['suggestions_recorded']+=1
                    else:
                        existing=db.execute('''SELECT status FROM event_match_suggestions
                            WHERE left_event_id=? AND right_event_id=?''',
                            (pair['left_event_id'],pair['right_event_id'])).fetchone()
                        if existing:prior_status[existing[0]]+=1
                report['candidate_review_status']={
                    'new_pending':report['suggestions_recorded'],
                    'existing_pending':prior_status['pending'],
                    'previously_merged':prior_status['same'],
                    'previously_rejected':prior_status['different'],
                    'deferred':prior_status['deferred'],
                }
                report['pending_candidate_pairs']=report['suggestions_recorded']+prior_status['pending']
                report['pending_workspace_pairs']=db.execute('''SELECT COUNT(*)
                    FROM event_match_suggestions m
                    JOIN workspace_events a ON a.event_id=m.left_event_id AND a.workspace_id=?
                    JOIN workspace_events b ON b.event_id=m.right_event_id AND b.workspace_id=?
                    WHERE m.status='pending' AND a.review_state!='excluded' AND b.review_state!='excluded' ''',
                    (workspace['id'],workspace['id'])).fetchone()[0]
                for item in findings:
                    row=db.execute('''UPDATE workspace_events SET review_state='needs_review'
                       WHERE workspace_id=? AND event_id=? AND review_state='imported' ''',
                       (workspace['id'],item['event_id']))
                    report['events_flagged']+=int(row.rowcount>0)
            storage.integrity_check(db)
            after=backups/f'hendomusic_quality_after_{stamp}.sqlite3'
            storage.backup_database(db,after)
            report.update({'backup_before':str(before),'backup_after':str(after)})
    filename=f'phase2d_quality_workspace_{workspace["id"]}_{stamp}.json'
    report_path=report_dir/filename
    report_path.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    csv_path=report_dir/f'phase2d_duplicates_workspace_{workspace["id"]}_{stamp}.csv'
    fields=('date','time','left_title','right_title','left_venue','right_venue','score','reason','left_event_id','right_event_id','left_sources','right_sources')
    with csv_path.open('w',encoding='utf-8-sig',newline='') as output:
        writer=csv.DictWriter(output,fieldnames=fields,extrasaction='ignore');writer.writeheader();writer.writerows(pairs)
    report['report_path']=str(report_path);report['duplicates_csv_path']=str(csv_path)
    return report


def latest_quality_report(root,workspace=None):
    base=Path(root)/'instance'/'reports'
    if not base.exists():return None
    pat=f'phase2d_quality_workspace_{workspace}_*.json' if workspace else 'phase2d_quality_workspace_*.json'
    names=sorted(base.glob(pat),reverse=True)
    for path in names:
        try:
            if path.stat().st_size<5_000_000:return json.loads(path.read_text(encoding='utf8'))
        except (OSError,ValueError):pass
    return None
