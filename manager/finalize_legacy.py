"""Finalize explicitly reviewed legacy identities without deleting original rows.
Run with the Manager and API stopped. Dry-run by default; --apply is explicit.
"""
from __future__ import annotations
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from . import storage


def redirects(db, kind):
    version=db.execute('PRAGMA user_version').fetchone()[0]
    if kind=='artist' and version>=7:
        return dict(db.execute('SELECT source_artist_id,canonical_artist_id FROM artist_identity_redirects'))
    if kind=='venue' and version>=5:
        return dict(db.execute('SELECT source_venue_id,canonical_venue_id FROM venue_redirects'))
    return {}


def resolve(mapping, entity_id):
    seen=set()
    while entity_id in mapping:
        if entity_id in seen: raise ValueError('Circular identity redirect: '+str(entity_id))
        seen.add(entity_id); entity_id=mapping[entity_id]
    return entity_id


def canonical_id(db,kind,entity_id):
    return resolve(redirects(db,kind),entity_id)


def _rows(db,table):
    cur=db.execute('SELECT * FROM '+table)
    fields=[x[0] for x in cur.description]
    return {row[0]:dict(zip(fields,row)) for row in cur}


def _values(obj):
    if isinstance(obj,dict):
        for value in obj.values(): yield from _values(value)
    elif isinstance(obj,list):
        for value in obj: yield from _values(value)
    elif isinstance(obj,str): yield obj


def plan(db):
    if db.execute('PRAGMA user_version').fetchone()[0]!=13:
        raise ValueError('Phase 5X requires schema 13')
    storage.integrity_check(db)
    if db.execute('PRAGMA foreign_key_check').fetchone(): raise ValueError('Existing foreign-key violations')
    pending_refs=set()
    for raw, in db.execute("SELECT payload_json FROM agent_proposals WHERE status IN ('pending','processing','failed')"):
        pending_refs.update(_values(json.loads(raw)))
    pending_refs.update(row[0] for row in db.execute("SELECT artist_id FROM artist_research_requests WHERE state='requested'"))
    result={'groups':[], 'blocked':[], 'active_pending_or_deferred':[], 'ignored_discarded':0, 'already_satisfied':0}
    for kind,table,namefield in (('artist','artists','original_name'),('venue','venues','source_name')):
        rows=_rows(db,table)
        active={i for i,r in rows.items() if kind=='venue' or r['catalog_status']=='active'}
        old=redirects(db,kind)
        for member in old: resolve(old,member)
        parent={i:i for i in active}
        def find(i):
            while parent[i]!=i:
                parent[i]=parent[parent[i]];i=parent[i]
            return i
        def union(a,b):
            a,b=find(a),find(b)
            if a!=b:parent[b]=a
        for a,b in old.items():
            if a in active and b in active:union(a,b)
        same=[];different=[]
        for sid,a,b,status in db.execute('SELECT id,left_id,right_id,status FROM match_suggestions WHERE entity_type=?',(kind,)):
            if a not in rows or b not in rows:
                result['blocked'].append({'kind':kind,'suggestion':sid,'reason':'Missing original record'});continue
            if a not in active or b not in active:
                result['ignored_discarded']+=1;continue
            if status=='same':union(a,b);same.append((sid,a,b))
            elif status=='different':different.append((sid,a,b))
            elif status in ('pending','deferred') and resolve(old,a)!=resolve(old,b):
                result['active_pending_or_deferred'].append({'kind':kind,'id':sid,'status':status,'names':[rows[a][namefield],rows[b][namefield]]})
        components=defaultdict(set)
        for i in active:components[find(i)].add(i)
        samegroups=defaultdict(list)
        for sid,a,b in same:samegroups[find(a)].append(sid)
        for root,decisions in sorted(samegroups.items()):
            members=components[root]; roots={resolve(old,i) for i in members}
            names=[rows[i][namefield] for i in sorted(members)]
            detail={'kind':kind,'members':sorted(members),'names':names,'decision_ids':decisions}
            reasons=[]
            conflicts=[sid for sid,a,b in different if a in members and b in members]
            if conflicts:reasons.append('Contradictory Different decision(s): '+str(conflicts))
            if roots-members:reasons.append('Existing redirect points outside active group')
            if any(i in pending_refs for i in members):reasons.append('Outstanding Hermes proposal or research request')
            if kind=='artist' and any(rows[i]['kind_hint']=='possible_event' and rows[i]['research_status']=='not_applicable' for i in members):reasons.append('Contains an explicitly classified non-performer')
            if not conflicts and not (roots-members) and len(roots)==1 and all(old.get(i)==next(iter(roots)) for i in members-roots):
                result['already_satisfied']+=len(decisions);continue
            if reasons:
                result['blocked'].append({**detail,'reason':'; '.join(reasons)});continue
            fields=['website_url','image_filename','image_url']+(['style_text'] if kind=='artist' else ['maps_url','town'])
            def rank(i):
                r=rows[i]
                return (r['legacy_row_id'] is not None, r['research_status']!='confirmed', -r['revision'], (r.get('kind_hint') not in (None,'likely_artist','unknown')), -sum(bool(r.get(f)) for f in fields), not bool(r['display_name']), len(r[namefield]),r[namefield].casefold(),i)
            ranked=sorted(members,key=rank)
            # Keep an existing canonical root, or choose the best existing root if several.
            target=min(roots,key=rank)
            values={}; disagreements={}
            for field in ['display_name',*fields]:
                options=list(dict.fromkeys(rows[i][field] for i in [target,*ranked] if rows[i][field]))
                if options and not rows[target][field]:values[field]=options[0]
                if len(options)>1 and field!='display_name':disagreements[field]=options
            # Retain existing nonblank fields; fill only missing metadata.
            changes={i:target for i in sorted(members-{target}) if old.get(i)!=target}
            # Never make a discarded source part of an active group. Redirects on
            # discarded rows are deliberately untouched, even if they later resolve
            # through the new canonical root.
            detail.update(target=target,target_name=rows[target]['display_name'] or rows[target][namefield], redirects=changes, fill=values, metadata_differences=disagreements, previous_redirects={i:old.get(i) for i in changes})
            result['groups'].append(detail)
    return result


def apply(db,report):
    """Caller owns the transaction. Old IDs, aliases, links, review rows survive."""
    stamp=storage.utc_now()
    artist_groups=[g for g in report['groups'] if g['kind']=='artist']
    batch=None
    if artist_groups:
        batch=db.execute('INSERT INTO artist_identity_batches(created_at_utc,changes_json) VALUES(?,?)',(stamp,'{}')).lastrowid
    for g in report['groups']:
        kind=g['kind'];target=g['target']; table='artists' if kind=='artist' else 'venues'
        if g['fill']:
            old=db.execute('SELECT revision FROM '+table+' WHERE id=?',(target,)).fetchone()[0]
            before={f:db.execute('SELECT '+f+' FROM '+table+' WHERE id=?',(target,)).fetchone()[0] for f in g['fill']}
            db.execute('UPDATE '+table+' SET '+','.join(f+'=?' for f in g['fill'])+',revision=revision+1,updated_at_utc=? WHERE id=?',(*g['fill'].values(),stamp,target))
            # Full metadata snapshots are expected by the normal history undo;
            # keep migration changes in the dedicated report instead.
            g['previous_metadata']=before;g['previous_revision']=old
        for source,dest in g['redirects'].items():
            if kind=='artist':
                db.execute('''INSERT INTO artist_identity_redirects(source_artist_id,canonical_artist_id,source_url_key,batch_id,created_at_utc)
                   VALUES(?,?,'reviewed_identity',?,?) ON CONFLICT(source_artist_id) DO UPDATE SET canonical_artist_id=excluded.canonical_artist_id,source_url_key=excluded.source_url_key,batch_id=excluded.batch_id,created_at_utc=excluded.created_at_utc''',(source,dest,batch,stamp))
            else:
                db.execute('''INSERT INTO venue_redirects(source_venue_id,canonical_venue_id,created_at_utc,actor)
                    VALUES(?,?,?,'legacy_identity_finalization') ON CONFLICT(source_venue_id) DO UPDATE SET canonical_venue_id=excluded.canonical_venue_id,created_at_utc=excluded.created_at_utc,actor=excluded.actor''',(source,dest,stamp))
    if batch:
        # Mark as a distinct audit type; ordinary shared-URL undo is not safe
        # for a migration that may replace earlier links and fill metadata.
        db.execute('UPDATE artist_identity_batches SET changes_json=? WHERE id=?',(json.dumps({'migration_finalization':True,'redirects':[],'associations':[],'suggestions':[],'groups':artist_groups}),batch))
    storage.integrity_check(db)
    if db.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('Foreign-key violation after consolidation')


def migration_exceptions(report, leave_conflicted_separate=False):
    """Only explicit artist Same/Different contradictions can be waived.

    Preserve the decisions and every existing record/redirect. Missing rows,
    outstanding research, pending reviews and other blockers are never waived.
    """
    accepted=[]; unresolved=[]
    for group in report['blocked']:
        reason=group.get('reason','')
        if (leave_conflicted_separate and group.get('kind')=='artist'
                and group.get('members') and group.get('decision_ids')
                and reason.startswith('Contradictory Different decision(s): [')
                and reason.endswith(']') and ';' not in reason):
            accepted.append({**group,'disposition':'leave_existing_identities_unchanged'})
        else:
            unresolved.append(group)
    return accepted,unresolved


def run(root,do_apply=False,leave_conflicted_separate=False):
    root=Path(root).resolve(); path=root/'instance/db/hendomusic.sqlite3'
    if not path.is_file():raise FileNotFoundError(path)
    reportdir=root/'instance/reports';reportdir.mkdir(parents=True,exist_ok=True)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    p=reportdir/f'phase5x_identity_{stamp}.json'; marker=reportdir/'legacy-identity-finalized.json'
    with closing(storage.open_database(path) if do_apply else sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        if do_apply:
            before=root/'instance/backups'/f'hendomusic_before_final_identity_{stamp}.sqlite3'
            storage.backup_database(db,before)
            db.execute('BEGIN IMMEDIATE')
        try:
            report=plan(db)
            exceptions,unresolved=migration_exceptions(report,leave_conflicted_separate)
            report['accepted_identity_exceptions']=exceptions
            report['unresolved_blocked_groups']=unresolved
            if do_apply:
                report['backup_before']=str(before)
                apply(db,report)
                check=plan(db)
                if check['groups']:raise RuntimeError('Verification still finds unapplied safe groups')
                checked_exceptions,checked_unresolved=migration_exceptions(check,leave_conflicted_separate)
                if checked_exceptions!=exceptions:raise RuntimeError('Identity exceptions changed during consolidation')
                # Write report before committing so a filesystem failure cannot
                # leave an unreported change.
            report['applied']=do_apply
            report['summary']={'artist_groups':sum(g['kind']=='artist' for g in report['groups']), 'venue_groups':sum(g['kind']=='venue' for g in report['groups']), 'artist_redirects':sum(len(g['redirects']) for g in report['groups'] if g['kind']=='artist'), 'venue_redirects':sum(len(g['redirects']) for g in report['groups'] if g['kind']=='venue'), 'blocked_groups':len(report['blocked']), 'accepted_conflicted_groups':len(exceptions), 'unresolved_blocked_groups':len(unresolved), 'active_pending_or_deferred':len(report['active_pending_or_deferred']), 'ignored_discarded':report['ignored_discarded'], 'already_satisfied_pairs':report['already_satisfied']}
            p.write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n',encoding='utf8')
            if do_apply:db.commit()
        except Exception:
            if do_apply:db.rollback()
            raise
        if do_apply:
            after=root/'instance/backups'/f'hendomusic_after_final_identity_{stamp}.sqlite3'
            storage.backup_database(db,after)
            report['backup_after']=str(after)
            p.write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n',encoding='utf8')
            if not checked_unresolved and not check['active_pending_or_deferred']:
                marker.write_text(json.dumps({'report':p.name,'completed_at':stamp,'accepted_identity_exceptions':checked_exceptions},ensure_ascii=False)+'\n',encoding='utf8')
            elif marker.exists():marker.unlink()
    print(json.dumps(report['summary'],indent=2));print('Report:',p)
    if do_apply:print('Migration navigation:', 'closed' if marker.exists() else 'retained for unresolved decisions')
    else:print('Dry run only. No database changes.')
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-root',type=Path,default=Path.cwd());parser.add_argument('--apply',action='store_true')
    parser.add_argument('--leave-conflicted-separate',action='store_true',help='Explicitly retain contradictory artist groups unchanged, and allow migration closure if no other blockers remain. Records and decisions are preserved and exceptions are logged.')
    args=parser.parse_args();run(args.project_root,args.apply,args.leave_conflicted_separate)
