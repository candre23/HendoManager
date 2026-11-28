"""Artist matching suggestions without automatic identity merges."""
from __future__ import annotations

from collections import defaultdict
from difflib import SequenceMatcher
import json
import re

from .canonical import normalize_name, name_for_matching, classify_artist
from . import storage
from .event_extension import next_artist_review_action_id
from .catalog_metadata import workspace_catalog
from .event_reconciliation import workspace

_STOP={'the','and','with','from','band','live','music','show','at','featuring','feat','duo','trio','performing','presents'}

def name_core(name):
    name=re.sub(r'\s*\([^)]*(?:rock|jazz|country|blues|americana|folk|music|metal|covers|bluegrass|pop|funk|acoustic|r&b)[^)]*\)\s*$', '', str(name or ''),flags=re.I)
    name=re.sub(r'^\s*(?:live music|music|performance)\s+(?:with|w/|by|from)\s+', '', name,flags=re.I)
    name=re.sub(r'\b(?:live show|live performance)\s*$', '', name,flags=re.I)
    return name_for_matching(name)


def tokens(key):return {t for t in key.split() if len(t)>=3 and t not in _STOP}


class ArtistIndex:
    def __init__(self,db):
        self.rows=[]; self.by_token=defaultdict(set);self.by_prefix=defaultdict(set)
        self.by_key=defaultdict(set)
        sql='''SELECT id,original_name,display_name,website_url,style_text,image_filename,kind_hint FROM artists'''
        if db.execute('PRAGMA user_version').fetchone()[0]>=9:sql+=" WHERE catalog_status='active'"
        from .finalize_legacy import redirects,resolve
        mapping=redirects(db,'artist')
        for aid,name,display,web,genre,image,kind in db.execute(sql):
            key=name_core(display or name)
            target=resolve(mapping,aid)
            if target!=aid:
                row=db.execute("SELECT id,original_name,display_name,website_url,style_text,image_filename,kind_hint FROM artists WHERE id=? AND catalog_status='active'",(target,)).fetchone()
                if not row:continue
                aid,name,display,web,genre,image,kind=row
            if kind not in ('likely_artist','unknown'):continue
            # Display names and original names are both relevant; preserve a
            # distinct group for acts with different advertised billing.
            if not key:continue
            i=len(self.rows)
            entry={'id':aid,'name':name,'display_name':display,'website':web,'genre':genre,
                   'image_filename':image,'kind':kind,'key':key,'tokens':tokens(key)}
            self.rows.append(entry)
            self.by_key[key].add(i)
            for token in entry['tokens']:self.by_token[token].add(i)
            compact=key.replace(' ','')
            if len(compact)>=2:self.by_prefix[compact[:2]].add(i)

    def suggest(self,query,excluded_ids=(),limit=5):
        key=name_core(query)
        if not key:return []
        compact=key.replace(' ',''); words=tokens(key)
        possibles=set(self.by_key.get(key,()))
        for word in words:possibles.update(self.by_token.get(word,()))
        if len(compact)>=2:possibles.update(self.by_prefix.get(compact[:2],()))
        # No narrow first-token-only LIMIT. Fuzzy fallback handles names where
        # no full token overlaps, e.g. small misspellings or joined words.
        if len(possibles)<15:
            possibles.update(i for i,row in enumerate(self.rows)
                             if abs(len(row['key'])-len(key))<max(5,len(key)//2)
                             and row['key'][:1]==key[:1])
        excluded=set(excluded_ids);scored=[]
        for i in possibles:
            row=self.rows[i]
            if row['id'] in excluded:continue
            other=row['key'];common=words&row['tokens']
            ratio=SequenceMatcher(None,key,other).ratio()
            # Aggressive discovery only, never permission to merge automatically.
            if key==other:score=100
            elif key in other or other in key:score=min(94,round(72+20*min(len(key),len(other))/max(len(key),len(other))))
            else:
                overlap=len(common)/max(1,len(words|row['tokens']))
                score=round(75*ratio+25*overlap)
            if score<43:continue
            scored.append((score, bool(row['website']),bool(row['image_filename']),row))
        scored.sort(key=lambda r:(-r[0],-r[1],-r[2],len(r[3]['name']),r[3]['name'].casefold()))
        result=[];seen=set()
        for score,_,_,row in scored:
            if row['id'] in seen:continue
            seen.add(row['id']);result.append({**row,'score':score})
            if len(result)>=limit:break
        return result


def suggested_workspace_acts(db,wid,limit_each=4,include_non_likely=False):
    info=workspace_catalog(db,wid)
    index=ArtistIndex(db)
    rejections=defaultdict(set)
    for key,aid in db.execute('SELECT name_key,artist_id FROM workspace_artist_rejections WHERE workspace_id=?',(wid,)):
        rejections[key].add(aid)
    result=[]
    for key,occurrences in sorted(info['unlinked_acts'].items(),key=lambda p:p[0]):
        name=occurrences[0][2]
        classification=classify_artist(name)
        if classification!='likely_artist' and not include_non_likely:continue
        result.append({'key':key,'name':name,'classification':classification,'occurrences':occurrences,
                       'suggestions':index.suggest(name,rejections.get(key,set()),limit_each),
                       'rejections':len(rejections.get(key,set()))})
    return result


def reject_candidate(db,wid,name,artist_id):
    workspace(db,wid)
    key=normalize_name(name)
    if not key:raise ValueError('Missing performer name')
    if not db.execute('SELECT 1 FROM artists WHERE id=?',(artist_id,)).fetchone():raise ValueError('Artist not found')
    with db:
        db.execute('''INSERT OR IGNORE INTO workspace_artist_rejections(workspace_id,name_key,artist_id,created_at_utc)
           VALUES(?,?,?,?)''',(wid,key,artist_id,storage.utc_now()))
    return {'rejected':True}


def match_workspace_name(db,wid,name,artist_id,*,remember_alias=True):
    """One transaction: link every still-unmatched occurrence of this name.

    Writes individual audited review records plus one batch undo handle.
    """
    workspace(db,wid);key=normalize_name(name)
    from .finalize_legacy import redirects,resolve
    mapping=redirects(db,'artist');artist_id=resolve(mapping,artist_id)
    if not key:raise ValueError('Invalid performer name')
    target=db.execute('SELECT id FROM artists WHERE id=?',(artist_id,)).fetchone()
    if not target:raise ValueError('Artist no longer exists')
    if db.execute('PRAGMA user_version').fetchone()[0]>=9 and not db.execute("SELECT 1 FROM artists WHERE id=? AND catalog_status='active'",(artist_id,)).fetchone():raise ValueError('Retired legacy lineup is not an artist candidate')
    with db:
        rows=db.execute('''SELECT ea.id,ea.event_id,ea.advertised_name,e.revision FROM event_acts ea
            JOIN workspace_events we ON we.event_id=ea.event_id AND we.workspace_id=?
            JOIN events e ON e.id=ea.event_id
            WHERE we.review_state!='excluded' AND ea.artist_id IS NULL AND NOT EXISTS
              (SELECT 1 FROM event_reconciliations r WHERE r.absorbed_event_id=ea.event_id AND r.reversed_at_utc IS NULL)''',(wid,)).fetchall()
        found=[r for r in rows if normalize_name(r[2])==key]
        if not found:raise ValueError('No unmatched occurrences remain; reload the metadata page')
        if len(found)>200:raise ValueError('More than 200 occurrences: narrow the selection')
        verified=db.execute("SELECT DISTINCT artist_id FROM artist_aliases WHERE normalized_text=? AND review_status='confirmed'",(key,)).fetchall()
        if remember_alias and any(resolve(mapping,r[0])!=artist_id for r in verified):raise ValueError('Name already verified for a different artist. Use Match without changing saved alias or review the individual event.')
        alias=db.execute('SELECT id,review_status FROM artist_aliases WHERE artist_id=? AND normalized_text=?',(artist_id,key)).fetchone() if remember_alias else None
        prev_status=alias[1] if alias else None
        inserted=None
        if alias:db.execute("UPDATE artist_aliases SET review_status='confirmed' WHERE id=?",(alias[0],))
        elif remember_alias:
            inserted=db.execute('''INSERT INTO artist_aliases(artist_id,alias_text,normalized_text,review_status,origin)
                VALUES(?,?,?,?,?)''',(artist_id,name,key,'confirmed','workspace_match')).lastrowid
        stamp=storage.utc_now();actions=[]
        # An event can feature two identically advertised acts: revision must
        # advance for each match, with each corresponding undo action.
        for act_id,eid,advertised,_rev in found:
            version=db.execute('SELECT revision FROM events WHERE id=?',(eid,)).fetchone()[0]
            db.execute('UPDATE event_acts SET artist_id=? WHERE id=? AND artist_id IS NULL',(artist_id,act_id))
            db.execute('UPDATE events SET revision=revision+1,updated_at_utc=? WHERE id=?',(stamp,eid))
            action=db.execute('''INSERT INTO artist_review_actions(id,workspace_id,event_id,act_id,prior_artist_id,artist_id,
              prior_revision,updated_revision,inserted_alias_id,previous_alias_id,previous_alias_status,actor,created_at_utc)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
              (next_artist_review_action_id(db),wid,eid,act_id,None,artist_id,version,version+1,inserted if len(actions)==0 else None,
               alias[0] if alias and not actions else None,prev_status if not actions else None,
               'workspace_match' if remember_alias else 'local_user:workspace_match_without_alias',stamp)).lastrowid
            actions.append(action)
        batch=db.execute('''INSERT INTO workspace_artist_match_batches(workspace_id,name_key,artist_id,actions_json,created_at_utc)
             VALUES(?,?,?,?,?)''',(wid,key,artist_id,json.dumps(actions),stamp)).lastrowid
    return {'matched':len(found),'batch_id':batch,'artist_id':artist_id}


def undo_workspace_match(db,batch_id):
    """Guarded undo; only if every affected event is still at batch revision."""
    with db:
        row=db.execute('SELECT actions_json,undone_at_utc FROM workspace_artist_match_batches WHERE id=?',(batch_id,)).fetchone()
        if not row or row[1]:raise ValueError('Match batch not found or already undone')
        ids=json.loads(row[0]);records=[]
        for action_id in ids:
            rec=db.execute('''SELECT event_id,act_id,prior_artist_id,artist_id,updated_revision,inserted_alias_id,
                        previous_alias_id,previous_alias_status,undone_at_utc FROM artist_review_actions WHERE id=?''',(action_id,)).fetchone()
            if not rec or rec[-1]:raise ValueError('One of these matches was already modified')
            records.append((action_id,rec))
        # If any event was modified after the batch, reject the undo as a whole.
        newest={}
        for aid,(eid,act,prior,artist,rev,ins,old_alias,oldstatus,undone) in records:
            newest[eid]=max(newest.get(eid,-1),rev)
        for eid,rev in newest.items():
            if db.execute('SELECT revision FROM events WHERE id=?',(eid,)).fetchone()!=(rev,):
                raise ValueError('An event changed after this matching batch')
        for action_id,(eid,act,prior,artist,rev,ins,old_alias,oldstatus,undone) in reversed(records):
            if db.execute('SELECT artist_id FROM event_acts WHERE id=?',(act,)).fetchone()!=(artist,):
                raise ValueError('An artist link changed after this batch')
            db.execute('UPDATE event_acts SET artist_id=? WHERE id=?',(prior,act))
            db.execute('UPDATE events SET revision=revision+1,updated_at_utc=? WHERE id=?',(storage.utc_now(),eid))
            db.execute('UPDATE artist_review_actions SET undone_at_utc=? WHERE id=?',(storage.utc_now(),action_id))
            if ins:db.execute('DELETE FROM artist_aliases WHERE id=?',(ins,))
            elif old_alias:db.execute('UPDATE artist_aliases SET review_status=? WHERE id=?',(oldstatus,old_alias))
        db.execute('UPDATE workspace_artist_match_batches SET undone_at_utc=? WHERE id=?',(storage.utc_now(),batch_id))
    return {'undone':True,'batch_id':batch_id}


def restore_rejected_candidate(db,wid,name,artist_id):
    workspace(db,wid)
    key=normalize_name(name)
    with db:
        db.execute('DELETE FROM workspace_artist_rejections WHERE workspace_id=? AND name_key=? AND artist_id=?',
                   (wid,key,artist_id))
    return {'restored':True}
