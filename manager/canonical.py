"""Catalog initialization and reversible identity review."""
from __future__ import annotations

import csv
import datetime as dt
import difflib
import hashlib
import json
import re
import sqlite3
import unicodedata
import uuid
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit, unquote

from . import storage
from .canonical_schema import apply_migration

MAX_SUGGESTIONS = 4500
_NAMESPACE = uuid.UUID('d8d9cb4a-a49e-4884-809e-1f9a4b8709d7')
_STOP = {'the','and','with','live','music','band','at','in','a','of','for','night','show','feat','featuring','duo','trio','project'}
_GENERIC = re.compile(r'\b(live music|open mic|community jam|music bingo|unknown artist|tba|to be announced|live bluegrass|local musicians)\b',re.I)
_EVENT = re.compile(r'\b(festival|fest|celebration|tribute show|benefit|fundraiser|concert series|songwriter session|theater|theatre|musical|performance|music at the|concert at the|sunday funday)\b',re.I)
_PREFIX = re.compile(r'^(?:live\s+music\s+(?:with|w/|by|from)\s+|taps\s*(?:\+|and|&)\s*tunes\s+(?:with|w/)\s+|music\s+at\s+[^:]+:\s*)',re.I)


def stable_id(table: str, legacy_row_id: int) -> str:
    return str(uuid.uuid5(_NAMESPACE, f'{table}:{legacy_row_id}'))


def normalize_name(value: str) -> str:
    value = unicodedata.normalize('NFKD', value or '')
    value = ''.join(c for c in value if not unicodedata.combining(c))
    value = value.casefold().replace('&', ' and ')
    value = re.sub(r'[^\w]+', ' ', value)
    return ' '.join(value.split())


def name_for_matching(value: str) -> str:
    value = _PREFIX.sub('', value.strip())
    key = normalize_name(value)
    if key.startswith('the '):
        key = key[4:]
    return key


def classify_artist(name: str) -> str:
    if not name.strip():
        return 'unknown'
    if '//' in name:
        return 'multi_act'
    if _GENERIC.search(name):
        return 'generic'
    if _EVENT.search(name):
        return 'possible_event'
    return 'likely_artist'


def normalize_url(url: str) -> str:
    s = (url or '').strip()
    if not s or len(s) > 2048 or not re.match(r'^https?://', s, re.I):
        return ''
    try:
        p = urlsplit(s)
        if not p.hostname:
            return ''
        domain = p.hostname.casefold().removeprefix('www.')
        path = unquote(p.path).rstrip('/').casefold()
        if not path or path == '/':
            # Domain homepages can be shared by unrelated acts.
            return ''
        return domain + path
    except (ValueError, UnicodeError):
        return ''


def latest_legacy_source(db: sqlite3.Connection, batch_id: int, relpath: str) -> int:
    rows = db.execute('''SELECT ls.id FROM batch_files AS bf
        JOIN legacy_sources AS ls ON ls.relative_path=bf.relative_path AND ls.content_sha256=bf.content_sha256
        WHERE bf.batch_id=? AND bf.relative_path=?''', (batch_id, relpath)).fetchall()
    if len(rows) != 1:
        raise RuntimeError(f'Expected exactly one preserved {relpath} source in import batch {batch_id}; found {len(rows)}')
    return int(rows[0][0])


def read_staging_rows(db: sqlite3.Connection, source_id: int, expected_fields: int) -> tuple[list[tuple[int,list[str]]], Counter]:
    records=[]
    counts=Counter()
    for rowid, fieldjson, is_header, repeated in db.execute(
            'SELECT id,fields_json,is_header,repeated_header FROM legacy_csv_rows WHERE source_id=? ORDER BY row_ordinal',
            (source_id,)):
        if is_header:
            counts['header'] += 1
            continue
        if repeated:
            counts['repeated_header'] += 1
            continue
        values=json.loads(fieldjson)
        if len(values) != expected_fields:
            counts['wrong_field_count'] += 1
            continue
        if not (values[0] or '').strip():
            counts['empty_name'] += 1
            continue
        records.append((rowid,[(v or '').strip() for v in values]))
    return records,counts


def seed_canonical(db: sqlite3.Connection, artist_source_id: int, venue_source_id: int) -> dict:
    ars,a_skips=read_staging_rows(db,artist_source_id,5)
    ves,v_skips=read_staging_rows(db,venue_source_id,6)
    now=storage.utc_now()
    artist_new=venue_new=0
    with db:
        for rowid,r in ars:
            eid=stable_id('artist',rowid)
            cur=db.execute('''INSERT OR IGNORE INTO artists
              (id,legacy_row_id,original_name,display_name,website_url,image_url,style_text,kind_hint,created_at_utc)
              VALUES (?,?,?,?,?,?,?,?,?)''',
              (eid,rowid,r[0],r[4],r[1],r[2],r[3],classify_artist(r[0]),now))
            artist_new += int(cur.rowcount > 0)
            for alias in (r[0],r[4]):
                key=normalize_name(alias)
                if key:
                    db.execute('''INSERT OR IGNORE INTO artist_aliases
                      (artist_id,alias_text,normalized_text,review_status,origin)
                      VALUES (?,?,?,?,?)''',(eid,alias,key,'legacy_unverified','legacy_csv'))
        for rowid,r in ves:
            eid=stable_id('venue',rowid)
            cur=db.execute('''INSERT OR IGNORE INTO venues
              (id,legacy_row_id,source_name,display_name,website_url,maps_url,town,image_url,created_at_utc)
              VALUES (?,?,?,?,?,?,?,?,?)''',
              (eid,rowid,r[0],r[1] or r[0],r[2],r[3],r[4],r[5],now))
            venue_new += int(cur.rowcount > 0)
            for alias in (r[0],r[1]):
                key=normalize_name(alias)
                if key:
                    db.execute('''INSERT OR IGNORE INTO venue_aliases
                      (venue_id,alias_text,normalized_text,review_status,origin)
                      VALUES (?,?,?,?,?)''',(eid,alias,key,'legacy_unverified','legacy_csv'))
    return {
        'artist_source_id':artist_source_id,'venue_source_id':venue_source_id,
        'artist_rows_in_snapshot':len(ars),'venue_rows_in_snapshot':len(ves),
        'new_artist_records':artist_new,'new_venue_records':venue_new,
        'artist_rows_skipped':dict(a_skips),'venue_rows_skipped':dict(v_skips),
    }


def _pairs(db: sqlite3.Connection, entity_type: str) -> list[dict]:
    if entity_type == 'artist':
        sql="SELECT id, original_name, website_url FROM artists WHERE catalog_status='active'" if db.execute('PRAGMA user_version').fetchone()[0]>=9 else 'SELECT id, original_name, website_url FROM artists'
    elif entity_type == 'venue':
        sql='SELECT id, source_name, website_url FROM venues'
    else:
        raise ValueError('Invalid entity type')
    return [{'id':str(a),'name':b,'key':name_for_matching(b),'link':normalize_url(c)}
            for a,b,c in db.execute(sql)]


def generate_suggestions(db: sqlite3.Connection) -> dict:
    new_items=[]
    method_counts=Counter()
    skipped_large_groups=0
    possible=0
    for kind in ('artist','venue'):
        records=_pairs(db,kind)
        byid={r['id']:r for r in records}
        offered={}
        priorities={'exact_name':3,'shared_url':2,'fuzzy_name':1}

        def offer(a: str,b: str,method: str,score: int, evidence: str):
            if a==b:
                return
            l,r=sorted((a,b))
            k=(l,r)
            old=offered.get(k)
            if old is None or priorities[method]>priorities[old[0]] or (priorities[method]==priorities[old[0]] and score>old[1]):
                offered[k]=(method,score,evidence)

        for field,method in (('key','exact_name'),('link','shared_url')):
            index=defaultdict(list)
            for item in records:
                key=item[field]
                if key:
                    index[key].append(item)
            for key,group in index.items():
                if len(group)<2:
                    continue
                if len(group)>90:
                    skipped_large_groups+=1
                    continue
                for i,a in enumerate(group):
                    candidates=group[i+1:]
                    if method == 'shared_url':
                        # Shared links may describe events rather than artists. Restrict pairs.
                        candidates=sorted(candidates,key=lambda b: difflib.SequenceMatcher(None,a['key'],b['key']).ratio(),reverse=True)[:4]
                    for b in candidates:
                        offer(a['id'],b['id'],method,99 if method=='exact_name' else 94,key)

        # Bounded fuzzy matching: potential pairs share a meaningful token, with
        # length checks to avoid treating generic event titles as verified acts.
        buckets=defaultdict(list)
        for r in records:
            for tok in set(r['key'].split()):
                if len(tok)>=4 and tok not in _STOP:
                    buckets[tok].append(r)
        checked=set()
        for a in records:
            if len(a['key'])<6:
                continue
            neighbours={}
            for tok in a['key'].split():
                group=buckets.get(tok,[])
                if len(group)>110:
                    continue
                for b in group:
                    if b['id']>a['id']:
                        neighbours[b['id']]=b
            # Very long titles shouldn't produce thousands of comparisons.
            for b in list(neighbours.values())[:140]:
                k=(a['id'],b['id'])
                if k in checked:
                    continue
                checked.add(k)
                ak,bk=a['key'],b['key']
                if not bk or abs(len(ak)-len(bk))>max(len(ak),len(bk))*.27:
                    continue
                if ak==bk:
                    continue
                ratio=difflib.SequenceMatcher(None,ak,bk).ratio()
                if ratio>=0.91:
                    offer(*k,'fuzzy_name',int(ratio*100),f'name similarity {ratio:.3f}')
        possible += len(offered)
        for (l,r),(method,score,evidence) in offered.items():
            new_items.append((kind,l,r,method,score,json.dumps({'value':evidence},ensure_ascii=False)))
            method_counts[method]+=1
    # Stable sort so initial results are reproducible and highest-signal first.
    new_items.sort(key=lambda x:(-x[4],{'exact_name':0,'shared_url':1,'fuzzy_name':2}[x[3]],x[0],x[1],x[2]))
    truncated=max(0,len(new_items)-MAX_SUGGESTIONS)
    new_items=new_items[:MAX_SUGGESTIONS]
    inserted=0
    with db:
        for kind,l,r,method,score,evidence in new_items:
            cur=db.execute('''INSERT OR IGNORE INTO match_suggestions
              (entity_type,left_id,right_id,reason,score,evidence_json,created_at_utc)
              VALUES (?,?,?,?,?,?,?)''',(kind,l,r,method,score,evidence,storage.utc_now()))
            inserted+=int(cur.rowcount>0)
    return {'candidate_pairs_found':possible,'candidate_pairs_stored_this_pass':len(new_items),
            'new_suggestions':inserted,'candidates_truncated':truncated,
            'large_shared_groups_skipped':skipped_large_groups,'found_by_reason':dict(method_counts)}


def phase2_status(db: sqlite3.Connection) -> dict:
    tables=['artists','artist_aliases','venues','venue_aliases','events','event_acts','observations','match_suggestions']
    counts={name:db.execute(f'SELECT count(*) FROM {name}').fetchone()[0] for name in tables}
    status=dict(db.execute('SELECT status,count(*) FROM match_suggestions GROUP BY status').fetchall())
    kind=dict(db.execute('SELECT kind_hint,count(*) FROM artists GROUP BY kind_hint').fetchall())
    return {'schema_version':db.execute('PRAGMA user_version').fetchone()[0],
            'counts':counts,'suggestions_by_status':status,'artist_hints':kind,
            'database_integrity':storage.integrity_check(db)}


def _unique_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')


def _excel_safe(value) -> str:
    s='' if value is None else str(value)
    return "'"+s if s.lstrip().startswith(('=','+','-','@')) else s


def export_reports(db: sqlite3.Connection, directory: Path, stamp: str) -> dict:
    directory.mkdir(parents=True,exist_ok=True)
    files={}
    artist_csv=directory/f'phase2_artists_{stamp}.csv'
    with artist_csv.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['canonical_id','original_name','display_name','website_url','image_url','style','type_hint','research_status','source_staging_row_id'])
        for row in db.execute('SELECT id,original_name,display_name,website_url,image_url,style_text,kind_hint,research_status,legacy_row_id FROM artists ORDER BY legacy_row_id'):
            w.writerow([_excel_safe(v) for v in row])
    files['artists_export']=str(artist_csv)
    venue_csv=directory/f'phase2_venues_{stamp}.csv'
    with venue_csv.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['canonical_id','source_name','display_name','website_url','maps_url','town','image_url','research_status','source_staging_row_id'])
        for row in db.execute('SELECT id,source_name,display_name,website_url,maps_url,town,image_url,research_status,legacy_row_id FROM venues ORDER BY legacy_row_id'):
            w.writerow([_excel_safe(v) for v in row])
    files['venues_export']=str(venue_csv)
    candidate_csv=directory/f'phase2_match_suggestions_{stamp}.csv'
    with candidate_csv.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['id','entity_type','reason','score','left_name','right_name','left_url','right_url','status'])
        for row in db.execute('''SELECT m.id,m.entity_type,m.reason,m.score,
          COALESCE(a1.original_name,v1.source_name),COALESCE(a2.original_name,v2.source_name),
          COALESCE(a1.website_url,v1.website_url),COALESCE(a2.website_url,v2.website_url),m.status
          FROM match_suggestions m
          LEFT JOIN artists a1 ON m.entity_type='artist' AND a1.id=m.left_id
          LEFT JOIN artists a2 ON m.entity_type='artist' AND a2.id=m.right_id
          LEFT JOIN venues v1 ON m.entity_type='venue' AND v1.id=m.left_id
          LEFT JOIN venues v2 ON m.entity_type='venue' AND v2.id=m.right_id
          ORDER BY m.score DESC,m.id'''):
            w.writerow([_excel_safe(v) for v in row])
    files['suggestions_export']=str(candidate_csv)
    return files


def initialize_phase2(project_root: Path) -> dict:
    project_root=project_root.resolve()
    dbpath=project_root/'instance'/'db'/'hendomusic.sqlite3'
    if not dbpath.is_file():
        raise FileNotFoundError(f'Phase 1 database not found: {dbpath}. Run the Phase 1 importer first.')
    db=storage.open_database(dbpath)
    try:
        storage.integrity_check(db)
        if db.execute('PRAGMA user_version').fetchone()[0] not in (1,2,3,4,5,6,7,8,9,10,11,12,13):
            raise RuntimeError('Expected a Phase 1 or Phase 2 database; refusing to initialize a new/unknown database.')
        batch=db.execute('SELECT id,manifest_sha256 FROM import_batches ORDER BY id DESC LIMIT 1').fetchone()
        if not batch:
            raise RuntimeError('No Phase 1 import batch found. Refusing to populate an empty database.')
        batch_id=int(batch[0])
        artist_source=latest_legacy_source(db,batch_id,'artists.csv')
        venue_source=latest_legacy_source(db,batch_id,'venues.csv')
        if db.execute('PRAGMA user_version').fetchone()[0] in (2,3,4,5,6,7,8,9,10,11,12,13):
            # Import batches snapshot complete CSV revisions. If the files change,
            # each row gets a different staging-row ID. Re-seeding those as new
            # canonical records would silently duplicate the entire catalog.
            # The future incremental importer must reconcile rows explicitly.
            for table,source_id in (('artists',artist_source),('venues',venue_source)):
                seeded={row[0] for row in db.execute(f'''SELECT DISTINCT r.source_id
                    FROM {table} c JOIN legacy_csv_rows r ON c.legacy_row_id=r.id''')}
                if seeded and seeded != {source_id}:
                    raise RuntimeError(
                        f'Latest {table} CSV snapshot differs from the one already seeded. '
                        'Refusing to duplicate canonical records. Do not reinitialize the catalog against '
                        'a changed legacy source until incremental reconciliation is implemented.')
        backed=project_root/'instance'/'backups'
        stamp=_unique_stamp()
        backup_before=backed/f'hendomusic_phase2_before_{stamp}.sqlite3'
        storage.backup_database(db,backup_before)
        applied=apply_migration(db)
        seed=seed_canonical(db,artist_source,venue_source)
        suggestions=generate_suggestions(db)
        current=phase2_status(db)
        backup_after=backed/f'hendomusic_phase2_after_{stamp}.sqlite3'
        storage.backup_database(db,backup_after)
        exports=export_reports(db,project_root/'instance'/'reports',stamp)
        report={
            'phase':'canonical_bootstrap_v2','completed_at_utc':storage.utc_now(),
            'project_root':str(project_root),'database_path':str(dbpath),'source_import_batch':batch_id,
            'migration_applied':applied,'seed':seed,'matching':suggestions,'current':current,
            'pre_migration_backup':str(backup_before),'post_migration_backup':str(backup_after),
            'exports':exports,
            'scope':'Canonical artist and venue staging with suggestion-only review. No identity merges, event parsing, edits to legacy files, or publication.'
        }
        path=project_root/'instance'/'reports'/f'phase2_bootstrap_{stamp}.json'
        path.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        report['report_path']=str(path)
        return report
    finally:
        db.close()


def mark_suggestion(db: sqlite3.Connection, suggestion_id: int, decision: str, reviewer: str='local_user') -> dict:
    if decision not in ('same','different','deferred','pending'):
        raise ValueError('Invalid decision')
    if suggestion_id<=0:
        raise ValueError('Invalid suggestion ID')
    with db:
        current=db.execute('SELECT entity_type,status FROM match_suggestions WHERE id=?',(suggestion_id,)).fetchone()
        if not current:
            raise ValueError(f'Unknown suggestion ID {suggestion_id}')
        if current[0]=='artist' and decision=='same' and db.execute('PRAGMA user_version').fetchone()[0]>=9:
            archived=db.execute('''SELECT count(*) FROM match_suggestions m
                JOIN artists a1 ON a1.id=m.left_id JOIN artists a2 ON a2.id=m.right_id
                WHERE m.id=? AND (a1.catalog_status!='active' OR a2.catalog_status!='active')''',(suggestion_id,)).fetchone()[0]
            if archived:raise ValueError('Retired legacy listings cannot be marked as the same artist')
        old=current[1]
        if old == decision:
            return {'id':suggestion_id,'old':old,'new':decision,'changed':False}
        db.execute('UPDATE match_suggestions SET status=?,reviewed_at_utc=? WHERE id=?',
                   (decision,storage.utc_now() if decision!='pending' else None,suggestion_id))
        db.execute('INSERT INTO match_review_actions(suggestion_id,old_status,new_status,reviewer,created_at_utc) VALUES(?,?,?,?,?)',
                   (suggestion_id,old,decision,reviewer,storage.utc_now()))
        return {'id':suggestion_id,'old':old,'new':decision,'changed':True,
                'note':'Identity proposal recorded. No artists, venues, or aliases were merged.'}
