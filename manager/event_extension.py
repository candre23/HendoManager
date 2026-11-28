"""Event records, performer credits and artwork management."""
from __future__ import annotations
import datetime as dt
import html
import json
import re
import sqlite3
import uuid
from urllib.parse import urlsplit
from .storage import utc_now

VERSION=3
MAX_ACTS=24
IMAGE_MODES=('auto','event','artist','venue','none')
EVENT_TYPES=('ordinary','multi_act','festival','generic','special')

STEPS=[
 "ALTER TABLE events ADD COLUMN event_url TEXT NOT NULL DEFAULT ''",
 "ALTER TABLE events ADD COLUMN artwork_url TEXT NOT NULL DEFAULT ''",
 "ALTER TABLE events ADD COLUMN artwork_asset_path TEXT NOT NULL DEFAULT ''",
 "ALTER TABLE events ADD COLUMN image_preference TEXT NOT NULL DEFAULT 'auto' CHECK(image_preference IN ('auto','event','artist','venue','none'))",
 "ALTER TABLE events ADD COLUMN revision INTEGER NOT NULL DEFAULT 0",
 "ALTER TABLE events ADD COLUMN updated_at_utc TEXT",
 "ALTER TABLE event_acts ADD COLUMN link_override TEXT NOT NULL DEFAULT ''",
 "ALTER TABLE event_acts ADD COLUMN title_start INTEGER",
 "ALTER TABLE event_acts ADD COLUMN title_end INTEGER",
 "ALTER TABLE event_acts ADD COLUMN featured_image INTEGER NOT NULL DEFAULT 0 CHECK(featured_image IN (0,1))",
 "CREATE UNIQUE INDEX IF NOT EXISTS idx_one_featured_image_act ON event_acts(event_id) WHERE featured_image=1",
 "CREATE INDEX IF NOT EXISTS idx_event_acts_artist ON event_acts(artist_id)",
 '''CREATE TABLE IF NOT EXISTS event_edit_history(id INTEGER PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE RESTRICT,
    revision_before INTEGER, revision_after INTEGER NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('created','updated')),
    before_json TEXT,after_json TEXT NOT NULL,actor TEXT NOT NULL,
    changed_at_utc TEXT NOT NULL)''',
 "CREATE INDEX IF NOT EXISTS idx_event_edit_history_event ON event_edit_history(event_id,id)",
]

def migrate(db:sqlite3.Connection)->bool:
    version=db.execute('PRAGMA user_version').fetchone()[0]
    if version in (3,4,5,6,7,8,9,10,11,12,13):return False
    if version!=2:raise RuntimeError(f'Event schema upgrade requires schema 2, found {version}')
    if db.in_transaction:raise RuntimeError('Migration requires no open transaction')
    db.execute('BEGIN IMMEDIATE')
    try:
        for sql in STEPS:db.execute(sql)
        db.execute('INSERT INTO schema_migrations(version,applied_at_utc,description) VALUES (?,?,?)',
                   (3,utc_now(),'Event-specific media, ordered performer links and title mentions, audited edits'))
        db.execute('PRAGMA user_version=3')
        db.commit()
    except Exception:
        db.rollback();raise
    return True


def url(value):
    """Only validated HTTP(S) URLs are permitted for click-through links/images."""
    s=str(value or '').strip()
    if not s or len(s)>2048 or any(ord(c)<32 or ord(c)==127 for c in s) or '\\' in s:return ''
    try:
        p=urlsplit(s)
        if p.scheme not in ('https','http') or not p.hostname or p.username or p.password or p.port==0:return ''
        return s
    except (ValueError,UnicodeError):return ''


def validated_url(value,label):
    s=str(value or '').strip()
    if s and not url(s):raise ValueError(f'{label} must be an http:// or https:// URL (maximum 2048 characters)')
    return s


def require_text(value,maxlen,label,required=False):
    s=str(value or '').strip()
    if len(s)>maxlen or (required and not s) or '\x00' in s:
        raise ValueError(f'{label}: invalid or too long (limit {maxlen})')
    return s


def exact_mention(title,name):
    matches=list(re.finditer(r'(?<!\w)'+re.escape(name)+r'(?!\w)',title,re.I))
    if len(matches)!=1:
        raise ValueError(f'Cannot link "{name}" in title: found {len(matches)} exact occurrences. Edit title/name, or uncheck "Link in title".')
    return matches[0].span()


def validate(db,data):
    title=require_text(data.get('title'),300,'Event title',True)
    date=require_text(data.get('date'),10,'Date',True)
    try:
        d=dt.date.fromisoformat(date)
        if d.isoformat()!=date or not (1900<=d.year<=2200):raise ValueError
    except ValueError:raise ValueError('Date must be YYYY-MM-DD') from None
    typ=data.get('type','ordinary')
    if typ not in EVENT_TYPES:raise ValueError('Invalid event type')
    start=require_text(data.get('start_time'),5,'Start time')
    end=require_text(data.get('end_time'),5,'End time')
    for label,t in (('Start',start),('End',end)):
        if t and not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',t):raise ValueError(f'{label} time must be HH:MM in 24-hour format')
    venue_id=require_text(data.get('venue_id'),80,'Venue ID')
    if venue_id and not db.execute('SELECT 1 FROM venues WHERE id=?',(venue_id,)).fetchone():
        raise ValueError('Selected venue was not found')
    venue=require_text(data.get('venue'),200,'Venue name')
    mode=data.get('image_preference','auto')
    if mode not in IMAGE_MODES:raise ValueError('Invalid thumbnail choice')
    raw=data.get('acts',[])
    if not isinstance(raw,list) or len(raw)>MAX_ACTS:raise ValueError(f'Maximum {MAX_ACTS} acts')
    acts=[];mentions=[];featured=0
    for i,item in enumerate(raw):
        if not isinstance(item,dict):raise ValueError('Invalid act')
        name=require_text(item.get('name'),200,'Artist name')
        artist_id=require_text(item.get('artist_id'),80,'Artist ID')
        override=validated_url(item.get('link_override'),'Artist link override')
        if not name:
            if artist_id or override or item.get('title_link') or item.get('featured'):
                raise ValueError(f'Act {i+1} has metadata but no name')
            continue
        if artist_id and not db.execute('SELECT 1 FROM artists WHERE id=?',(artist_id,)).fetchone():
            raise ValueError(f'Unknown artist ID for act {i+1}')
        span=exact_mention(title,name) if item.get('title_link') else (None,None)
        if span[0] is not None:mentions.append((span[0],span[1],name))
        fav=bool(item.get('featured'));featured+=int(fav)
        acts.append({'id':require_text(item.get('id'),80,'Act ID'), 'name':name,'artist_id':artist_id or None,
                     'url':override,'start':span[0],'end':span[1], 'featured':int(fav),'position':len(acts)+1})
    if featured>1:raise ValueError('Only one act may be chosen as featured')
    mentions.sort()
    for (_,b,n),(c,_,m) in zip(mentions,mentions[1:]):
        if c<b:raise ValueError(f'Overlapping title links: {n}, {m}')
    return {'title':title,'date':date,'type':typ,'start':start or None,'end':end or None,
            'venue':venue,'venue_id':venue_id or None,'event_url':validated_url(data.get('event_url'),'Event link'),
            'artwork_url':validated_url(data.get('artwork_url'),'Event artwork link'),
            'image_preference':mode,'description':require_text(data.get('description'),5000,'Description'),
            'acts':acts}


def get_event(db,id):
    old=db.row_factory;db.row_factory=sqlite3.Row
    try:
        row=db.execute('SELECT * FROM events WHERE id=?',(id,)).fetchone()
        if row is None:return None
        result=dict(row)
        if db.execute('PRAGMA user_version').fetchone()[0]>=9:
            # Retired imported combined-bill rows are historical titles, not an
            # artist link/image source for a new public event card.
            query='''SELECT ea.*,COALESCE(NULLIF(c.display_name,''),NULLIF(a.display_name,''),a.original_name) AS artist_name,
              CASE WHEN a.catalog_status='legacy_lineup' OR (a.kind_hint='possible_event' AND a.research_status='not_applicable') THEN '' ELSE COALESCE(NULLIF(c.website_url,''),a.website_url) END AS artist_url,
              CASE WHEN a.catalog_status='legacy_lineup' THEN '' ELSE COALESCE(NULLIF(c.image_url,''),a.image_url) END AS artist_image,
              CASE WHEN a.catalog_status='legacy_lineup' THEN '' ELSE COALESCE(NULLIF(c.image_filename,''),a.image_filename) END AS artist_image_filename
              FROM event_acts ea LEFT JOIN artists a ON ea.artist_id=a.id
              LEFT JOIN artist_identity_redirects r ON r.source_artist_id=ea.artist_id
              LEFT JOIN artists c ON c.id=r.canonical_artist_id
              WHERE event_id=? ORDER BY position'''
        elif db.execute('PRAGMA user_version').fetchone()[0]>=8:
            query='''SELECT ea.*,COALESCE(NULLIF(c.display_name,''),NULLIF(a.display_name,''),a.original_name) AS artist_name,
              COALESCE(NULLIF(c.website_url,''),a.website_url) AS artist_url,
              COALESCE(NULLIF(c.image_url,''),a.image_url) AS artist_image,
              COALESCE(NULLIF(c.image_filename,''),a.image_filename) AS artist_image_filename
              FROM event_acts ea LEFT JOIN artists a ON ea.artist_id=a.id
              LEFT JOIN artist_identity_redirects r ON r.source_artist_id=ea.artist_id
              LEFT JOIN artists c ON c.id=r.canonical_artist_id
              WHERE event_id=? ORDER BY position'''
        elif db.execute('PRAGMA user_version').fetchone()[0]>=7:
            query='''SELECT ea.*,COALESCE(NULLIF(c.display_name,''),NULLIF(a.display_name,''),a.original_name) AS artist_name,
              COALESCE(NULLIF(c.website_url,''),a.website_url) AS artist_url,
              COALESCE(NULLIF(c.image_url,''),a.image_url) AS artist_image
              FROM event_acts ea LEFT JOIN artists a ON ea.artist_id=a.id
              LEFT JOIN artist_identity_redirects r ON r.source_artist_id=ea.artist_id
              LEFT JOIN artists c ON c.id=r.canonical_artist_id
              WHERE event_id=? ORDER BY position'''
        else:
            query='''SELECT ea.*,a.original_name AS artist_name,a.website_url AS artist_url,a.image_url AS artist_image
              FROM event_acts ea LEFT JOIN artists a ON ea.artist_id=a.id
              WHERE event_id=? ORDER BY position'''
        result['acts']=[dict(a) for a in db.execute(query,(id,))]
        return result
    finally:db.row_factory=old


def snapshot(db,id):
    event=get_event(db,id)
    if event:
        for act in event['acts']:
            for name in ('artist_name','artist_url','artist_image','artist_image_filename'):act.pop(name,None)
    return event


def archive_act_reviews(db,act_ids,before):
    """Retain superseded match actions in event history before removing acts.

    Their original IDs remain reserved, and old undo handles cannot affect a
    different match. Call only inside the transaction writing before_json.
    """
    if not act_ids or db.execute('PRAGMA user_version').fetchone()[0]<6:
        return
    for aid in act_ids:
        cur=db.execute('SELECT * FROM artist_review_actions WHERE act_id=?',(aid,))
        rows=[dict(zip((d[0] for d in cur.description),row)) for row in cur.fetchall()]
        if rows:
            before.setdefault('_archived_artist_review_actions',[]).extend(rows)
            db.execute('DELETE FROM artist_review_actions WHERE act_id=?',(aid,))


def next_artist_review_action_id(db):
    current=db.execute('SELECT COALESCE(MAX(id),0) FROM artist_review_actions').fetchone()[0]
    archived=db.execute("""SELECT COALESCE(MAX(CAST(json_extract(a.value,'$.id') AS INTEGER)),0)
        FROM event_edit_history h, json_each(h.before_json,'$._archived_artist_review_actions') a
        WHERE h.before_json IS NOT NULL AND json_valid(h.before_json)""").fetchone()[0]
    return max(current,archived)+1


def save(db,data,event_id='',revision=0,actor='local_user'):
    if db.execute('PRAGMA user_version').fetchone()[0] not in (3,4,5,6,7,8,9,10,11,12,13):raise RuntimeError('Run upgrade-events first')
    fields=validate(db,data)
    before=snapshot(db,event_id) if event_id else None
    if event_id and not before:raise ValueError('Unknown event')
    if before and before['revision']!=revision:raise ValueError('Event has changed since opening; reload and retry')
    if not before and revision!=0:raise ValueError('Invalid revision')
    old_ids={a['id'] for a in before['acts']} if before else set()
    submitted=[a['id'] for a in fields['acts'] if a['id']]
    if len(submitted)!=len(set(submitted)) or set(submitted)-old_ids:
        raise ValueError('Invalid or duplicate event act ID')
    event_id=event_id or str(uuid.uuid4())
    new_revision=revision+1;now=utc_now()
    with db:
        if before:
            result=db.execute('''UPDATE events SET title=?,event_date=?,venue_id=?,advertised_venue=?,
              start_time=?,end_time=?,event_type_json=?,description=?,event_url=?,artwork_url=?,
              image_preference=?,revision=?,updated_at_utc=? WHERE id=? AND revision=?''',
              (fields['title'],fields['date'],fields['venue_id'],fields['venue'],fields['start'],fields['end'],
               json.dumps([fields['type']]),fields['description'],fields['event_url'],fields['artwork_url'],
               fields['image_preference'],new_revision,now,event_id,revision))
            if result.rowcount!=1:raise ValueError('Concurrent edit, reload before saving')
            db.execute('UPDATE event_acts SET position=position+1000,featured_image=0 WHERE event_id=?',(event_id,))
        else:
            db.execute('''INSERT INTO events(id,title,event_date,venue_id,advertised_venue,start_time,end_time,
              event_type_json,description,research_status,created_at_utc,event_url,artwork_url,image_preference,
              revision,updated_at_utc) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
              (event_id,fields['title'],fields['date'],fields['venue_id'],fields['venue'],fields['start'],fields['end'],
               json.dumps([fields['type']]),fields['description'],'unreviewed',now,
               fields['event_url'],fields['artwork_url'],fields['image_preference'],new_revision,now))
        keep=set()
        for a in fields['acts']:
            act_id=a['id'] or str(uuid.uuid4());keep.add(act_id)
            args=(a['position'],a['name'],a['artist_id'],a['url'],a['start'],a['end'],a['featured'])
            if a['id']:
                db.execute('''UPDATE event_acts SET position=?,advertised_name=?,artist_id=?,link_override=?,
                   title_start=?,title_end=?,featured_image=? WHERE id=? AND event_id=?''',args+(act_id,event_id))
            else:
                db.execute('''INSERT INTO event_acts(event_id,id,position,advertised_name,artist_id,link_override,
                   title_start,title_end,featured_image) VALUES(?,?,?,?,?,?,?,?,?)''',
                   (event_id,act_id,*args))
        archive_act_reviews(db,old_ids-keep,before)
        for stale in old_ids-keep:
            db.execute('DELETE FROM event_acts WHERE id=? AND event_id=?',(stale,event_id))
        after=snapshot(db,event_id)
        db.execute('''INSERT INTO event_edit_history(event_id,revision_before,revision_after,action,
          before_json,after_json,actor,changed_at_utc) VALUES(?,?,?,?,?,?,?,?)''',
          (event_id,revision if before else None,new_revision,'updated' if before else 'created',
           json.dumps(before,ensure_ascii=False) if before else None,
           json.dumps(after,ensure_ascii=False),actor,now))
    return {'id':event_id,'revision':new_revision}


def act_url(act):
    return url(act.get('link_override')) or url(act.get('artist_url'))


def image_for(event,venue_image=''):
    """Event poster wins by default; ordered/featured act, then venue, then placeholder."""
    mode=event.get('image_preference') or 'auto'
    if mode=='none':return ('placeholder','')
    poster=url(event.get('artwork_url'))
    if event.get('artwork_filename'):
        from .media_assets import image_url
        poster=image_url(event['artwork_filename'])
    asset=event.get('artwork_asset_path') or ''
    if not poster and asset.startswith('images/') and '..' not in asset.split('/'):
        poster=asset
    ordered=sorted(event.get('acts',[]),key=lambda a:(not a.get('featured_image'),a.get('position',0)))
    def artist_image():
        for a in ordered:
            if a.get('artist_image_filename'):
                from .media_assets import image_url
                return ('artist: '+a['advertised_name'],image_url(a['artist_image_filename']))
            link=url(a.get('artist_image'))
            if link:return ('artist: '+a['advertised_name'],link)
        return None
    def venue():return ('venue',venue_image) if venue_image and (url(venue_image) or venue_image.startswith('/media/thumbnail/')) else None
    if mode in ('auto','event') and poster:return ('event',poster)
    if mode in ('auto','event','artist'):
        found=artist_image()
        if found:return found
    if mode in ('auto','event','artist','venue'):
        found=venue()
        if found:return found
    return ('placeholder','')


def escaped(x):return html.escape(str(x if x is not None else ''),quote=True)


def linked_title(event):
    """No automatic string replacement. Only stored explicit exact spans create links."""
    title=event['title'];out=[];cursor=0
    mentions=sorted((a for a in event.get('acts',[]) if a.get('title_start') is not None and a.get('title_end') is not None),
                    key=lambda a:a['title_start'])
    for act in mentions:
        begin,end=act['title_start'],act['title_end']
        if not (cursor<=begin<end<=len(title)) or title[begin:end].casefold()!=act['advertised_name'].casefold():continue
        out.append(escaped(title[cursor:begin]));label=escaped(title[begin:end]);link=act_url(act)
        out.append(f'<a href="{escaped(link)}" target="_blank" rel="noopener noreferrer">{label}</a>' if link else label)
        cursor=end
    out.append(escaped(title[cursor:]))
    return ''.join(out)


def search_artists(db,query,limit=18):
    query=str(query or '').strip()[:100]
    if len(query)<2:return []
    token=query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
    sql="""SELECT id,original_name,display_name,website_url,kind_hint FROM artists
      WHERE (original_name LIKE ? ESCAPE '\\' OR display_name LIKE ? ESCAPE '\\')"""
    if db.execute('PRAGMA user_version').fetchone()[0]>=9:sql+=" AND catalog_status='active'"
    sql+=' ORDER BY CASE WHEN original_name=? COLLATE NOCASE THEN 0 ELSE 1 END,LENGTH(original_name) LIMIT ?'
    return [dict(zip(('id','name','display_name','website','kind'),r)) for r in db.execute(sql,
      ('%'+token+'%','%'+token+'%',query,limit))]


def search_venues(db,query,limit=15):
    query=str(query or '').strip()[:100]
    if len(query)<2:return []
    token=query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
    return [dict(zip(('id','name','display_name'),r)) for r in db.execute('''
      SELECT id,source_name,display_name FROM venues
      WHERE source_name LIKE ? ESCAPE '\\' OR display_name LIKE ? ESCAPE '\\'
      ORDER BY display_name LIMIT ?''',('%'+token+'%','%'+token+'%',limit))]


def upgrade(project_root):
    """Safe one-time migration plus restorable before/after SQLite backups."""
    import datetime as dt
    from pathlib import Path
    from . import storage
    root=Path(project_root).resolve()
    path=root/'instance'/'db'/'hendomusic.sqlite3'
    if not path.is_file():raise FileNotFoundError(f'Manager database not found: {path}')
    backups=root/'instance'/'backups'
    reports=root/'instance'/'reports'
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    before=backups/f'hendomusic_event_patch_before_{stamp}.sqlite3'
    after=backups/f'hendomusic_event_patch_after_{stamp}.sqlite3'
    with storage.open_database(path) as db:
        storage.integrity_check(db)
        version=db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (2,3,4,5,6,7,8,9,10,11,12,13):raise RuntimeError(f'Expected database schema 2–4, found {version}')
        storage.backup_database(db,before)
        changed=migrate(db)
        integrity=storage.integrity_check(db)
        storage.backup_database(db,after)
        summary={'phase':'event_links_and_artwork_v3','updated_at_utc':utc_now(),
                 'database_path':str(path),'schema_version':db.execute('PRAGMA user_version').fetchone()[0],'migration_applied':changed,
                 'events':db.execute('SELECT count(*) FROM events').fetchone()[0],
                 'event_acts':db.execute('SELECT count(*) FROM event_acts').fetchone()[0],
                 'artists':db.execute('SELECT count(*) FROM artists').fetchone()[0],
                 'venues':db.execute('SELECT count(*) FROM venues').fetchone()[0],
                 'integrity':integrity,'backup_before':str(before),'backup_after':str(after)}
    reports.mkdir(parents=True,exist_ok=True)
    report=reports/f'event_patch_{stamp}.json'
    report.write_text(json.dumps(summary,indent=2)+'\n',encoding='utf-8')
    summary['report_path']=str(report)
    return summary

# Fuzzy review suggestions follow substring matches. No catalog links are changed.
_search_artists_substring = search_artists
_search_venues_substring = search_venues


def _fuzzy_review_candidates(db, kind, query, limit, excluded):
    import difflib
    from .canonical import normalize_name
    stop = {'with', 'live', 'music', 'the', 'band', 'from', 'show'}
    words = [w for w in normalize_name(query).split() if len(w) >= 4 and w not in stop]
    if not words:
        return []
    if kind == 'artist':
        columns = 'id,original_name,display_name,website_url,kind_hint'
        table = 'artists'
        namefield = 'original_name'
        keys = ('id','name','display_name','website','kind')
    else:
        columns = 'id,source_name,display_name'
        table = 'venues'
        namefield = 'source_name'
        keys = ('id','name','display_name')
    options = {}
    for word in words[:4]:
        escaped = word.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
        sql = f"SELECT {columns} FROM {table} WHERE {namefield} LIKE ? ESCAPE '\\'"
        if kind=='artist' and db.execute('PRAGMA user_version').fetchone()[0]>=9:
            sql += " AND catalog_status='active'"
        sql += ' LIMIT 220'
        for row in db.execute(sql,('%'+escaped+'%',)):
            if row[0] not in excluded:
                options[row[0]] = dict(zip(keys,row))
        if options:
            break
    key = normalize_name(query)
    scored=[]
    for item in options.values():
        score = difflib.SequenceMatcher(None,key,normalize_name(item['name'])).ratio()
        if score >= .70:
            scored.append((score,item))
    scored.sort(key=lambda item:(-item[0],len(item[1]['name'])))
    return [item for _,item in scored[:limit]]


def _canonical_search(db,kind,query,limit):
    from .finalize_legacy import redirects,resolve
    mapping=redirects(db,kind)
    substring=_search_artists_substring if kind=='artist' else _search_venues_substring
    if not mapping:
        found=substring(db,query,limit)
        if len(found)>=limit or len(str(query).strip())<4:return found
        return found+_fuzzy_review_candidates(db,kind,query,limit-len(found),{v['id'] for v in found})
    if len(str(query or '').strip())<2:return []
    # Look up the source spelling, but return only the canonical record.
    raw=substring(db,query,max(200,limit*10))
    raw+=_fuzzy_review_candidates(db,kind,query,max(80,limit*4),{v['id'] for v in raw})
    out=[];seen=set()
    for item in raw:
        aid=resolve(mapping,item['id'])
        if aid in seen:continue
        if kind=='artist':
            row=db.execute("SELECT id,original_name,display_name,website_url,kind_hint FROM artists WHERE id=? AND catalog_status='active'",(aid,)).fetchone()
            keys=('id','name','display_name','website','kind')
        else:
            row=db.execute('SELECT id,source_name,display_name FROM venues WHERE id=?',(aid,)).fetchone()
            keys=('id','name','display_name')
        if not row:continue
        seen.add(aid);out.append(dict(zip(keys,row)))
        if len(out)>=limit:break
    return out


def search_artists(db,query,limit=18):
    return _canonical_search(db,'artist',query,limit)


def search_venues(db,query,limit=15):
    return _canonical_search(db,'venue',query,limit)
