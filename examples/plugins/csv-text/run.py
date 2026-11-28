"""Example independent plugin; reads request and writes a JSON 1.0 envelope."""
import csv
import datetime as dt
import hashlib
import io
import json
import re
import sys
import uuid
from pathlib import Path


def main(request_file, response_file):
    request = json.loads(Path(request_file).read_text(encoding='utf8'))
    cfg = request['config']
    pid = request['plugin_id']
    start, end = request['start_date'], request['end_date']
    zone = request['timezone']
    raw = Path(request['input_file']).read_text(encoding='utf-8-sig')
    rows = csv.DictReader(io.StringIO(raw), delimiter=cfg['delimiter'])
    columns = cfg['columns']
    required = [columns[k] for k in ('date', 'venue', 'title', 'start')]
    if not rows.fieldnames or any(k not in rows.fieldnames for k in required):
        raise ValueError('CSV is missing configured column headings')
    observations, issues = [], []
    counts = {}
    for row in rows:
        line = rows.line_num
        raw_row = json.dumps(row, ensure_ascii=False)
        try:
            day = dt.date.fromisoformat(row[columns['date']].strip()).isoformat()
            if not start <= day <= end:
                continue
            title = row[columns['title']].strip()
            venue = row[columns['venue']].strip()
            times = [(row.get(columns.get(k, ''), '') or '').strip() or None for k in ('start', 'end')]
            if not title or not venue or not times[0] or any(t and not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', t) for t in times):
                raise ValueError('Missing title, venue or invalid time')
        except (ValueError, AttributeError, KeyError, TypeError):
            issues.append({'line_number': line, 'raw_text': raw_row[:10000], 'reason': 'invalid_csv_row'})
            continue
        key = json.dumps([day, venue, title, times], ensure_ascii=False)
        counts[key] = counts.get(key, 0) + 1
        ident = hashlib.sha256((key + ':' + str(counts[key])).encode()).hexdigest()
        observations.append({'source_event_id': ident, 'source_title': title, 'source_venue_name': venue,
                             'date': day, 'start_time': times[0], 'end_time': times[1], 'timezone': zone,
                             'time_text': ' - '.join(t for t in times if t), 'time_precision': 'known',
                             'event_kind_hint': 'live_music', 'advertised_acts': [{'name': title}],
                             'raw_text': raw_row, 'source_context': {'line_number': line}, 'warnings': [], 'tags': ['ordinary']})
    result = {'schema_version': '1.0', 'plugin_id': pid, 'plugin_version': '1.0.0', 'run_id': str(uuid.uuid4()),
              'status': 'success', 'requested_range': {'start_date': start, 'end_date': end, 'end_inclusive': True, 'timezone': zone},
              'observations': observations, 'parser_issues': issues, 'warnings': []}
    Path(response_file).write_text(json.dumps(result, ensure_ascii=False), encoding='utf8')


if __name__ == '__main__':
    main(*sys.argv[1:])
