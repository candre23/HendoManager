"""Read-only export of source observations for manual review.

Original source files and canonical event records are not modified.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import re
import sqlite3
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

VERSION = '1.0'


def json_value(text, default):
    if text in (None, ''):
        return default
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return default


def dict_rows(conn, sql, params=()):
    return [dict(row) for row in conn.execute(sql, params)]


def get_workspace(conn, workspace_id=None):
    if workspace_id is None:
        result = conn.execute('SELECT id,start_date,end_date,timezone FROM workspaces ORDER BY id DESC LIMIT 1').fetchone()
    else:
        result = conn.execute('SELECT id,start_date,end_date,timezone FROM workspaces WHERE id=?', (workspace_id,)).fetchone()
    if result is None:
        raise ValueError('No matching workspace with imported events was found.')
    return dict(result)


def to_csv(rows, fields):
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=fields, extrasaction='ignore', lineterminator='\n')
    writer.writeheader()
    for row in rows:
        # Avoid spreadsheet formula injection while preserving full unmodified
        # imported text in the JSON files.
        safe = {}
        for field in fields:
            value = row.get(field, '')
            if value is None:
                value = ''
            if isinstance(value, (list, dict)):
                value = json.dumps(value, ensure_ascii=False)
            if isinstance(value, str) and re.match(r'^\s*[=+@\-\t\r]', value):
                value = "'" + value
            safe[field] = value
        writer.writerow(safe)
    return stream.getvalue()


def export_data(db, workspace_id=None, import_date_utc=None):
    if db.execute('PRAGMA user_version').fetchone()[0] not in (4,5,6,7,8,9,10,11,12,13):
        raise RuntimeError('Expected Phase 2C database schema 4; no changes have been made.')
    workspace = get_workspace(db, workspace_id)
    wid = workspace['id']
    runs = dict_rows(db, '''SELECT id,workspace_id,source_key,parser_version,status,total_observations,
                       total_issues,imported_at_utc FROM source_runs WHERE workspace_id=? ORDER BY id''', (wid,))
    if import_date_utc:
        dt.date.fromisoformat(import_date_utc)
        runs = [r for r in runs if str(r['imported_at_utc']).startswith(import_date_utc)]
    if not runs:
        raise ValueError('No source imports match this workspace and optional UTC import-date filter.')

    run_ids = [r['id'] for r in runs]
    placeholders = ','.join('?' for _ in run_ids)
    raw_rows = dict_rows(db, f'''SELECT sro.source_run_id, o.id AS observation_id,
             o.source_key, o.source_record_key, o.payload_json,
             r.event_id, r.venue_id, r.disposition, r.warnings_json
             FROM source_run_observations sro
             JOIN observations o ON o.id=sro.observation_id
             LEFT JOIN observation_resolutions r ON r.observation_id=o.id
             WHERE sro.source_run_id IN ({placeholders})
             ORDER BY sro.source_run_id,o.id''', run_ids)
    runs_by_id = {r['id']: r for r in runs}
    obs_by_id = {}
    for row in raw_rows:
        key = row['observation_id']
        if key not in obs_by_id:
            obs_by_id[key] = {
                'observation_id': key,
                'event_id': row['event_id'],
                'source_key': row['source_key'],
                'source_record_key': row['source_record_key'],
                'disposition': row['disposition'],
                'resolution_warnings': json_value(row['warnings_json'], []),
                'original': json_value(row['payload_json'], {}),
                'run_ids': [],
            }
        obs_by_id[key]['run_ids'].append(row['source_run_id'])
    observations = sorted(obs_by_id.values(), key=lambda x: (
        str(x['original'].get('date', '')),
        str(x['source_key']),
        str(x['original'].get('source_venue_name', '')),
        str(x['original'].get('source_title', '')),
        x['observation_id']))
    event_ids = sorted({o['event_id'] for o in observations if o['event_id']})
    event_by_id = {}
    if event_ids:
        for start in range(0, len(event_ids), 300):
            ids = event_ids[start:start+300]
            placeholders2 = ','.join('?' for _ in ids)
            rows = dict_rows(db, f'''SELECT e.*, we.review_state, v.source_name AS canonical_venue,
                    v.display_name AS venue_display_name, v.town AS venue_town,
                    v.website_url AS venue_website, v.image_url AS venue_image
                    FROM events e
                    LEFT JOIN workspace_events we ON we.event_id=e.id AND we.workspace_id=?
                    LEFT JOIN venues v ON v.id=e.venue_id
                    WHERE e.id IN ({placeholders2})''', (wid, *ids))
            for row in rows:
                row['event_types'] = json_value(row.pop('event_type_json'), [])
                row['acts'] = []
                row['observations'] = []
                row['sources'] = []
                row['warnings'] = []
                row['created_during_selected_run'] = False
                event_by_id[row['id']] = row
            acts = dict_rows(db, f'''SELECT ea.event_id,ea.position,ea.advertised_name,ea.artist_id,
                     ea.link_override,ea.title_start,ea.title_end,ea.featured_image,
                     a.original_name AS matched_artist_name,a.display_name AS artist_display_name,
                     a.website_url AS artist_website,a.image_url AS artist_image,
                     a.style_text AS artist_style, a.kind_hint AS artist_kind
                     FROM event_acts ea LEFT JOIN artists a ON a.id=ea.artist_id
                     WHERE ea.event_id IN ({placeholders2}) ORDER BY ea.event_id, ea.position''', ids)
            for act in acts:
                event_by_id[act['event_id']]['acts'].append(act)
    for obs in observations:
        event_id = obs['event_id']
        if event_id in event_by_id:
            event = event_by_id[event_id]
            event['observations'].append(obs)
            event['sources'] = sorted(set(event['sources']) | {obs['source_key']})
            event['warnings'] = sorted(set(event['warnings']) | set(str(x) for x in obs['resolution_warnings']))
            if any(event.get('created_at_utc') == runs_by_id[rid]['imported_at_utc'] for rid in obs['run_ids']):
                event['created_during_selected_run'] = True
    events = sorted(event_by_id.values(), key=lambda x: (
        x['event_date'] or '', x['start_time'] or '', x['advertised_venue'] or '', x['title'] or '', x['id']))
    issues = dict_rows(db, f'''SELECT sr.source_key,i.line_number,i.raw_text,i.reason,
              i.source_run_id FROM import_issues i JOIN source_runs sr ON sr.id=i.source_run_id
              WHERE i.source_run_id IN ({placeholders}) ORDER BY sr.source_key,i.line_number''', run_ids)
    suggestions = []
    if event_ids:
        for offset in range(0, len(event_ids), 300):
            ids = event_ids[offset:offset + 300]
            query_part = ','.join('?' for _ in ids)
            suggestions.extend(dict_rows(db, f'''SELECT m.id,m.left_event_id,m.right_event_id,
              m.reason,m.score,m.status, a.title AS left_title,b.title AS right_title
              FROM event_match_suggestions m JOIN events a ON a.id=m.left_event_id
              JOIN events b ON b.id=m.right_event_id
              WHERE m.left_event_id IN ({query_part}) OR m.right_event_id IN ({query_part})
              ORDER BY m.score DESC''', (*ids, *ids)))
        suggestions = list({m['id']:m for m in suggestions}.values())
        suggestions.sort(key=lambda m:(-m['score'],m['id']))

    warnings = Counter(code for obs in observations for code in obs['resolution_warnings'])
    status = Counter(e['review_state'] or 'not_in_workspace' for e in events)
    by_plugin = Counter(obs['source_key'] for obs in observations)
    summary = {
        'tool': 'HendoMusic Manager review export',
        'tool_version': VERSION,
        'workspace': workspace,
        'import_date_utc_filter': import_date_utc,
        'scope': 'All observations from the selected workspace source runs; unique linked event records are included, even if an event existed before this run.',
        'source_runs': len(runs),
        'source_runs_detail': runs,
        'unique_observations': len(observations),
        'unique_events': len(events),
        'events_created_during_selected_run': sum(bool(e['created_during_selected_run']) for e in events),
        'preexisting_events_linked': sum(not e['created_during_selected_run'] for e in events),
        'review_states': dict(status),
        'observations_by_source': dict(sorted(by_plugin.items())),
        'warning_counts': dict(warnings.most_common()),
        'parser_issues': len(issues),
        'duplicate_suggestions': len(suggestions),
        'important_note': 'A source run with zero observations can be successful but may require scraper-health verification. No records were modified by this export.',
    }
    return {'summary':summary, 'events':events, 'observations':observations,
            'issues':issues, 'suggestions':suggestions}


def _one_line(value, max_len=350):
    return ' '.join(str(value or '').split())[:max_len]


def make_report(data):
    summary = data['summary']
    lines = ['# HendoMusic Manager: Scraper Output Review', '',
             f"Workspace: {summary['workspace']['start_date']} to {summary['workspace']['end_date']} (#{summary['workspace']['id']})",
             f"Unique events: {summary['unique_events']} | Observations: {summary['unique_observations']} | Parser issues: {summary['parser_issues']}",
             '', '## Review-flagged events', '']
    flagged = [e for e in data['events'] if e.get('review_state') == 'needs_review']
    if not flagged:
        lines.append('(None flagged)')
    for e in flagged:
        lines.append(f"- {e['event_date']} {e['start_time'] or '?'} | {_one_line(e['advertised_venue'])} | {_one_line(e['title'])}")
        lines.append(f"  Sources: {', '.join(e['sources'])}; Warnings: {', '.join(e['warnings']) or 'none'}")
        for obs in e['observations']:
            lines.append(f"  Raw [{obs['source_key']}]: {_one_line(obs['original'].get('raw_text'), 1200)}")
    lines += ['', '## Parser issues', '']
    for issue in data['issues']:
        lines.append(f"- {issue['source_key']} line {issue['line_number']}: {_one_line(issue['raw_text'], 1200)} ({issue['reason']})")
    if not data['issues']:
        lines.append('(None)')
    lines += ['', '## Every imported observation, grouped by source', '']
    by_source = defaultdict(list)
    for ob in data['observations']:
        by_source[ob['source_key']].append(ob)
    for source, observations in sorted(by_source.items()):
        lines += [f"### {source} ({len(observations)} observations)", '']
        for obs in observations:
            raw=obs['original']; eid=obs['event_id']
            lines.append(f"{raw.get('date','?')} {raw.get('start_time') or '?'}-{raw.get('end_time') or '?'} | {_one_line(raw.get('source_venue_name'))} | {_one_line(raw.get('source_title'))}")
            if eid:
                lines.append(f"  Event: {eid} | {obs['disposition']} | warnings: {', '.join(str(w) for w in obs['resolution_warnings']) or 'none'}")
            if raw.get('raw_text'):
                lines.append('  Original: '+_one_line(raw['raw_text'],1000))
        lines.append('')
    empty_sources = [r for r in summary['source_runs_detail'] if r['source_key'] not in by_source]
    if empty_sources:
        lines += ['## Sources with zero observations', '']
        for r in empty_sources:
            lines.append(f"- {r['source_key']}: status {r['status']}, issues {r['total_issues']}")
    lines += ['', 'Event names and source text above are unedited except for whitespace and length used in this reading copy.',
             'Full unmodified source data are retained in Observations.json and Events.json.', '']
    return '\n'.join(lines)


def build_package(data):
    events_flat = []
    for e in data['events']:
        acts = e['acts']
        events_flat.append({
            'event_id':e['id'], 'date':e['event_date'], 'start':e['start_time'], 'end':e['end_time'],
            'venue':e['advertised_venue'], 'canonical_venue':e['canonical_venue'], 'town':e['venue_town'],
            'title':e['title'], 'types':'; '.join(e['event_types']),
            'acts':'; '.join(a['advertised_name'] for a in acts),
            'artist_links':'; '.join(f"{a['advertised_name']}: {a.get('link_override') or a.get('artist_website') or ''}" for a in acts),
            'source_keys':'; '.join(e['sources']), 'observation_count':len(e['observations']),
            'review_state':e['review_state'], 'warnings':'; '.join(e['warnings']),
            'created_during_selected_run':e['created_during_selected_run'],
            'event_link':e['event_url'], 'event_artwork':e['artwork_url'],
            'venue_image':e['venue_image'], 'image_preference':e['image_preference'],
            'description':e['description'] or '',
            'source_raw_text': ' || '.join(o['original'].get('raw_text', '') for o in e['observations']),
        })
    observations_flat = []
    for o in data['observations']:
        src=o['original']
        observations_flat.append({
            'source_key':o['source_key'], 'event_id':o['event_id'], 'observation_id':o['observation_id'],
            'date':src.get('date'), 'start':src.get('start_time'), 'end':src.get('end_time'),
            'venue':src.get('source_venue_name'), 'title':src.get('source_title'),
            'acts':'; '.join(a.get('name','') for a in src.get('advertised_acts',[]) if isinstance(a,dict)),
            'tags':'; '.join(src.get('tags',[]) or []),
            'raw_text':src.get('raw_text'), 'time_text':src.get('time_text'),
            'description':src.get('description'),
            'warnings':'; '.join(str(w) for w in o['resolution_warnings']),
            'source_url':src.get('source_url') or src.get('event_url') or '',
            'disposition':o['disposition'], 'runs':'; '.join(map(str,o['run_ids'])),
        })
    fields_events=['event_id','date','start','end','venue','canonical_venue','town','title','types','acts',
                   'artist_links','source_keys','observation_count','review_state','warnings','created_during_selected_run',
                   'event_link','event_artwork','venue_image','image_preference','description','source_raw_text']
    fields_obs=['source_key','event_id','observation_id','date','start','end','venue','title','acts','tags',
                'raw_text','time_text','description','warnings','source_url','disposition','runs']
    flagged_flat=[e for e in events_flat if e['review_state']=='needs_review']
    issues_csv=to_csv(data['issues'],['source_key','line_number','raw_text','reason','source_run_id'])
    suggestions_csv=to_csv(data['suggestions'],['id','left_event_id','right_event_id','left_title','right_title','score','reason','status'])
    return {
        'Summary.json': json.dumps(data['summary'],ensure_ascii=False,indent=2)+'\n',
        'Events.json': json.dumps(data['events'],ensure_ascii=False,indent=2)+'\n',
        'Observations.json': json.dumps(data['observations'],ensure_ascii=False,indent=2)+'\n',
        'Events.csv': to_csv(events_flat,fields_events),
        'Observations.csv': to_csv(observations_flat,fields_obs),
        'Needs_Review.csv': to_csv(flagged_flat,fields_events),
        'Parser_Issues.csv': issues_csv,
        'Possible_Duplicates.csv': suggestions_csv,
        'Review_Readable.txt': make_report(data),
        'README.txt': (
            'HendoMusic Manager read-only review export\n\n'
            'Review_Readable.txt: all observations, review flags, and parser issues, grouped by source.\n'
            'Events.csv: one row per unique event, with original source text and matched metadata.\n'
            'Observations.csv: one row per unique imported source observation.\n'
            'Needs_Review.csv: events currently flagged for review.\n'
            'Parser_Issues.csv: lines the parser could not classify.\n'
            'Possible_Duplicates.csv: suggestions only (no merges were performed).\n'
            'Events.json / Observations.json: detailed original data and relationships.\n'
            'Summary.json: workspace, plugin runs, and counts.\n\n'
            'CSV cells that could execute as spreadsheet formulas are prefixed with an apostrophe.\n'
            'The JSON files preserve original text without that CSV-specific protection.\n'
            'No database file, passwords, image files, or plugin configurations are included.\n'
            'All queries are read-only. No imported or canonical records are changed.\n'
        ),
    }


def export(project_root, workspace_id=None, import_date_utc=None):
    project_root=Path(project_root).resolve()
    db_path=project_root/'instance'/'db'/'hendomusic.sqlite3'
    if not db_path.is_file():
        raise FileNotFoundError(f'Cannot find Manager database: {db_path}')
    # SQLite opens the live database in read-only mode, allowing the manager
    # WebUI to remain open. Do not use immutable=1 because WAL may be active.
    with sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True, timeout=15) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA busy_timeout=15000')
        data=export_data(db, workspace_id, import_date_utc)
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    report_dir=project_root/'instance'/'reports'
    report_dir.mkdir(parents=True,exist_ok=True)
    destination=report_dir/f"hendomusic_review_export_workspace_{data['summary']['workspace']['id']}_{stamp}.zip"
    payload=build_package(data)
    with zipfile.ZipFile(destination,mode='x',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
        for name,contents in payload.items():
            archive.writestr(name,contents.encode('utf-8-sig' if name.endswith('.csv') else 'utf-8'))
    return destination,data['summary']


def main(argv=None):
    parser=argparse.ArgumentParser(description='Read-only export of HendoMusic event observations and issues')
    parser.add_argument('--project-root',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--workspace',type=int,help='Workspace ID (default: latest imported workspace)')
    parser.add_argument('--import-date-utc',help='Optional restrict source runs to YYYY-MM-DD UTC (default: all runs in workspace)')
    args=parser.parse_args(argv)
    try:
        location,summary=export(args.project_root,args.workspace,args.import_date_utc)
        print('Review ZIP:',location)
        print('Workspace:',summary['workspace']['id'],summary['workspace']['start_date'],'to',summary['workspace']['end_date'])
        print('Events:',summary['unique_events'],'Observations:',summary['unique_observations'],
              'Review flagged:',summary['review_states'].get('needs_review',0),'Parser issues:',summary['parser_issues'])
        print('SQLite database: READ ONLY; no records changed.')
        return 0
    except Exception as exc:
        print(f'EXPORT FAILED: {exc}',file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
