"""Read-only static website publisher. Builds from a consistent database snapshot."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import sqlite3
from urllib.parse import unquote, urlsplit
import uuid
import zipfile

from . import event_extension, site_settings, site_theme, configuration
from .media_assets import asset_path, valid_filename, legacy_image_filename

VERSION = '0.3.2'
SITE_SOURCE = Path(__file__).resolve().parent.parent / 'public_site'
IMAGE_TYPES = {'.jpg', '.jpeg', '.png', '.webp', '.avif'}


def safe_url(value):
    return event_extension.url(value)


def _validate_root(root):
    root = Path(root).resolve()
    db_file = root / 'instance' / 'db' / 'hendomusic.sqlite3'
    if not db_file.is_file():
        raise FileNotFoundError('Manager database not found: ' + str(db_file))
    return root, db_file


def _image_reference(root, image_filename='', legacy_url=''):
    """Prefer a locally available media filename; allow rare external image URLs."""
    if image_filename:
        try:
            name = valid_filename(image_filename, allow_empty=False)
            src = asset_path(root, name)
            if src:
                return ('local', name, src)
        except ValueError:
            pass
    if legacy_url:
        name = legacy_image_filename(legacy_url,configuration.load(root))
        if name:
            src = asset_path(root, name)
            if src:
                return ('local', name, src)
        external = safe_url(legacy_url)
        if external:
            # Images hosted outside the original media tree are intentionally
            # not fetched by the publisher. They remain external references.
            return ('external', external, None)
    return None


def _stage_image(candidate, copied, out_img, warnings):
    """Copy a candidate once into this release, or retain an external URL."""
    if not candidate:
        return None
    mode, name, src = candidate
    if mode == 'external':
        warnings.add('external_image_reference')
        return name
    if name not in copied:
        digest = hashlib.sha256(src.read_bytes()).hexdigest()[:12]
        stem = re.sub('[^a-zA-Z0-9_-]', '_', Path(name).stem)[:55] or 'image'
        target = f'{stem}_{digest}{src.suffix.lower()}'
        if not (out_img / target).exists():
            shutil.copy2(src, out_img / target)
        copied[name] = target
    return 'images/' + copied[name]


def _pick_image(root, event, venue, copied, out_img, warnings):
    event_pic = _image_reference(root, event.get('artwork_filename'), event.get('artwork_url'))
    acts = sorted(event.get('acts', []), key=lambda a: (not a.get('featured_image'), a.get('position', 0)))
    artist_pics = [_image_reference(root, a.get('artist_image_filename'), a.get('artist_image')) for a in acts]
    venue_pic = _image_reference(root, venue.get('image_filename'), venue.get('image_url')) if venue else None
    mode = event.get('image_preference') or 'auto'
    if mode == 'none':
        return ('images/hendomusic-logo.png', 'placeholder')
    if mode == 'venue':
        ordered = [('venue', venue_pic)]
    elif mode == 'artist':
        ordered = [('artist', p) for p in artist_pics] + [('venue', venue_pic)]
    else:
        ordered = [('event', event_pic)] + [('artist', p) for p in artist_pics] + [('venue', venue_pic)]
    for kind, candidate in ordered:
        published = _stage_image(candidate, copied, out_img, warnings)
        if published:
            return (published, kind)
    return ('images/hendomusic-logo.png', 'placeholder')


def _artist_slides(root, event, primary, image_source, copied, out_img, warnings):
    """Rotating artwork only when artists are the chosen image source.

    Respect bespoke event posters and explicit venue/none image preference.
    Require two distinct images; no performer data or links are altered.
    """
    if image_source != 'artist':
        return []
    acts = sorted(event.get('acts', []), key=lambda a: (not a.get('featured_image'), a.get('position', 0)))
    if len(acts) < 2:
        return []
    slides = [primary]
    for act in acts:
        candidate = _image_reference(root, act.get('artist_image_filename'), act.get('artist_image'))
        published = _stage_image(candidate, copied, out_img, warnings)
        if published and published not in slides:
            slides.append(published)
    return slides if len(slides) >= 2 else []


def _venue(db, raw_id):
    if not raw_id: return {}
    canonical_id = raw_id
    seen = set()
    while canonical_id not in seen:
        seen.add(canonical_id)
        row = db.execute('SELECT canonical_venue_id FROM venue_redirects WHERE source_venue_id=?',(canonical_id,)).fetchone()
        if not row: break
        canonical_id = row[0]
    row = db.execute('SELECT * FROM venues WHERE id=?',(canonical_id,)).fetchone()
    return dict(row) if row else {}


def _genres(db, acts):
    values = []
    for a in acts:
        aid = a.get('artist_id')
        if not aid: continue
        resolved = db.execute('SELECT canonical_artist_id FROM artist_identity_redirects WHERE source_artist_id=?',(aid,)).fetchone()
        if resolved: aid = resolved[0]
        info = db.execute('SELECT style_text,catalog_status,kind_hint,research_status FROM artists WHERE id=?',(aid,)).fetchone()
        if not info or info['catalog_status'] == 'legacy_lineup' or (info['kind_hint']=='possible_event' and info['research_status']=='not_applicable'): continue
        for item in re.split(r'\s*[,;/]\s*',info['style_text'] or ''):
            item=item.strip()
            if item and item.casefold() not in [x.casefold() for x in values]:
                values.append(item[:65])
    return values[:12]


def _title_parts(event,acts):
    """Only insert artist hyperlinks where explicitly recorded; never fuzzy substitute."""
    title=event['title']
    pieces=[];cursor=0
    mentions=sorted((a for a in acts if a.get('title_start') is not None and a.get('title_end') is not None),key=lambda a:a['title_start'])
    for a in mentions:
        first,last=a['title_start'],a['title_end']
        if not (isinstance(first,int) and isinstance(last,int) and cursor<=first<last<=len(title)):continue
        if title[first:last].casefold() != a['advertised_name'].casefold():continue
        if first>cursor:pieces.append({'text':title[cursor:first]})
        pieces.append({'text':title[first:last],'url':safe_url(a.get('link_override') or a.get('artist_url'))})
        cursor=last
    if cursor<len(title):pieces.append({'text':title[cursor:]})
    # Standalone artist title: use their link even when a title span wasn't set.
    if len(pieces)==1 and len(acts)==1 and title.casefold().strip()==acts[0]['advertised_name'].casefold().strip():
        pieces[0]['url']=safe_url(acts[0].get('link_override') or acts[0].get('artist_url'))
    return pieces or [{'text':title}]


def _event_dict(db, root, raw_event, copied, image_dir, warnings):
    event=event_extension.get_event(db,raw_event['id'])
    if not event:raise RuntimeError('Event unexpectedly disappeared during export')
    venue=_venue(db,event.get('venue_id'))
    acts=[]
    for item in event.get('acts',[]):
        acts.append({
            'name':item.get('advertised_name') or '',
            'url':safe_url(item.get('link_override')) or safe_url(item.get('artist_url')),
            'position':item.get('position') or 0,
            'title_start':item.get('title_start'), 'title_end':item.get('title_end'),
            'featured_image':bool(item.get('featured_image')),
            'artist_id':item.get('artist_id'),
            'artist_image_filename':item.get('artist_image_filename') or '',
            'artist_image':item.get('artist_image') or '',
        })
    picture,image_source=_pick_image(root,event,venue,copied,image_dir,warnings)
    image_slides=_artist_slides(root,event,picture,image_source,copied,image_dir,warnings)
    style=_genres(db,acts)
    venue_name=(venue.get('display_name') or venue.get('source_name') or event.get('advertised_venue') or '').strip()
    for a in acts:
        a.pop('artist_image_filename',None);a.pop('artist_image',None)
        a.pop('artist_id',None);a.pop('title_start',None);a.pop('title_end',None)
    # Matching supplies metadata and links, never a replacement for advertised billing.
    title_parts=_title_parts(event,event.get('acts',[]))
    return {'id':event['id'],'title':event['title'],'advertised_title':event['title'],
            'title_parts':title_parts,
            'date':event['event_date'],'start':event.get('start_time') or '',
            'end':event.get('end_time') or '', 'type':_type(event),
            'venue':venue_name,'town':(venue.get('town') or '').strip(),
            'venue_url':safe_url(venue.get('website_url')),
            'maps_url':safe_url(venue.get('maps_url')),
            'event_url':safe_url(event.get('event_url')),
            'description':(event.get('description') or '').strip()[:1500],
            'genres':style,'acts':acts,'image':picture,'image_source':image_source,
            'image_slides':image_slides,
            'review_state':raw_event['review_state']}


def _type(event):
    try:
        tags=json.loads(event.get('event_type_json') or '[]')
        if isinstance(tags,list) and tags:return str(tags[0])
    except (TypeError,ValueError):pass
    return 'ordinary'


def _atomic_write(path,data:bytes):
    tmp=path.with_name('.'+path.name+'.'+uuid.uuid4().hex[:8]+'.tmp')
    try:
        with open(tmp,'xb') as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,path)
    finally:
        if tmp.exists():tmp.unlink()


def export(root, workspace_id=None, output_dir=None):
    """Produce a complete, versioned static website, without modifying the DB."""
    root,db_path=_validate_root(root)
    if not SITE_SOURCE.is_dir():raise RuntimeError('Missing public_site assets; verify the application installation')
    if output_dir is None:
        stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
        output_dir=root/'instance'/'publications'/f'hm_site_{stamp}_workspace{workspace_id or "latest"}'
    output_dir=Path(output_dir).resolve()
    if output_dir.exists():raise ValueError(f'Output directory already exists: {output_dir}. Choose a new directory.')
    # Avoid building into frozen legacy data or the database directory.
    for forbidden in (root/'OldSiteData',root/'instance/db',root/'manager',root/'plugins'):
        if output_dir==forbidden.resolve() or forbidden.resolve() in output_dir.parents:
            raise ValueError('Output directory cannot be inside protected source/database folders')
    con=sqlite3.connect(f'file:{db_path.as_posix()}?mode=ro',uri=True,timeout=30)
    con.row_factory=sqlite3.Row
    try:
        con.execute('PRAGMA query_only=ON')
        con.execute('BEGIN')  # stable read-only snapshot across all event/media lookups
        if con.execute('PRAGMA user_version').fetchone()[0] not in (11,12,13):
            raise ValueError('Publisher requires Manager schema 11 through 13.')
        if con.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise RuntimeError('Database integrity check failed')
        if workspace_id is None:
            workspace=con.execute('SELECT * FROM workspaces ORDER BY id DESC LIMIT 1').fetchone()
        else:
            workspace=con.execute('SELECT * FROM workspaces WHERE id=?',(int(workspace_id),)).fetchone()
        if not workspace:raise ValueError('No workspace found in database')
        wid=workspace['id']
        rows=con.execute('''SELECT e.id,we.review_state FROM workspace_events we JOIN events e ON e.id=we.event_id
            WHERE we.workspace_id=? AND e.event_date BETWEEN ? AND ? AND we.review_state!='excluded'
              AND NOT EXISTS (SELECT 1 FROM event_reconciliations r WHERE r.absorbed_event_id=e.id AND r.reversed_at_utc IS NULL)
            ORDER BY e.event_date,CASE WHEN e.start_time IS NULL THEN 1 ELSE 0 END,e.start_time,e.title''',
            (wid,workspace['start_date'],workspace['end_date'])).fetchall()
        out_img=output_dir/'images'
        out_img.mkdir(parents=True,exist_ok=False)
        copied={};warnings=set()
        events=[_event_dict(con,root,dict(row),copied,out_img,warnings) for row in rows]
        # Publication-only configuration; no database writes or DB schema change.
        config = site_settings.load(root)
        announced = dict(config['announcement'])
        flyer_name = announced.pop('image_filename', '')
        flyer_public = ''
        if announced['enabled'] and flyer_name:
            flyer_source = site_settings.image_path(root, flyer_name)
            if flyer_source is not None:
                flyer_public = 'images/' + flyer_name
                shutil.copy2(flyer_source, out_img / flyer_name)
            else:
                warnings.add('announcement_image_missing')
        announced['image'] = flyer_public
        if not (announced['text'] or announced['image']):
            announced['enabled'] = False
        # Always publish an explicit inactive record (in both JSON and JS),
        # without leaking the old draft. Keep the private draft for next time.
        if not announced['enabled']:
            announced = {'enabled': False, 'text': '', 'url': '', 'image': ''}
        public_settings = {'schema_version': 1, 'announcement': announced}
        excluded=con.execute("SELECT COUNT(*) FROM workspace_events WHERE workspace_id=? AND review_state='excluded'",(wid,)).fetchone()[0]
        open_reviews=sum(1 for r in rows if r['review_state']=='needs_review')
        branding=site_theme.branding(SITE_SOURCE,root)
        meta={'schema_version':1,'site_name':branding['site_name'],'generated_at_utc':dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds'),
              'workspace_id':wid,'start_date':workspace['start_date'],'end_date':workspace['end_date'],
              'timezone':workspace['timezone'],'events':events}
        site_theme.copy_assets(SITE_SOURCE,root,output_dir)
        shutil.copy2(SITE_SOURCE/'site.js',output_dir/'site.js')
        _atomic_write(output_dir/'site.css',site_theme.stylesheet(SITE_SOURCE,root).encode('utf8'))
        # Version site assets when their contents change; public upload layout stays intact.
        index_html=site_theme.render(SITE_SOURCE,root,branding)
        for filename in ('site.js','site.css'):
            version=hashlib.sha256((output_dir/filename).read_bytes()).hexdigest()[:16]
            index_html=index_html.replace('"'+filename+'"','"'+filename+'?v='+version+'"')
        _atomic_write(output_dir/'index.html',index_html.encode('utf8'))
        _atomic_write(output_dir/'site-settings.json',
            (json.dumps(public_settings, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
        # Dedicated script rather than innerHTML/inlined script: safe on both
        # file:// preview; hosted clients fetch the current JSON settings.
        config_json = json.dumps(public_settings, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c').replace('>', '\\u003e').replace('\u2028', '\\u2028').replace('\u2029', '\\u2029')
        _atomic_write(output_dir/'site-settings.js',
            ('window.HENDO_SITE_SETTINGS=' + config_json + ';\n').encode('utf-8'))
        _atomic_write(output_dir/'events.json',(json.dumps(meta,ensure_ascii=False,indent=2)+'\n').encode('utf-8'))
        # Offline file:// preview where fetch(events.json) is blocked. The hosted
        # site continues loading events.json first.
        _atomic_write(output_dir/'events-data.js',('window.HENDO_OFFLINE_EVENTS='+json.dumps(meta,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')+';\n').encode('utf-8'))
        report={'publisher_version':VERSION,'workspace_id':wid,'range':[workspace['start_date'],workspace['end_date']],
            'events_exported':len(events),'excluded_events':excluded,'review_needed_included':open_reviews,
            'local_images_copied':len(set(copied.values())),'announcement_enabled':announced['enabled'],'announcement_image_copied':bool(flyer_public),'warnings':sorted(warnings),'output_directory':str(output_dir),
            'preview':str(output_dir/'index.html'),'database_modified':False}
        archive=output_dir.with_suffix('.zip')
        if archive.exists():raise ValueError(f'Archive output already exists: {archive}')
        report['archive_path']=str(archive)
        _atomic_write(output_dir/'publication-report.json',(json.dumps(report,indent=2)+'\n').encode('utf8'))
        with zipfile.ZipFile(archive,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as bundle:
            for file in sorted(output_dir.rglob('*')):
                if file.is_file():bundle.write(file,file.relative_to(output_dir).as_posix())
        return report
    except Exception:
        # A partially generated directory is not a valid publication.
        if output_dir.exists():shutil.rmtree(output_dir)
        raise
    finally:con.close()


def latest_publication(root):
    """Return the last generated directory, but only from our output tree."""
    root = Path(root).resolve()
    base = (root/'instance/publications').resolve()
    pointer=base/'latest.txt'
    if not pointer.is_file():return None
    try:
        name=pointer.read_text('utf8').strip()
        if not name or '/' in name or "\\" in name or name.startswith('.'):return None
        folder=(base/name).resolve()
        return folder if folder.is_dir() and folder.parent==base else None
    except (OSError,UnicodeError):return None


def remember_publication(root,report):
    root=Path(root).resolve()
    folder=Path(report['output_directory']).resolve()
    base=(root/'instance/publications').resolve()
    if folder.parent!=base:
        raise ValueError('Only managed publication packages can be used for local preview')
    base.mkdir(parents=True,exist_ok=True)
    _atomic_write(base/'latest.txt',(folder.name+'\n').encode('utf8'))
