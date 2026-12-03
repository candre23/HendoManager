"""Local Manager web interface with session CSRF protection."""
from __future__ import annotations

import html
import json
import secrets
import mimetypes
from urllib.parse import unquote
import sqlite3
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit, quote

from . import web_auth
from . import storage, navigation, quality_audit, configuration
from .canonical import mark_suggestion, phase2_status
from . import event_pages, event_extension, import_inspection_pages, import_audit_pages, event_reconciliation_pages, event_reconciliation, performer_review_pages, event_performer_workflow, catalog_metadata_pages, catalog_metadata, matching_pages, media_assets, artist_matching, legacy_lineup_retirement, artist_review_workflow, performer_triage, publish_pages, static_publisher, site_settings, agent_pages, agent_api, agent_artwork, workflow_pages, workflow_jobs, existing_artist_triage, record_recovery, sftp_publish, sftp_pages, sftp_jobs, backup_store, backup_cloud, backup_pages, backup_jobs, backup_retention
from .plugin_runner import run_plugin, write_run_report
from . import plugin_setup_jobs, plugin_groups
import datetime as dt
from pathlib import Path
from .event_import import review_event_match

PAGE_SIZE = 30
STYLE = '''
:root{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;color:#222;background:#f5f6f8}
*{box-sizing:border-box}body{max-width:1150px;margin:20px auto;padding:0 20px}
header{display:flex;justify-content:space-between;align-items:center;gap:20px;flex-wrap:wrap}
h1{font-size:1.6rem;margin:0}p{line-height:1.5}.hint{font-size:.88rem;color:#576071}
.note{padding:13px 16px;background:#fff5e5;border:1px solid #eed4a0;border-radius:8px}
.toolbar{display:flex;flex-wrap:wrap;gap:10px;margin:16px 0;align-items:end}
input,select,button{font:inherit;padding:8px 10px;border-radius:5px;border:1px solid #b4bcc6;background:white}
button{cursor:pointer}.apply{background:#253e62;color:#fff;border:0}
.stats{display:flex;flex-wrap:wrap;gap:10px;margin:15px 0}
.stat{background:white;border:1px solid #ddd;border-radius:8px;padding:10px 14px}
.match{background:white;border:1px solid #dadde2;border-radius:9px;padding:14px 16px;margin-bottom:11px}
.match-head{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:10px}
.chip{background:#eff1f3;color:#39424d;border-radius:30px;padding:4px 9px;font-size:.82rem}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:15px}
.item{background:#f8f9fa;border-radius:7px;padding:12px;overflow-wrap:anywhere}
.pair .item .prep-small-img{display:block;width:200px;height:200px;max-width:100%;max-height:200px;object-fit:contain}
.item strong{display:block;margin-bottom:6px}.item a{font-size:.82rem;display:block;overflow-wrap:anywhere}
.controls{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px;align-items:center}
.controls form{display:inline;margin:0}.controls button{font-size:.84rem}
.pager{display:flex;justify-content:space-between;margin:20px 0}.pager a{padding:8px 12px}
@media(max-width:640px){.pair{grid-template-columns:1fr}}
'''


def escape(value) -> str:
    return html.escape(str(value or ''), quote=True)


def safe_link(value: str) -> str:
    try:
        parsed=urlsplit(value)
    except ValueError:
        return ''
    if parsed.scheme not in ('https','http') or not parsed.netloc or parsed.username or parsed.password:
        return ''
    return value


def safe_local_return(value):
    value=str(value or '/')
    if (not value.startswith('/') or value.startswith('//') or any(ord(ch)<32 or ord(ch)==127 or ch=='\\' for ch in value)):
        return '/'
    parsed=urlsplit(value)
    if parsed.scheme or parsed.netloc:return '/'
    return value


def query_candidates(db: sqlite3.Connection, kind: str, status: str, search: str, page: int):
    clauses=[];args=[]
    if kind in ('artist','venue'):
        clauses.append('m.entity_type=?');args.append(kind)
    if status in ('pending','same','different','deferred'):
        clauses.append('m.status=?');args.append(status)
    # Retired legacy lineup rows stay in history, not artist-identity proposals.
    if db.execute('PRAGMA user_version').fetchone()[0]>=9:
        clauses.append("(m.entity_type!='artist' OR (a1.catalog_status='active' AND a2.catalog_status='active'))")
    if search:
        literal=search.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
        clauses.append('''(COALESCE(a1.original_name,v1.source_name) LIKE ? ESCAPE '\\'
                     OR COALESCE(a2.original_name,v2.source_name) LIKE ? ESCAPE '\\')''')
        args.extend(['%'+literal+'%']*2)
    base='''FROM match_suggestions m
       LEFT JOIN artists a1 ON m.entity_type='artist' AND a1.id=m.left_id
       LEFT JOIN artists a2 ON m.entity_type='artist' AND a2.id=m.right_id
       LEFT JOIN venues v1 ON m.entity_type='venue' AND v1.id=m.left_id
       LEFT JOIN venues v2 ON m.entity_type='venue' AND v2.id=m.right_id'''
    where=' WHERE '+' AND '.join(clauses) if clauses else ''
    total=db.execute('SELECT count(*) '+base+where,args).fetchone()[0]
    countpages=max(1,(total+PAGE_SIZE-1)//PAGE_SIZE)
    page=max(1,min(page,countpages))
    rows=db.execute('''SELECT m.id,m.entity_type,m.reason,m.score,m.status,
       COALESCE(a1.original_name,v1.source_name),COALESCE(a2.original_name,v2.source_name),
       COALESCE(a1.website_url,v1.website_url),COALESCE(a2.website_url,v2.website_url),
       m.left_id,m.right_id
       '''+base+where+' ORDER BY m.score DESC, m.id LIMIT ? OFFSET ?', [*args,PAGE_SIZE,(page-1)*PAGE_SIZE]).fetchall()
    return rows,total,page,countpages


def render_page(db: sqlite3.Connection, csrf: str, args: dict) -> str:
    kind=(args.get('kind') or ['all'])[0]
    status=(args.get('status') or ['pending'])[0]
    search=(args.get('q') or [''])[0][:100]
    try:page=int((args.get('page') or ['1'])[0])
    except ValueError:page=1
    rows,total,page,pages=query_candidates(db,kind,status,search,page)
    counts=phase2_status(db)
    if counts['schema_version']>=9:
        counts['counts']['artists']=db.execute("SELECT count(*) FROM artists WHERE catalog_status='active'").fetchone()[0]
        counts['suggestions_by_status']=dict(db.execute("""SELECT m.status,count(*) FROM match_suggestions m
            LEFT JOIN artists a1 ON m.entity_type='artist' AND a1.id=m.left_id
            LEFT JOIN artists a2 ON m.entity_type='artist' AND a2.id=m.right_id
            WHERE m.entity_type!='artist' OR (a1.catalog_status='active' AND a2.catalog_status='active')
            GROUP BY m.status""").fetchall())
    baseparams={'kind':kind,'status':status,'q':search}
    current_url='/identity?'+urlencode({**baseparams,'page':page})
    output=['<!doctype html><html lang="en"><head><meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            '<title>HendoMusic Manager | Artist identity review</title><style>',STYLE,'</style></head><body>',
            '<header><h1>HendoMusic Manager | Artist identity review</h1>',
            '</header>',
            '<p class="note"><strong>What does “Same identity” do?</strong> Records an identity decision for consolidation. '
            'Original records remain unchanged until consolidation. '
            'Discard obsolete combined lineups without deleting event history.</p>',
            '<p><a href="/identity/retired">Retired / discarded legacy listings (restore if needed)</a></p>',
            '<div class="stats">',
            f'<span class="stat">Active artists: {counts["counts"]["artists"]:,}</span>',
            f'<span class="stat">Venues: {counts["counts"]["venues"]:,}</span>',
            f'<span class="stat">Pending suggestions: {counts["suggestions_by_status"].get("pending",0):,}</span>',
            f'<span class="stat">Reviewed: {sum(v for k,v in counts["suggestions_by_status"].items() if k!="pending"):,}</span>',
            '</div>',
            '<form method="get" action="/identity" class="toolbar">',
            '<label>Type <select name="kind">']
    for value,label in (('all','All'),('artist','Artists'),('venue','Venues')):
        sel=' selected' if kind==value else ''
        output.append(f'<option value="{value}"{sel}>{label}</option>')
    output.append('</select></label><label>Status <select name="status">')
    for value,label in (('pending','Pending'),('same','Same identity'),('different','Different'),('deferred','Deferred'),('all','All')):
        sel=' selected' if status==value else ''
        output.append(f'<option value="{value}"{sel}>{label}</option>')
    output += ['</select></label>',f'<label>Search <input type="search" name="q" value="{escape(search)}" maxlength="100"></label>',
               '<button class="apply" type="submit">Filter</button></form>',
               f'<p class="hint">Showing {len(rows)} of {total:,} suggestions. Page {page} of {pages}.</p>']
    notice=(args.get('discard_notice') or [''])[0][:300]
    if notice:output.append('<p class="note">'+escape(notice)+'</p>')
    for rid,entity,reason,score,n1,n2,u1,u2,state,left_id,right_id in ((r[0],r[1],r[2],r[3],r[5],r[6],r[7],r[8],r[4],r[9],r[10]) for r in rows):
        output.append(f'<section class="match"><div class="match-head"><strong>{escape(entity.title())} proposal #{rid}</strong>'
                      f'<span class="chip">{escape(reason.replace("_"," "))} · {score}/100 · {escape(state)}</span></div><div class="pair">')
        for side,(name,url) in enumerate(((n1,u1),(n2,u2))):
            picture=''
            if db.execute('PRAGMA user_version').fetchone()[0]>=8:
                if entity=='artist':
                    found=db.execute('SELECT image_filename FROM artists WHERE id=?',(left_id if side==0 else right_id,)).fetchone()
                else:
                    found=db.execute('SELECT image_filename FROM venues WHERE id=?',(left_id if side==0 else right_id,)).fetchone()
                if found and found[0]:
                    from .matching_pages import image_preview
                    picture=image_preview(found[0],name)
            output.append(f'<div class="item">'+picture+f'<strong>{escape(name)}</strong>')
            if safe_link(url):
                output.append(f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{escape(url)}</a>')
            elif url:
                output.append(f'<span class="hint">{escape(url)}</span>')
            if entity=='artist' and counts['schema_version']>=9:
                chosen_id=left_id if side==0 else right_id
                legacy=db.execute('SELECT legacy_row_id FROM artists WHERE id=?',(chosen_id,)).fetchone()
                if legacy and legacy[0] is not None:
                    blocker=legacy_lineup_retirement.discard_blocker(db,chosen_id)
                    if blocker:
                        output.append('<p class="hint">'+escape(blocker)+'</p>')
                    else:
                        output.append(f'''<form method="post" action="/identity/discard" style="margin-top:10px">
                            <input type="hidden" name="csrf" value="{escape(csrf)}">
                            <input type="hidden" name="artist" value="{escape(chosen_id)}">
                            <input type="hidden" name="suggestion" value="{rid}">
                            <input type="hidden" name="return" value="{escape(current_url)}">
                            <button type="submit" class="danger" title="Discard only this imported entry; historical events are preserved">Discard old lineup: {escape(name)}</button></form>''')
            output.append('</div>')
        output.append('</div><div class="controls">')
        if entity=='artist' and db.execute('PRAGMA user_version').fetchone()[0]>=9:
            for chosen_id,chosen_name in ((left_id,n1),(right_id,n2)):
                output.append('<a href="/identity/retire?'+escape(urlencode({'artist':chosen_id,'return':current_url}))+'" '
                              'class="retire-link">Retire legacy lineup: '+escape(chosen_name)+'</a>')

        for decision,label in (('same','Same identity'),('different','Different'),('deferred','Defer'),('pending','Reopen')):
            if state==decision:continue
            output.append(f'''<form method="post" action="/decision"><input type="hidden" name="csrf" value="{escape(csrf)}">
            <input type="hidden" name="id" value="{rid}">
            <input type="hidden" name="decision" value="{decision}">
            <input type="hidden" name="return" value="{escape(current_url)}">
            <button type="submit">{label}</button></form>''')
        output.append('</div></section>')
    def page_link(n:int,label:str) -> str:
        return f'<a href="/identity?{escape(urlencode({**baseparams,"page":n}))}">{escape(label)}</a>'
    output.append('<div class="pager">')
    output.append(page_link(page-1,'Previous') if page>1 else '<span></span>')
    output.append(page_link(page+1,'Next') if page<pages else '<span></span>')
    output.append('</div><p class="hint">Closing this window does not affect the database. Stop the server by closing the console window or pressing Ctrl+C.</p>')
    output.append('</body></html>')
    return ''.join(output)


def serve_review(root: Path, port: int=8765, open_browser: bool=True, host: str="127.0.0.1", allowed_hosts=()) -> None:
    root=root.resolve()
    recovered=backup_store.apply_pending(root)
    if recovered:
        print('Backup restored:',recovered['restored'],'; emergency backup:',recovered['emergency_backup'])
    path=root/'instance'/'db'/'hendomusic.sqlite3'
    if not path.is_file():
        raise FileNotFoundError(f'Database not found: {path}')
    with storage.open_database(path) as db:
        if db.execute('PRAGMA user_version').fetchone()[0] not in (3,4,5,6,7,8,9,10,11,12,13):
            raise RuntimeError('Run upgrade-events before starting the review WebUI.')
    authentication=web_auth.WebAuth(root)
    if host not in ('127.0.0.1', 'localhost', '::1') and not authentication.enabled:
        raise RuntimeError('Set a WebUI password with set-web-password before enabling LAN access')
    csrf=secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def _headers(self, status:int, typ:str, size:int=0, redirect: str|None=None, site:bool=False, cookie: str|None=None):
            self.send_response(status)
            self.send_header('Content-Type',typ)
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('X-Frame-Options','DENY')
            self.send_header('Content-Security-Policy',
                "default-src 'self'; object-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: https: http:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'" if site else
                "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; img-src 'self' data: blob: https: http:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            if cookie:self.send_header('Set-Cookie',cookie)
            if redirect:self.send_header('Location',redirect)
            self.send_header('Content-Length',str(size))
            self.end_headers()

        def _allowed_host(self):
            return web_auth.allowed_host(self.headers.get('Host'),port,host,allowed_hosts)

        def _is_authenticated(self):
            return authentication.check(self.headers.get('Cookie',''))

        def _login_response(self, status=200, message=''):
            content=web_auth.login_page(authentication.login_csrf,message)
            self._headers(status,'text/html; charset=utf-8',len(content))
            self.wfile.write(content)

        def _perform_login(self):
            # The Host allowlist, fetch metadata, and form CSRF token validate login requests.
            # A browser may omit Origin or send 'null' for a legitimate local-network form.
            if self.headers.get('Sec-Fetch-Site','').lower() in ('cross-site','same-site'):
                return self.send_error(403,'Cross-site login blocked')
            try:
                size=int(self.headers.get('Content-Length','0'))
                if size<1 or size>4096 or self.headers.get('Content-Type','').split(';')[0].strip()!='application/x-www-form-urlencoded':
                    return self.send_error(400,'Invalid login form')
                values=parse_qs(self.rfile.read(size).decode('utf-8'),keep_blank_values=True,max_num_fields=8)
            except (ValueError,UnicodeError):
                return self.send_error(400,'Invalid login form')
            if values.get('csrf',[''])[0]!=authentication.login_csrf:
                return self.send_error(403,'Invalid login token')
            password=values.get('password',[''])[0]
            if not password or len(password)>512:
                return self._login_response(401,'Invalid password')
            token,locked=authentication.login(self.client_address[0],password)
            if token:
                self._headers(303,'text/plain; charset=utf-8',redirect='/workflow/collect',cookie=web_auth.cookie_value(token))
            elif locked:
                self._login_response(429,'Too many attempts. Try again in 10 minutes.')
            else:
                self._login_response(401,'Incorrect password')


        def do_GET(self):
            if not self._allowed_host():return self.send_error(403,'Invalid host')
            p=urlsplit(self.path)
            if authentication.enabled:
                if p.path=='/logout':
                    authentication.logout(self.headers.get('Cookie',''))
                    self._headers(303,'text/plain; charset=utf-8',redirect='/login',cookie=web_auth.logout_cookie())
                    return
                if p.path=='/login':
                    if self._is_authenticated():
                        self._headers(303,'text/plain; charset=utf-8',redirect='/workflow/collect')
                    else:
                        self._login_response()
                    return
                if not self._is_authenticated():
                    if p.path.startswith(('/assets/','/media/','/publish/image/','/backups/','/lookup-')):
                        return self.send_error(401,'Sign in required')
                    self._headers(303,'text/plain; charset=utf-8',redirect='/login')
                    return
            try:
                if p.path in ('/assets/event_review.js','/assets/plugin_run.js','/assets/phase2e_review.js','/assets/metadata_image.js','/assets/publish_announcement.js','/assets/workflow.js','/assets/sftp_progress.js','/assets/backup_progress.js','/assets/plugin_setup.js'):
                    payload=Path(__file__).with_name(p.path.rsplit('/',1)[-1]).read_bytes()
                    self._headers(200,'text/javascript; charset=utf-8',len(payload))
                    self.wfile.write(payload);return
                if p.path == '/backups/download':
                    name=parse_qs(p.query).get('file',[''])[0]
                    if not __import__('re').fullmatch(r'hm-(?:data|images)-\d{8}T\d{12}Z-[0-9a-f]{8}\.zip',name):
                        return self.send_error(404)
                    if not any(name in (item['data'],item['images']) for item in backup_store.pairs(root)):
                        return self.send_error(404)
                    file=root/backup_store.BACKUP_DIR/name
                    if not file.is_file() or file.is_symlink():return self.send_error(404)
                    self.send_response(200)
                    for header,value in (('Content-Type','application/zip'),('Content-Length',str(file.stat().st_size)),
                                        ('Content-Disposition','attachment; filename="'+name+'"'),
                                        ('Cache-Control','no-store'),('X-Content-Type-Options','nosniff')):
                        self.send_header(header,value)
                    self.end_headers()
                    with file.open('rb') as source:
                        import shutil
                        shutil.copyfileobj(source,self.wfile,1024*1024)
                    return
                if p.path == '/backups/status':
                    payload=json.dumps(backup_jobs.snapshot(root),ensure_ascii=False).encode('utf-8')
                    self._headers(200,'application/json; charset=utf-8',len(payload))
                    self.wfile.write(payload);return
                if p.path=='/publish/sftp/status':
                    wid=int(parse_qs(p.query).get('workspace',['0'])[0])
                    payload=json.dumps(sftp_jobs.snapshot(root,wid),ensure_ascii=False).encode('utf-8')
                    self._headers(200,'application/json; charset=utf-8',len(payload))
                    self.wfile.write(payload);return
                if p.path=='/plugins/setup-status':
                    payload=json.dumps(plugin_setup_jobs.snapshot(root),ensure_ascii=False).encode('utf-8')
                    self._headers(200,'application/json; charset=utf-8',len(payload))
                    self.wfile.write(payload);return
                if p.path=='/workflow/run-status':
                    payload=json.dumps(workflow_jobs.snapshot(),ensure_ascii=False).encode('utf-8')
                    self._headers(200,'application/json; charset=utf-8',len(payload))
                    self.wfile.write(payload);return
                if p.path=='/agent/proposals/artwork':
                    params=parse_qs(p.query)
                    pid=int(params.get('id',['0'])[0])
                    kind=params.get('kind',[''])[0]
                    if kind not in ('crop','source'):return self.send_error(404)
                    item=agent_artwork.info(root,pid).get(kind)
                    if not item:return self.send_error(404)
                    data=item['path'].read_bytes()
                    self._headers(200,item['mime'],len(data))
                    self.wfile.write(data);return
                if p.path.startswith('/media/thumbnail/'):
                    # Never expose arbitrary server files or directories.
                    name=unquote(p.path[len('/media/thumbnail/'):])
                    try:asset=media_assets.asset_path(root,name)
                    except ValueError:return self.send_error(404)
                    if asset is None:return self.send_error(404)
                    content_type=mimetypes.guess_type(asset.name)[0] or 'application/octet-stream'
                    if not content_type.startswith('image/') or asset.stat().st_size>10_000_000:
                        return self.send_error(404)
                    content=asset.read_bytes()
                    self._headers(200,content_type,len(content))
                    self.wfile.write(content);return
                if p.path.startswith('/publish/image/'):
                    # Only announcement JPEGs managed by this application.
                    filename=unquote(p.path[len('/publish/image/'):])
                    asset=site_settings.image_path(root,filename)
                    if asset is None:return self.send_error(404)
                    data=asset.read_bytes()
                    self._headers(200,'image/jpeg',len(data))
                    self.wfile.write(data);return
                if p.path == '/site-preview' or p.path.startswith('/site-preview/'):
                    base=static_publisher.latest_publication(root)
                    if not base:return self.send_error(404,'Generate a website package first')
                    rel=unquote(p.path[len('/site-preview/'):]) if p.path.startswith('/site-preview/') else ''
                    rel=rel or 'index.html'
                    if ('\\' in rel or rel.startswith('/') or any(part in ('','.','..') for part in rel.split('/'))):
                        return self.send_error(404,'Invalid preview path')
                    candidate=(base/rel).resolve()
                    if base not in candidate.parents or not candidate.is_file():return self.send_error(404)
                    if candidate.suffix.lower() not in ('.html','.css','.js','.json','.jpg','.jpeg','.png','.webp','.avif','.svg'):
                        return self.send_error(404)
                    data=candidate.read_bytes()
                    mime=mimetypes.guess_type(candidate.name)[0] or 'application/octet-stream'
                    self._headers(200,mime+'; charset=utf-8' if mime.startswith(('text/','application/javascript','application/json')) else mime,len(data),site=True)
                    self.wfile.write(data);return
                if p.path in ('/lookup-artists','/lookup-venues'):
                    q=parse_qs(p.query).get('q',[''])[0]
                    with storage.open_database(path) as db:
                        found=(event_extension.search_artists(db,q) if p.path=='/lookup-artists'
                               else event_extension.search_venues(db,q))
                    payload=json.dumps(found,ensure_ascii=False).encode('utf-8')
                    self._headers(200,'application/json; charset=utf-8',len(payload))
                    self.wfile.write(payload);return
                # Workspace metadata is the application home page. Keep the
                # legacy identity reviewer at /identity so its pagination and
                # decisions remain accessible independently.
                if p.path=='/':
                    self._headers(303,'text/plain; charset=utf-8',redirect='/workflow/collect')
                    return
                with storage.open_database(path) as db:
                    if p.path=='/backups':output=backup_pages.page(root,csrf,retention_preview=('retention_preview' in parse_qs(p.query)))
                    elif p.path=='/workflow/collect':output=workflow_pages.collect(db,root,csrf,parse_qs(p.query))
                    elif p.path=='/workflow/review':output=workflow_pages.match_and_approve(db,root,csrf,parse_qs(p.query))
                    elif p.path=='/workflow/finish':output=workflow_pages.finish(db,root,csrf,parse_qs(p.query))
                    elif p.path=='/workflow/recovery':
                        from . import workflow_recovery
                        output=workflow_recovery.page(db,csrf,parse_qs(p.query))
                    elif p.path=='/identity':
                        output=render_page(db,csrf,parse_qs(p.query,keep_blank_values=True))
                    elif p.path=='/identity/retire':
                        params=parse_qs(p.query)
                        aid=params.get('artist',[''])[0]
                        row=db.execute('SELECT original_name,website_url,catalog_status,legacy_row_id FROM artists WHERE id=?',(aid,)).fetchone()
                        if not row or row[3] is None or row[2]!='active':raise ValueError('Legacy listing unavailable')
                        uses=db.execute('SELECT count(*) FROM event_acts WHERE artist_id=?',(aid,)).fetchone()[0]
                        output='<!doctype html><html><head><meta charset="utf-8"><title>Retire legacy listing</title><style>'+STYLE+'</style></head><body>'
                        output+='<h1>Retire legacy lineup</h1><section class="match"><p><strong>'+escape(row[0])+'</strong></p>'
                        output+='<p>This legacy CSV entry describes an event, lineup, or combined bill, not one performer. '
                        output+='Retiring it hides it from identity reviews and future automatic performer matching. '
                        output+='The original record, website, thumbnail, and '+str(uses)+' existing event-act reference(s) remain preserved. No events are deleted.</p>'
                        ret=params.get('return',['/identity'])[0]
                        ret=safe_local_return(ret)
                        output+='<form method="post" action="/identity/retire"><input type="hidden" name="csrf" value="'+escape(csrf)+'">'
                        output+='<input type="hidden" name="artist" value="'+escape(aid)+'">'
                        output+='<input type="hidden" name="return" value="'+escape(ret)+'">'
                        output+='<button class="apply" type="submit">Confirm retirement</button> <a href="'+escape(ret)+'">Cancel</a></form></section></body></html>'
                    elif p.path=='/identity/retired':
                        search=parse_qs(p.query).get('q',[''])[0][:100]
                        output='<!doctype html><html><head><meta charset="utf-8"><title>Retired legacy listings</title><style>'+STYLE+'</style></head><body>'
                        output+='<h1>Retired / discarded legacy listings</h1><p><a href="/identity">Back to artist identity review</a></p>'
                        output+='<p>These records are retained for historical reference and excluded from new artist matching.</p>'
                        output+='<form method="get" action="/identity/retired" class="toolbar"><label>Search <input type="search" name="q" value="'+escape(search)+'"></label><button type="submit">Filter</button></form><p class="hint">Showing up to 500 records. Search by name to find more.</p>'
                        for aid,name,website,legacy,uses in legacy_lineup_retirement.retired_list(db,search=search):
                            action=db.execute('SELECT reason FROM legacy_artist_catalog_actions WHERE artist_id=? ORDER BY id DESC LIMIT 1',(aid,)).fetchone()
                            label='Discarded old lineup' if action and action[0]==legacy_lineup_retirement.DISCARD_REASON else 'Retired legacy lineup'
                            output+='<section class="match"><b>'+escape(name)+'</b> · '+label+' · '+str(uses)+' existing event-act references'
                            output+='<form method="post" action="/identity/restore"><input type="hidden" name="csrf" value="'+escape(csrf)+'">'
                            output+='<input type="hidden" name="artist" value="'+escape(aid)+'"><button type="submit">Restore to matching</button></form></section>'
                        output+='</body></html>'
                    elif p.path=='/events':output=event_pages.event_list(db)
                    elif p.path=='/review/return-artist':
                        query=parse_qs(p.query)
                        output=record_recovery.artist_confirmation_page(db,csrf,int(query.get('workspace',['0'])[0]),query.get('artist',[''])[0])
                    elif p.path=='/review/return':
                        query=parse_qs(p.query)
                        output=record_recovery.confirmation_page(db,csrf,int(query.get('workspace',['0'])[0]),query.get('event',[''])[0])
                    elif p.path=='/imports':output=import_inspection_pages.workspaces(db)
                    elif p.path=='/review-events':output=import_inspection_pages.imported_events(db,parse_qs(p.query))
                    elif p.path=='/review-events/duplicates':output=import_inspection_pages.duplicate_page(db,csrf,parse_qs(p.query))
                    elif p.path=='/review-events/issues':output=import_inspection_pages.issues_page(db)
                    elif p.path=='/diagnostics':output=import_audit_pages.audit_page(root,parse_qs(p.query))
                    elif p.path=='/plugins':output=import_audit_pages.plugins_page(root,csrf,parse_qs(p.query))
                    elif p.path=='/quality':output=import_audit_pages.quality_page(root,parse_qs(p.query))
                    elif p.path=='/publish':output=publish_pages.page(db,root,csrf,parse_qs(p.query))
                    elif p.path=='/agent/proposals':output=agent_pages.page(db,csrf,{**parse_qs(p.query),'_root':root})
                    elif p.path=='/metadata':output=(matching_pages.page(db,csrf,parse_qs(p.query),(root/'instance/reports/legacy-identity-finalized.json').is_file()) if db.execute('PRAGMA user_version').fetchone()[0]>=8 else catalog_metadata_pages.workspace_page(db,csrf,parse_qs(p.query)))
                    elif p.path=='/metadata/matches':output=matching_pages.matches_page(db,csrf,parse_qs(p.query))
                    elif p.path=='/metadata/url-groups':output=catalog_metadata_pages.groups_page(db,csrf,parse_qs(p.query),configuration.load(root))
                    elif p.path=='/metadata/history':output=(matching_pages.history_page(db,csrf,parse_qs(p.query)) if db.execute('PRAGMA user_version').fetchone()[0]>=8 else catalog_metadata_pages.history_page(db,csrf,parse_qs(p.query)))
                    elif p.path=='/review/queue':output=event_reconciliation_pages.queue_page(db,csrf,parse_qs(p.query))
                    elif p.path=='/review/duplicates':output=event_reconciliation_pages.duplicate_page(db,csrf,parse_qs(p.query))
                    elif p.path=='/review/venue':output=event_reconciliation_pages.venue_page(db,csrf,parse_qs(p.query))
                    elif p.path=='/review/artist':output=performer_review_pages.artist_page(db,csrf,parse_qs(p.query))
                    elif p.path=='/review/venues':output=event_reconciliation_pages.venues_page(db,parse_qs(p.query))
                    elif p.path=='/review/history':output=event_reconciliation_pages.history_page(db,csrf,parse_qs(p.query))
                    elif p.path=='/events/new':output=event_pages.edit_form(db,csrf)
                    elif p.path=='/events/edit':
                        event_id=parse_qs(p.query).get('id',[''])[0]
                        output=event_pages.edit_form(db,csrf,event_id)
                    else:return self.send_error(404)
                requested_workspace=(parse_qs(p.query).get('workspace') or [''])[0]
                if not requested_workspace:
                    try:
                        row=db.execute('SELECT id FROM workspaces ORDER BY id DESC LIMIT 1').fetchone()
                        requested_workspace=str(row[0]) if row else ''
                    except sqlite3.OperationalError:
                        requested_workspace=''
                output=navigation.add_to_html(output,p.path,requested_workspace,(root/'instance/reports/legacy-identity-finalized.json').is_file())
                if authentication.enabled and '</body>' in output:
                    output=output.replace('</body>', '<p style="text-align:right;margin:20px"><a href="/logout">Sign out</a></p></body>', 1)
                payload=output.encode('utf-8')
                self._headers(200,'text/html; charset=utf-8',len(payload))
                self.wfile.write(payload)
            except ValueError as err:
                self.send_error(400,str(err))
            except Exception as err:
                self.send_error(500,str(err))

        def do_POST(self):
            if not self._allowed_host():return self.send_error(403,'Invalid host')
            endpoint=urlsplit(self.path).path
            if authentication.enabled:
                if endpoint=='/login':
                    return self._perform_login()
                if not self._is_authenticated():
                    return self.send_error(401,'Sign in required')
            if endpoint not in ('/workflow/rescan-duplicates','/workflow/run-all','/publish/build','/publish/settings','/publish/sftp/settings','/publish/sftp/fingerprint','/publish/sftp/test','/publish/sftp/upload','/publish/sftp/start','/backups/create','/backups/retention','/backups/cleanup','/backups/stage','/backups/cancel','/backups/settings','/backups/cloud-upload','/backups/cloud-list','/backups/cloud-download','/identity/retire','/identity/restore','/identity/discard','/decision','/events/save','/event-match/decision','/plugins/run','/plugins/setup','/plugins/groups/save','/plugins/groups/delete','/review/event','/review/merge','/review/undo-merge','/review/undo-event','/review/venue-confirm','/review/undo-venue','/review/bulk','/review/artist-confirm','/review/venue-create','/review/time-fix','/review/undo-artist','/review/undo-time','/review/undo-venue-create','/metadata/catalog','/metadata/event','/metadata/create-artist','/metadata/create-venue','/metadata/skip','/metadata/unskip','/metadata/group-urls','/metadata/undo-edit','/metadata/undo-creation','/metadata/undo-groups','/metadata/match-artist','/metadata/reject-artist','/metadata/restore-rejected','/metadata/undo-match','/metadata/defer-new','/metadata/undo-defer','/metadata/return-to-matching','/metadata/split-act','/metadata/undo-split','/metadata/no-info','/metadata/not-performer','/metadata/undo-not-performer','/metadata/classify-event','/metadata/restore-existing-artist','/metadata/queue-existing-artist','/metadata/cancel-existing-artist-research','/agent/proposals/decision','/agent/proposals/edit','/review/return-event','/review/undo-return','/review/return-artist'):return self.send_error(404)
            # Browser Origin headers can be omitted or reported as 'null' by
            # privacy/security software, even for a valid localhost form.
            # Do not use an exact Origin-string comparison as an authorization
            # check. Keep the strict Host allowlist above and the random CSRF
            # token verification below. Fetch Metadata provides an additional
            # browser cross-site check when the header is present.
            fetch_site=self.headers.get('Sec-Fetch-Site','').strip().lower()
            if fetch_site in ('cross-site','same-site'):
                return self.send_error(403,'Cross-site form submission blocked')
            try:
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<=(12_000_000 if endpoint=='/workflow/run-all' else 4_000_000 if endpoint in ('/publish/settings','/publish/build') else 3_000_000 if endpoint.startswith('/metadata/') or endpoint=='/agent/proposals/edit' else 65536):return self.send_error(413,'Invalid request body size')
                if self.headers.get('Content-Type','').split(';')[0].strip()!='application/x-www-form-urlencoded':
                    return self.send_error(415,'Unsupported content type')
                values=parse_qs(self.rfile.read(size).decode('utf-8'),keep_blank_values=True,max_num_fields=400)
                if values.get('csrf',[''])[0]!=csrf:return self.send_error(403,'Invalid CSRF token')
                if endpoint.startswith('/backups/'):
                    action=endpoint.rsplit('/',1)[-1]
                    field=lambda name:values.get(name,[''])[0]
                    if action=='create':
                        backup_jobs.start(root,'create')
                    elif action=='settings':
                        backup_cloud.save(root,field('folder'),field('retention'),field('parent'))
                    elif action=='retention':
                        backup_retention.save(root,field('snapshot_days'),field('snapshot_minimum'),field('local_pairs'))
                    elif action=='cleanup':
                        if backup_jobs.snapshot(root).get('state') == 'running':
                            raise ValueError('Finish the active backup operation before cleaning backups')
                        backup_retention.cleanup(root)
                    elif action=='stage':
                        if field('confirm')!='yes':raise ValueError('Confirm that restoring will replace current data')
                        backup_store.stage_restore(root,field('backup_id'))
                    elif action=='cancel':
                        backup_store.cancel_restore(root)
                    elif action=='cloud-upload':
                        backup_jobs.start(root,'cloud-upload')
                    elif action=='cloud-list':
                        backup_jobs.start(root,'cloud-list')
                    elif action=='cloud-download':
                        backup_jobs.start(root,'cloud-download',field('backup_id'))
                    else:raise ValueError('Unknown backup action')
                    target='/backups'
                elif endpoint=='/workflow/run-all':
                    workspace_val=values.get('workspace',[''])[0]
                    start_date=values.get('start',[''])[0]
                    end_date=values.get('end',[''])[0]
                    # Workspace selector and dates must agree when reusing one.
                    if workspace_val:
                        with storage.open_database(path) as db:
                            w=event_reconciliation.workspace(db,int(workspace_val))
                            zone=db.execute('SELECT timezone FROM workspaces WHERE id=?',(w['id'],)).fetchone()[0]
                        if zone!=configuration.load(root)['timezone']:raise ValueError('Selected workspace has a different timezone from the Manager configuration')
                        if (start_date,end_date)!=(w['start_date'],w['end_date']):
                            raise ValueError('Dates do not match selected workspace. Choose New date range first.')
                    fb_text=values.get('facebook_text',[''])[0]
                    mode=values.get('run_mode',['all'])[0]
                    kwargs={}
                    if mode=='facebook':kwargs['only_facebook']=True
                    elif mode.startswith('text:'):kwargs['only_plugin']=mode[5:]
                    elif mode in ('all','group'):kwargs['group_id']=values.get('group',['weekly'])[0]
                    else:raise ValueError('Unknown scraper run mode')
                    if fb_text.strip():kwargs['facebook_text']=fb_text
                    inputs={key[5:]: vals[0] for key,vals in values.items() if key.startswith('text_') and vals[0].strip()}
                    if inputs:kwargs['text_inputs']=inputs
                    workflow_jobs.start(root,start_date,end_date,**kwargs)
                    target='/workflow/collect?'+urlencode({'scrape_pending':'1', **({'workspace':workspace_val} if workspace_val else {}), **({'group':kwargs['group_id']} if 'group_id' in kwargs else {})})
                elif endpoint=='/workflow/rescan-duplicates':
                    wid=int(values.get('workspace',['0'])[0])
                    if workflow_jobs.snapshot()['state']=='running':raise ValueError('A scraper run is already in progress')
                    quality_audit.quality_scan(root,wid,record_suggestions=True)
                    target='/workflow/collect?'+urlencode({'workspace':wid})
                elif endpoint=='/agent/proposals/edit':
                    pid=int(values.get('id',['0'])[0]);get=lambda key:values.get(key,[''])[0]
                    with storage.open_database(path) as db:
                        original=agent_api.proposal(db,pid)
                        if original['status']!='pending':raise ValueError('Only pending proposals can be edited')
                        if get('edit_mode')=='thumbnail_only':
                            # One-click crop save from the visible final thumbnail panel.
                            # Never alter the other proposed metadata or approve implicitly.
                            if original['type'] not in ('artist_create','artist_metadata'):
                                raise ValueError('Thumbnail editor is for artist proposals only')
                            if not get('image_data'):
                                raise ValueError('Select an image or adjust the crop before saving')
                            payload=json.loads(json.dumps(original['payload']))
                            agent_api._validate_payload(db,original['type'],original['workspace_id'],payload)
                            uploaded=media_assets.store_cropped_jpeg(root,get('image_data'),'artist')
                            media_assets.register_upload(db,uploaded)
                            if original['type']=='artist_create':
                                payload['image_filename']=uploaded['filename']
                            else:
                                payload.setdefault('fields',{})['image_filename']=uploaded['filename']
                                if payload['fields'].get('research_status')=='no_reliable_information_found':payload['fields']['research_status']='confirmed'
                            agent_api.edit_proposal(db,pid,payload,original['summary'],original['evidence'])
                            agent_api.set_review_artwork_mode(db,pid,'auto')
                            target='/agent/proposals'
                        else:
                            if original['type']=='artist_create' and get('edit_mode')=='artist_create':
                                payload=dict(original['payload'])
                                for field in ('advertised_name','canonical_name','display_name','website_url',
                                              'genre','image_filename','image_candidate_url'):
                                    payload[field]=get(field)
                            elif original['type']=='artist_metadata' and get('edit_mode')=='artist_metadata':
                                # Same human-facing fields as new artists, but keep
                                # the existing catalog ID and optimistic revision.
                                payload=json.loads(json.dumps(original['payload']))
                                changes=payload.setdefault('fields',{})
                                for form_field,catalog_field in (
                                    ('display_name','display_name'),('website_url','website_url'),
                                    ('genre','style_text'),('image_filename','image_filename'),
                                    ('research_status','research_status')):
                                    changes[catalog_field]=get(form_field)
                                payload['image_candidate_url']=get('image_candidate_url')
                            else:
                                payload=json.loads(get('payload_json'))
                            evidence=json.loads(get('evidence_json'))
                            summary=get('summary')
                            # Validate the whole draft before writing an image file.
                            agent_api._validate_payload(db,original['type'],original['workspace_id'],payload)
                            agent_api._evidence(evidence)
                            choice=get('art_choice') or ('manual' if get('image_data') else 'keep')
                            if choice not in ('keep','hermes','manual'):raise ValueError('Invalid artwork choice')
                            if choice in ('hermes','manual'):
                                if original['type'] not in ('artist_create','artist_metadata'):
                                    raise ValueError('Artwork choice supported for artist proposals')
                                if choice=='hermes':
                                    uploaded=agent_artwork.promote_crop(root,pid)
                                else:
                                    if not get('image_data'):raise ValueError('Select a source image and adjust the crop first')
                                    uploaded=media_assets.store_cropped_jpeg(root,get('image_data'),'artist')
                                media_assets.register_upload(db,uploaded)
                                if original['type']=='artist_metadata':
                                    payload['fields']['image_filename']=uploaded['filename']
                                else:
                                    payload['image_filename']=uploaded['filename']
                            agent_api.edit_proposal(db,pid,payload,summary,evidence)
                            # A staged agent crop is the default for approval.
                            # Record an explicit decision to leave artwork empty,
                            # even if no other proposal fields were changed.
                            if original['type'] in ('artist_create','artist_metadata'):
                                selected=(payload.get('image_filename','') if original['type']=='artist_create'
                                          else payload.get('fields',{}).get('image_filename',''))
                                if agent_artwork.info(root,pid).get('crop') or (original['result'] or {}).get('review_artwork_mode'):
                                    agent_api.set_review_artwork_mode(db,pid,'none' if choice=='keep' and not selected else 'auto')
                    target='/agent/proposals'
                elif endpoint=='/agent/proposals/decision':
                    pid=int(values.get('id',['0'])[0]);decision=values.get('decision',[''])[0]
                    with storage.open_database(path) as db:
                        if decision=='approve':agent_api.approve(db,pid,root,
                            expected_artwork=values.get('expected_artwork',[None])[0])
                        elif decision=='reject':agent_api.reject(db,pid)
                        elif decision=='reopen':agent_api.reopen_failed(db,pid)
                        elif decision=='reopen_rejected':agent_api.reopen_rejected(db,pid)
                        elif decision=='refresh_revision':agent_api.refresh_metadata_revision(db,pid)
                        elif decision=='return_matching':
                            match_return=agent_api.return_proposal_to_matching(db,pid)
                        elif decision=='approve_failed':
                            # One local, CSRF-protected human action. Preserve
                            # the prior failure in history and then approve.
                            agent_api.reopen_failed(db,pid)
                            agent_api.approve(db,pid,root,
                                expected_artwork=values.get('expected_artwork',[None])[0])
                        elif decision=='not_performer':agent_api.resolve_non_performer(db,pid)
                        elif decision=='approve_verified':agent_api.approve(db,pid,root,
                            expected_artwork=values.get('expected_artwork',[None])[0],confirmed_artist_identity=True)
                        else:raise ValueError('Unknown proposal decision')
                        reviewed=agent_api.proposal(db,pid)
                    proposal_workspace=reviewed['workspace_id']
                    if decision=='return_matching':
                        target='/workflow/review?'+urlencode({'workspace':match_return['workspace_id'],'view':'matches'})+'#act-'+quote(match_return['name_key'].replace(' ','-'),safe='-')
                    elif decision in ('reopen','reopen_rejected','refresh_revision') and proposal_workspace is not None:
                        target='/workflow/review?'+urlencode({'workspace':proposal_workspace,'view':'proposals','status':reviewed['status']})+'#proposal-'+str(pid)
                    else:target='/agent/proposals'
                elif endpoint.startswith('/publish/sftp/'):
                    wid=int(values.get('workspace',['0'])[0])
                    with storage.open_database(path) as db:
                        if not db.execute('SELECT 1 FROM workspaces WHERE id=?',(wid,)).fetchone():
                            raise ValueError('Workspace not found')
                    def field(name,default=''):return values.get(name,[default])[0]
                    action=endpoint.rsplit('/',1)[-1]
                    if action=='start':
                        try:
                            result=sftp_jobs.start(root,wid,field('package'),field('config_revision'))
                            code=202
                        except Exception as err:
                            result={'error':sftp_publish.safe_error(err)};code=400
                        payload=json.dumps(result,ensure_ascii=False).encode('utf-8')
                        self._headers(code,'application/json; charset=utf-8',len(payload))
                        self.wfile.write(payload);return
                    if action=='settings':
                        try:
                            sftp_publish.save(root,host=field('host'),port=field('port'),username=field('username'),
                                remote_dir=field('remote_dir'),fingerprint=field('fingerprint'),password=field('password'),
                                clear_password=field('clear_password')=='1')
                            self._headers(303,'text/plain; charset=utf-8',redirect='/workflow/finish?'+urlencode({'workspace':wid,'sftp_saved':1})+'#sftp-publishing')
                            return
                        except Exception as err:
                            title='SFTP settings not saved'; details=[sftp_publish.safe_error(err)]; success=False; items=None
                    else:
                        success=True;items=None
                        try:
                            if action=='upload':
                                if not field('package') or not field('config_revision'):raise ValueError('Reload the publishing page before uploading.')
                                result=sftp_publish.upload(root,wid,field('package'),field('config_revision'))
                                title='SFTP upload complete'
                                details=[result['package'], 'Remote directory: '+result['destination'],
                                    str(len(result['uploaded']))+' files uploaded; '+str(len(result['skipped']))+' unchanged files skipped.',
                                    'No old remote images or unrelated files were removed.']
                                items=result['uploaded']
                            elif action=='test':
                                with sftp_publish.LOCK:
                                    remote=sftp_publish.test_connection(sftp_publish.load(root))
                                title='SFTP connection successful';details=['Authenticated and verified write access to: '+remote]
                            elif action=='fingerprint':
                                with sftp_publish.LOCK:
                                    fingerprint=sftp_publish.inspect_fingerprint(sftp_publish.load(root))
                                title='Server fingerprint';details=[fingerprint,'Compare this fingerprint with your hosting provider or previously trusted client. Then enter it in SFTP settings. No password was sent.']
                            else:raise ValueError('Unknown SFTP action')
                        except Exception as err:
                            title='SFTP operation failed';details=[sftp_publish.safe_error(err)];success=False
                    output=sftp_pages.result_page(wid,title,details,success,items)
                    payload=navigation.add_to_html(output,'/workflow/finish',str(wid),(root/'instance/reports/legacy-identity-finalized.json').is_file()).encode('utf-8')
                    self._headers(200 if success else 400,'text/html; charset=utf-8',len(payload))
                    self.wfile.write(payload);return
                elif endpoint in ('/publish/settings','/publish/build'):
                    # Old clients that build without an editor payload still use saved settings.
                    if endpoint=='/publish/settings' or values.get('announcement_form',[''])[0]=='1':
                        site_settings.save(root,
                            enabled=values.get('enabled',[''])[0]=='1',
                            text=values.get('text',[''])[0],
                            url=values.get('url',[''])[0],
                            image_data=values.get('image_data',[''])[0],
                            remove_image=values.get('remove_image',[''])[0]=='1')
                    wid=values.get('workspace',[''])[0]
                    if endpoint=='/publish/build':
                        report=static_publisher.export(root,int(wid))
                        static_publisher.remember_publication(root,report)
                        target='/publish?'+urlencode({'workspace':wid})
                    else:
                        target='/publish?'+urlencode({'workspace':wid,'saved':1})
                elif endpoint=='/identity/discard':
                    aid=values.get('artist',[''])[0]
                    ret=safe_local_return(values.get('return',['/identity'])[0])
                    parsed=urlsplit(ret)
                    if parsed.path!='/identity':parsed=urlsplit('/identity')
                    params=parse_qs(parsed.query,keep_blank_values=True)
                    try:
                        with storage.open_database(path) as db:
                            discarded=legacy_lineup_retirement.discard(db,aid,int(values.get('suggestion',['0'])[0]))
                        notice='Discarded '+discarded['name']+'. Restore it from Retired / discarded legacy listings if needed.'
                    except ValueError as err:
                        notice='Not discarded: '+str(err)
                    params['discard_notice']=[notice[:300]]
                    target='/identity?'+urlencode(params,doseq=True)
                elif endpoint in ('/identity/retire','/identity/restore'):
                    aid=values.get('artist',[''])[0]
                    with storage.open_database(path) as db:
                        if endpoint=='/identity/retire': legacy_lineup_retirement.retire(db,aid)
                        else: legacy_lineup_retirement.restore(db,aid)
                    ret=values.get('return',['/identity'])[0]
                    target=safe_local_return(ret) if endpoint=='/identity/retire' else '/identity/retired'
                elif endpoint=='/plugins/groups/save':
                    plugin_groups.save(root,values.get('group',['new'])[0],values.get('name',[''])[0],values.get('plugins',[]))
                    target='/plugins?result=Group+saved'
                elif endpoint=='/plugins/groups/delete':
                    plugin_groups.delete(root,values.get('group',[''])[0])
                    target='/plugins?result=Group+deleted'
                elif endpoint=='/plugins/setup':
                    plugin_setup_jobs.start(root,values.get('plugin',[''])[0])
                    target='/plugins'
                elif endpoint=='/plugins/run':

                    pid=values.get('plugin',[''])[0];start=values.get('start',[''])[0];end=values.get('end',[''])[0]
                    result=run_plugin(root,pid,start,end,values.get('dry_run',[''])[0]=='1')
                    target='/plugins?'+urlencode({'report':Path(result['run_report_path']).name,'result':result['status'],'start':start,'end':end})
                elif endpoint.startswith('/metadata/'):
                    wid=int(values.get('workspace',['0'])[0]);workspace_params={'workspace':wid}
                    with storage.open_database(path) as db:
                        if db.execute('PRAGMA user_version').fetchone()[0]<7:
                            raise ValueError('Database setup required before editing metadata')
                        get=lambda key: values.get(key,[''])[0]
                        image_upload=None
                        if get('image_data'):
                            if db.execute('PRAGMA user_version').fetchone()[0]<8:
                                raise ValueError('Database setup required before uploading images')
                            image_upload=media_assets.store_cropped_jpeg(
                                root,get('image_data'), 'event' if endpoint=='/metadata/event' else get('entity_type') or ('venue' if endpoint=='/metadata/create-venue' else 'artist'))
                            media_assets.register_upload(db,image_upload)
                            field='artwork_filename' if endpoint=='/metadata/event' else 'image_filename'
                            values[field]=[image_upload['filename']]
                        if endpoint in ('/metadata/classify-event','/metadata/restore-existing-artist',
                                        '/metadata/queue-existing-artist','/metadata/cancel-existing-artist-research'):
                            aid=get('artist_id')
                            if endpoint=='/metadata/classify-event':
                                existing_artist_triage.mark_event_name(db,wid,aid,int(get('revision')))
                            elif endpoint=='/metadata/restore-existing-artist':
                                existing_artist_triage.restore_artist(db,wid,aid,int(get('revision')))
                            elif endpoint=='/metadata/queue-existing-artist':
                                existing_artist_triage.queue_research(db,wid,aid,int(get('revision')))
                            else:
                                existing_artist_triage.cancel_research(db,wid,aid)
                        elif endpoint=='/metadata/no-info':
                            performer_triage.confirm_no_metadata(db,wid,get('name'))
                        elif endpoint=='/metadata/not-performer':
                            performer_triage.classify_not_performer(db,wid,get('name'))
                        elif endpoint=='/metadata/undo-not-performer':
                            performer_triage.undo_not_performer(db,int(get('action')))
                        elif endpoint=='/metadata/defer-new':
                            artist_review_workflow.defer_new_artist(db,wid,get('name'))
                        elif endpoint=='/metadata/undo-defer':
                            artist_review_workflow.undo_defer(db,int(get('action')))
                        elif endpoint=='/metadata/return-to-matching':
                            # Restore an unmatched event from final metadata to
                            # quick matching, without changing any artist links.
                            matching_return=artist_review_workflow.return_to_matching(db,wid,get('name'))
                        elif endpoint=='/metadata/split-act':
                            artist_review_workflow.split_act(db,wid,get('act'),get('performers'),int(get('revision')))
                        elif endpoint=='/metadata/undo-split':
                            artist_review_workflow.undo_split(db,int(get('action')))
                        elif endpoint=='/metadata/match-artist':
                            artist_matching.match_workspace_name(db,wid,get('name'),get('artist'),remember_alias=get('remember_alias')!='0')
                        elif endpoint=='/metadata/reject-artist':
                            artist_matching.reject_candidate(db,wid,get('name'),get('artist'))
                        elif endpoint=='/metadata/restore-rejected':
                            artist_matching.restore_rejected_candidate(db,wid,get('name'),get('artist'))
                        elif endpoint=='/metadata/undo-match':
                            artist_matching.undo_workspace_match(db,int(get('action')))
                        elif endpoint=='/metadata/catalog':
                            kind=get('entity_type')
                            fields=catalog_metadata.ARTIST_FIELDS if kind=='artist' else catalog_metadata.VENUE_FIELDS if kind=='venue' else ()
                            if not fields:raise ValueError('Invalid metadata entity')
                            if db.execute('PRAGMA user_version').fetchone()[0]>=8:
                                catalog_metadata.save_catalog_v8(db,kind,get('entity_id'),int(get('revision')),
                                    {k:get(k) for k in (*fields,'image_filename') if k in values})
                            else:catalog_metadata.save_catalog(db,kind,get('entity_id'),int(get('revision')),{k:get(k) for k in fields})
                        elif endpoint=='/metadata/event':
                            if db.execute('PRAGMA user_version').fetchone()[0]>=8:
                                catalog_metadata.save_event_extras_v8(db,wid,get('event'),int(get('revision')),
                                  {k:get(k) for k in (*catalog_metadata.EVENT_FIELDS,'artwork_filename') if k in values})
                            else:catalog_metadata.save_event_extras(db,wid,get('event'),int(get('revision')),
                                  {k:get(k) for k in catalog_metadata.EVENT_FIELDS})
                        elif endpoint=='/metadata/create-artist':
                            if db.execute('PRAGMA user_version').fetchone()[0]>=8:
                                catalog_metadata.create_workspace_artist_v8(db,wid,get('name'),get('display_name'),get('website'),get('genre'),get('image_filename'),verified_name_override=True)
                            else:catalog_metadata.create_workspace_artist(db,wid,get('name'),get('display_name'),get('website'),get('genre'),get('image'),verified_name_override=True)
                        elif endpoint=='/metadata/create-venue':
                            if db.execute('PRAGMA user_version').fetchone()[0]>=8:
                                catalog_metadata.create_workspace_venue_v8(db,wid,get('name'),get('display_name'),get('town'),get('website'),get('maps'),get('image_filename'))
                            else:catalog_metadata.create_workspace_venue(db,wid,get('name'),get('display_name'),get('town'),get('website'),get('maps'),get('image'))
                        elif endpoint=='/metadata/skip':
                            catalog_metadata.skip_item(db,wid,get('category'),get('item_key'),get('reason'))
                        elif endpoint=='/metadata/unskip':
                            catalog_metadata.unskip_item(db,wid,get('category'),get('item_key'))
                        elif endpoint=='/metadata/group-urls':
                            backupdir=root/'instance/backups';backupdir.mkdir(parents=True,exist_ok=True)
                            stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
                            storage.backup_database(db,backupdir/f'hendomusic_before_url_group_{stamp}.sqlite3')
                            catalog_metadata.apply_shared_url_groups(db,settings=configuration.load(root))
                        elif endpoint=='/metadata/undo-edit':catalog_metadata.undo_metadata(db,int(get('action')))
                        elif endpoint=='/metadata/undo-creation':catalog_metadata.undo_creation(db,int(get('action')))
                        elif endpoint=='/metadata/undo-groups':catalog_metadata.undo_shared_url_batch(db,int(get('action')))
                    if endpoint=='/metadata/return-to-matching':
                        key=matching_return['name_key'].replace(' ','-')
                        target='/workflow/review?'+urlencode({'workspace':wid,'view':'matches'})+'#act-'+quote(key,safe='-')
                    elif endpoint=='/metadata/queue-existing-artist':
                        target='/workflow/review?'+urlencode({'workspace':wid,'view':'proposals'})
                    elif endpoint in ('/metadata/no-info','/metadata/not-performer'):
                        return_to=get('return_to')
                        target=('/metadata/matches?' if return_to=='matches' else '/metadata?')+urlencode(workspace_params)
                    else:
                        target=('/metadata/url-groups?' + urlencode(workspace_params) if endpoint=='/metadata/group-urls'
                            else '/metadata/matches?'+urlencode(workspace_params) if endpoint in ('/metadata/match-artist','/metadata/reject-artist','/metadata/restore-rejected','/metadata/defer-new','/metadata/undo-defer','/metadata/split-act')
                            else '/metadata/history?'+urlencode(workspace_params) if endpoint.startswith('/metadata/undo') and endpoint!='/metadata/undo-defer'
                            else '/metadata?'+urlencode(workspace_params))
                elif endpoint=='/review/return-artist':
                    wid=int(values.get('workspace',['0'])[0])
                    aid=values.get('artist',[''])[0]
                    rev=int(values.get('revision',['-1'])[0])
                    with storage.open_database(path) as db:
                        record_recovery.return_artist_to_research(db,wid,aid,rev)
                    target='/workflow/review?'+urlencode({'workspace':wid,'view':'proposals'})
                elif endpoint=='/review/return-event':
                    wid=int(values.get('workspace',['0'])[0])
                    eid=values.get('event',[''])[0]
                    mode=values.get('mode',[''])[0]
                    rev=int(values.get('revision',['-1'])[0])
                    with storage.open_database(path) as db:
                        # Physical snapshot before each manual change to event links.
                        if mode=='rematch':
                            backupdir=root/'instance/backups';backupdir.mkdir(parents=True,exist_ok=True)
                            stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
                            storage.backup_database(db,backupdir/f'hendomusic_before_return_to_matching_{stamp}.sqlite3')
                        result=record_recovery.return_event(db,wid,eid,rev,mode)
                    if mode=='rematch':
                        target=('/events/edit?'+urlencode({'id':eid}) if not result.get('keys') else '/workflow/review?'+urlencode({'workspace':wid,'view':'matches'}))
                    else:
                        target='/workflow/collect?'+urlencode({'workspace':wid})
                elif endpoint=='/review/undo-return':
                    wid=int(values.get('workspace',['0'])[0])
                    eid=values.get('event',[''])[0]
                    history=int(values.get('history',['0'])[0])
                    with storage.open_database(path) as db:
                        backupdir=root/'instance/backups';backupdir.mkdir(parents=True,exist_ok=True)
                        stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
                        storage.backup_database(db,backupdir/f'hendomusic_before_undo_return_{stamp}.sqlite3')
                        record_recovery.undo_return(db,wid,eid,history)
                    target='/events/edit?'+urlencode({'id':eid})
                elif endpoint.startswith('/review/'):
                    if endpoint=='/review/bulk':
                        wid=int(values.get('workspace',['0'])[0]);decision=values.get('decision',[''])[0]
                        with storage.open_database(path) as db:
                            event_reconciliation.review_events_bulk(db,wid,values.get('event',[]),decision)
                        target='/review/queue?'+urlencode({'workspace':wid})
                    elif endpoint=='/review/event':
                        wid=int(values.get('workspace',['0'])[0]);eid=values.get('event',[''])[0]
                        decision=values.get('decision',[''])[0]
                        with storage.open_database(path) as db:event_reconciliation.review_event(db,wid,eid,decision)
                        target='/review/queue?'+urlencode({'workspace':wid})
                    elif endpoint=='/review/merge':
                        wid=int(values.get('workspace',['0'])[0]);sid=int(values.get('suggestion',['0'])[0])
                        keeper=values.get('keeper',[''])[0]
                        with storage.open_database(path) as db:
                            backupdir=root/'instance/backups';backupdir.mkdir(parents=True,exist_ok=True)
                            stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
                            storage.backup_database(db,backupdir/f'hendomusic_before_review_merge_{stamp}.sqlite3')
                            event_reconciliation.reconcile(db,wid,sid,keeper)
                        target='/review/duplicates?'+urlencode({'workspace':wid})
                    elif endpoint=='/review/undo-merge':
                        wid=int(values.get('workspace',['0'])[0]);action=int(values.get('action_id',['0'])[0])
                        with storage.open_database(path) as db:
                            event_reconciliation.undo_reconciliation(db,action)
                        target='/review/history?'+urlencode({'workspace':wid})
                    elif endpoint=='/review/undo-event':
                        wid=int(values.get('workspace',['0'])[0]);action=int(values.get('action_id',['0'])[0])
                        with storage.open_database(path) as db:
                            event_reconciliation.undo_event_review(db,action)
                        target='/review/history?'+urlencode({'workspace':wid})
                    elif endpoint=='/review/undo-venue':
                        wid=int(values.get('workspace',['0'])[0]);action=int(values.get('action_id',['0'])[0])
                        with storage.open_database(path) as db:
                            event_reconciliation.undo_venue(db,action)
                        target='/review/history?'+urlencode({'workspace':wid})
                    elif endpoint=='/review/artist-confirm':
                        wid=int(values.get('workspace',['0'])[0]);eid=values.get('event',[''])[0]
                        with storage.open_database(path) as db:
                            event_performer_workflow.link_artist(db,wid,eid,values.get('act',[''])[0],values.get('artist',[''])[0],remember_alias=values.get('remember_alias',['1'])[0]!='0')
                        target='/review/queue?'+urlencode({'workspace':wid})
                    elif endpoint=='/review/venue-create':
                        wid=int(values.get('workspace',['0'])[0]);eid=values.get('event',[''])[0]
                        with storage.open_database(path) as db:
                            event_performer_workflow.create_venue(db,wid,eid,values.get('display_name',[''])[0],
                               values.get('town',[''])[0],values.get('website',[''])[0],
                               values.get('maps',[''])[0],values.get('image',[''])[0])
                        target='/review/queue?'+urlencode({'workspace':wid})
                    elif endpoint=='/review/time-fix':
                        wid=int(values.get('workspace',['0'])[0]);eid=values.get('event',[''])[0]
                        rev=int(values.get('revision',['-1'])[0])
                        with storage.open_database(path) as db:event_performer_workflow.fix_daypart(db,wid,eid,rev)
                        target='/review/queue?'+urlencode({'workspace':wid})
                    elif endpoint in ('/review/undo-artist','/review/undo-time','/review/undo-venue-create'):
                        wid=int(values.get('workspace',['0'])[0]);aid=int(values.get('action_id',['0'])[0])
                        with storage.open_database(path) as db:
                            if endpoint=='/review/undo-artist':event_performer_workflow.undo_artist(db,aid)
                            elif endpoint=='/review/undo-time':event_performer_workflow.undo_time(db,aid)
                            else:event_performer_workflow.undo_create_venue(db,aid)
                        target='/review/history?'+urlencode({'workspace':wid})
                    elif endpoint=='/review/venue-confirm':
                        wid=int(values.get('workspace',['0'])[0]);canonical=values.get('canonical',[''])[0]
                        alias=values.get('alias',[''])[0];source=values.get('source',[''])[0]
                        with storage.open_database(path) as db:
                            event_reconciliation.confirm_venue(db,canonical,alias,source,values.get('event',[''])[0])
                        target='/review/queue?'+urlencode({'workspace':wid})
                elif endpoint=='/events/save':
                    event_id,revision,fields=event_pages.parse_form(values)
                    with storage.open_database(path) as db:
                        result=event_extension.save(db,fields,event_id,revision)
                        if db.execute('PRAGMA user_version').fetchone()[0]>=4:
                            with db:
                                db.execute("UPDATE workspace_events SET review_state='confirmed' WHERE event_id=? AND review_state!='excluded'",(result['id'],))
                    target='/events/edit?'+urlencode({'id':result['id']})
                elif endpoint=='/event-match/decision':
                    item=int(values.get('id',['0'])[0]);decision=values.get('decision',[''])[0]
                    with storage.open_database(path) as db:review_event_match(db,item,decision)
                    target='/review/duplicates'
                else:
                    item=int(values.get('id',['0'])[0]);decision=values.get('decision',[''])[0]
                    with storage.open_database(path) as db:mark_suggestion(db,item,decision)
                    back=values.get('return',['/identity'])[0];p=urlsplit(back)
                    if p.path!='/identity' or p.netloc or p.scheme or any(c in back for c in ('\r','\n','\\')):
                        back='/identity'
                    target=back
                workflow_return=values.get('workflow_return',[''])[0]
                explicit_navigation=(endpoint in ('/metadata/return-to-matching','/metadata/queue-existing-artist','/review/return-event','/review/return-artist') or (endpoint=='/agent/proposals/decision' and decision in ('return_matching','reopen','reopen_rejected','refresh_revision')))
                if workflow_return and not explicit_navigation:
                    parsed=urlsplit(workflow_return)
                    if (parsed.path in ('/workflow/collect','/workflow/review','/workflow/finish','/workflow/recovery')
                        and not parsed.netloc and not parsed.scheme
                        and not any(ord(ch)<32 or ord(ch)==127 for ch in workflow_return)):
                        target=workflow_return
                self._headers(303,'text/plain; charset=utf-8',redirect=target)
            except (ValueError,UnicodeError) as err:
                if endpoint=='/agent/proposals/decision' and 'pid' in locals():
                    try:
                        with storage.open_database(path) as db:
                            p=agent_api.proposal(db,pid)
                        query={'status':p['status'],'review_error':str(err)[:500],'error_proposal':pid}
                        if p['workspace_id'] is not None:
                            query.update(workspace=p['workspace_id'],view='proposals')
                            target='/workflow/review?'+urlencode(query)
                        else:target='/agent/proposals?'+urlencode(query)
                        self._headers(303,'text/plain; charset=utf-8',redirect=target+'#proposal-'+str(pid))
                        return
                    except Exception:pass
                result=('<!doctype html><meta charset="utf-8"><title>Save failed</title><h2>Not saved</h2>'
                        '<p>'+html.escape(str(err))+'</p><p>Use Back in the browser to correct the form.</p>'
                        '<p><a href="/events">Event drafts</a> · <a href="/workflow/review?view=proposals">Agent proposals</a> · <a href="/workflow/recovery">Find / revisit any event or artist</a></p>').encode('utf-8')
                self._headers(400,'text/html; charset=utf-8',len(result));self.wfile.write(result)
            except Exception as err:
                if endpoint=='/plugins/run':
                    # Persist a readable failure result rather than returning
                    # a raw 500 traceback. Do not include browser form secrets.
                    try:
                        issue={'phase':'phase2d_plugin_run','status':'failed',
                               'plugin':(values.get('plugin',['unknown'])[0] if 'values' in locals() else 'unknown')[:45],
                               'date_range':[(values.get('start',[''])[0] if 'values' in locals() else ''),
                                             (values.get('end',[''])[0] if 'values' in locals() else '')],
                               'error':str(err)[-1200:],'duration_seconds':'?',
                               'timestamp_utc':dt.datetime.now(dt.timezone.utc).isoformat()}
                        report=write_run_report(root,issue)
                        target='/plugins?'+urlencode({'report':report.name})
                        self._headers(303,'text/plain; charset=utf-8',redirect=target)
                        return
                    except Exception:pass
                self.send_error(500,'Manager operation failed; see console log')

    with ThreadingHTTPServer((host,port),Handler) as server:
        print(f'\nHendoMusic Manager: http://127.0.0.1:{port}/')
        print(('LAN access enabled. ' if host not in ('127.0.0.1','localhost','::1') else 'Localhost only. ') + ('Password login required.' if authentication.enabled else 'Password login not configured.'))
        print('Press Ctrl+C to stop.')
        if host not in ('127.0.0.1','localhost','::1'):
            print('WARNING: WebUI traffic is HTTP and not encrypted. Only expose it on a trusted LAN.')
        if open_browser:
            webbrowser.open(f'http://127.0.0.1:{port}/')
        try:
            server.serve_forever(poll_interval=.3)
        except KeyboardInterrupt:
            print('\nReview interface stopped.')
