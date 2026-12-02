"""Local agent-proposal review and editing forms."""
from __future__ import annotations
import html
import json
import re
from urllib.parse import urlencode,urlsplit
from . import agent_api, matching_pages, agent_artwork, media_assets, record_recovery


def esc(v):return html.escape(str(v if v is not None else ''),quote=True)


def _field(key,value='',label='',kind='text',limit=200):
    return ('<label class="agent-field">'+esc(label or key.replace('_',' ').title())+
            '<input type="'+esc(kind)+'" name="'+esc(key)+'" value="'+esc(value)+'" maxlength="'+str(limit)+'"></label>')


def _candidate_urls(data,evidence):
    """Extract candidate image URLs from proposal evidence."""
    urls=[]
    primary=data.get('image_candidate_url') or ''
    if primary:urls.append(primary)
    pattern=re.compile(r'https?://[^\s<>"\']+?\.(?:jpeg|jpg|png|webp|avif)(?:\?[^\s<>"\']*)?',re.I)
    for item in evidence:
        for source in (item.get('url',''),item.get('note','')):
            urls.extend(pattern.findall(str(source)))
    result=[]
    for url in urls:
        url=url.rstrip('.,;)]}')
        try:p=urlsplit(url)
        except ValueError:continue
        if p.scheme!='https' or not p.netloc or p.username or p.password or len(url)>2048:continue
        if url not in result:result.append(url)
    return result[:4]


def selected_thumbnail(p,art):
    """Preview the artwork the local Approve action will actually apply.

    A saved Manager thumbnail always wins. A blank filename with a staged
    agent crop means use that crop on approval, unless the reviewer explicitly
    chose no artwork when saving corrections. No image is ever imported by a
    read-only page render.
    """
    if p['type'] not in ('artist_create','artist_metadata'):
        return ('none','')
    payload=p['payload']
    filename=(payload.get('image_filename','') if p['type']=='artist_create'
              else payload.get('fields',{}).get('image_filename',''))
    if filename:
        return ('saved',filename)
    if (p.get('result') or {}).get('review_artwork_mode')=='none':
        return ('none','')
    if art.get('crop'):
        return ('hermes','')
    return ('none','')


def approval_image_token(p,art):
    """Optimistic lock for the artwork shown next to the Approve button."""
    mode,filename=selected_thumbnail(p,art)
    if mode=='saved':return 'saved:'+filename
    if mode=='hermes':return 'hermes:'+str(art['crop'].get('sha256') or '')
    return 'none'


def _approval_image(p,art,pid,root='',csrf='',return_to=''):
    if p['type'] not in ('artist_create','artist_metadata'):
        return ''
    mode,filename=selected_thumbnail(p,art)
    non_artist=(p.get('result') or {}).get('resolution')=='not_performer'
    title=('Thumbnail added to database' if p['status']=='approved' and not non_artist
           else 'Artwork from closed non-performer proposal (not applied)' if non_artist
           else 'Thumbnail selected if proposal is approved' if p['status']=='failed'
           else 'Thumbnail to be added to database')
    out=['<section class="agent-final-art"><h3>'+title+'</h3>']
    # The selected crop is the canvas itself for pending proposals. There is
    # only one photo editor per card; no need to expand Edit Proposal.
    quick=p['status']=='pending' and bool(csrf)
    existing_url=''
    if mode=='saved' and filename:
        try:
            if root and media_assets.asset_path(root,filename):
                existing_url=media_assets.image_url(filename)
        except ValueError:
            pass
    elif mode=='hermes':
        existing_url='/agent/proposals/artwork?id='+str(pid)+'&kind=crop'
    if quick:
        source_url=('/agent/proposals/artwork?id='+str(pid)+'&kind=source'
                    if art.get('source') else '')
        out.extend(['<form method="post" action="/agent/proposals/edit" class="agent-quick-crop">',
                    '<input type="hidden" name="csrf" value="'+esc(csrf)+'">',
                    '<input type="hidden" name="id" value="'+str(pid)+'">',
                    '<input type="hidden" name="edit_mode" value="thumbnail_only">',
                    '<input type="hidden" name="workflow_return" value="'+esc(return_to)+'">',
                    _crop_editor(source_url,existing_url),
                    '<div class="agent-quick-crop-actions"><button type="submit" class="apply agent-save-crop">Save thumbnail</button>',
                    '<span class="muted">Save your crop, then approve the proposal.</span></div></form>'])
    if mode=='saved':
        try:
            src=media_assets.image_url(filename)
            exists=bool(root and media_assets.asset_path(root,filename))
        except ValueError:
            exists=False;src=''
        if exists:
            if not quick:
                out.append('<img class="agent-final-image" src="'+esc(src)+'" alt="Final selected artist thumbnail">')
            out.append('<p class="muted">'+('Saved correction, selected for approval.' if p['status'] in ('pending','failed') or non_artist
                      else 'Approved artist thumbnail.' if p['status']=='approved' else 'Proposal thumbnail, not applied.')+' <span class="agent-filename">'+esc(filename)+'</span></p>')
        else:
            out.append('<p class="agent-art-warning">Selected filename '+esc(filename)+
                       ' is not available in Manager media. Approval will fail until corrected.</p>')
    elif mode=='hermes':
        if not quick:
            out.append('<img class="agent-final-image" src="/agent/proposals/artwork?id='+str(pid)+
                       '&amp;kind=crop" alt="Agent thumbnail">')
        out.append('<p class="muted">'+('Candidate only; no artist was created.' if non_artist else
                   'Agent crop selected.')+'</p>')
    else:
        out.append('<p class="muted">No thumbnail will be added by this proposal.'
                   +(' You explicitly selected no artwork.' if (p.get('result') or {}).get('review_artwork_mode')=='none'
                     else ' No image has been selected.')+'</p>')
    out.append('</section>')
    return ''.join(out)


def _images(p,art=None,pid=None,root='',csrf='',return_to=''):
    """Compact, side-by-side review of candidate, original and chosen artwork."""
    data=p['payload'];evidence=p['evidence'];art=art or {}
    if p['type'] not in ('artist_create','artist_metadata'):
        return ''
    out=['<div class="agent-artwork-overview">']
    out.append('<div class="agent-artwork-cell"><h3>Agent thumbnail (200 × 200)</h3>')
    if art.get('crop'):
        out.append('<img class="agent-submitted" src="/agent/proposals/artwork?id='+str(pid)+
                   '&amp;kind=crop" alt="Agent crop"><small>Suggested crop</small>')
    else:out.append('<p class="muted">No submitted crop</p>')
    out.append('</div>')
    out.append('<div class="agent-artwork-cell"><h3>Original submitted photograph</h3>')
    if art.get('source'):
        out.append('<img class="agent-original" src="/agent/proposals/artwork?id='+str(pid)+
                   '&amp;kind=source" alt="Original reference photo"><small>Available for recropping</small>')
    else:out.append('<p class="muted">No original uploaded</p>')
    if art.get('source_url'):
        out.append('<a href="'+esc(art['source_url'])+'" target="_blank" rel="noopener noreferrer" title="Research image candidate">Open original URL</a>')
    out.append('</div>')
    out.append('<div class="agent-artwork-cell agent-current-art">'+_approval_image(p,art,pid,root,csrf,return_to)+'</div>')
    out.append('</div>')
    urls=[url for url in _candidate_urls(data,evidence) if url!=art.get('source_url')]
    if urls:
        out.append('<details class="agent-source-links"><summary>Additional source artwork links ('+
                   str(len(urls))+')</summary><ul>')
        for url in urls:
            out.append('<li><a href="'+esc(url)+'" target="_blank" rel="noopener noreferrer" title="Research image candidate">'+esc(url)+'</a></li>')
        out.append('</ul></details>')
    return ''.join(out)

def _crop_editor(source_url="",existing_url=""):
    """Reuse the installed metadata_image.js cropper without duplicate filename inputs."""
    return ('<section class="thumb-editor" tabindex="0" aria-label="Thumbnail editor"'+
            (' data-existing-url="'+esc(existing_url)+'"' if existing_url else '')+'>'
            '<div class="thumb-row"><div><canvas width="200" height="200" aria-label="Crop preview"></canvas>'
            '<p class="thumb-note">Square crop · 200 × 200 JPEG</p></div><div>'
            '<label>Select image (JPG, PNG, WebP, AVIF)<input type="file" accept="image/*" class="crop-file"></label>'+
            ('<button type="button" class="agent-load-source" data-src="'+esc(source_url)+'">Load original into cropper</button>' if source_url else '')+
            '<label>Zoom<input type="range" class="crop-zoom" min="1" max="3" value="1" step="0.05"></label>'
            '<p class="thumb-note">Drag to position the crop; select a file or paste an image (Ctrl+V).</p>'
            '<input type="hidden" name="image_data" value="" class="crop-result">'
            '</div></div></section>')


def _artist_metadata_context(db,data):
    """Full editable artist values, including the original legacy name fallback."""
    row=db.execute("""SELECT original_name,display_name,website_url,style_text,
                        image_filename,research_status FROM artists WHERE id=?""",
                   (data.get('id'),)).fetchone()
    if not row:
        return {'original_name':'','display_name':'','website_url':'',
                'style_text':'','image_filename':'','research_status':'unreviewed'}
    existing=dict(zip(('original_name','display_name','website_url','style_text',
                       'image_filename','research_status'),row))
    changes=data.get('fields') or {}
    if 'research_status' not in changes and db.execute("SELECT 1 FROM artist_research_requests WHERE artist_id=? AND state='requested'",(data.get('id'),)).fetchone():
        existing['research_status']='confirmed' if any(changes.get(k) for k in ('website_url','style_text','genre','image_filename','image_url')) else 'no_reliable_information_found'
    for key in ('display_name','website_url','style_text','image_filename','research_status'):
        if key in changes:
            existing[key]=changes[key]
    if not existing['display_name']:
        existing['display_name']=existing['original_name']
    # Agent clients may submit genre as an alias for the catalog style.
    if 'style_text' not in changes and 'genre' in changes:
        existing['style_text']=changes['genre']
    return existing


def _research_status_field(value):
    choices=(('confirmed','Confirmed, research complete'),
             ('no_reliable_information_found','No reliable information found'),
             ('unreviewed','Needs research'),
             ('intentionally_skipped','Intentionally skipped'),
             ('not_applicable','Not applicable'))
    return ('<label class="agent-field">Research status<select name="research_status">'+
            ''.join('<option value="'+esc(key)+'"'+(' selected' if key==value else '')+'>'+esc(label)+'</option>'
                    for key,label in choices)+'</select></label>')


def _editor(p,csrf,art=None,db=None):
    art=art or {}
    data=p['payload'];kind=p['type']
    out=['<details class="agent-edit"><summary>Edit proposal before approval</summary>',
         '<form method="post" action="/agent/proposals/edit">',
         '<input type="hidden" name="csrf" value="'+esc(csrf)+'">',
         '<input type="hidden" name="id" value="'+str(p['id'])+'">',
         '<input type="hidden" name="edit_mode" value="'+(kind if kind in ('artist_create','artist_metadata') else 'json')+'">',
         '<p class="muted">Edits apply to the catalog after approval.</p>',
         '<div class="agent-fields">',
         _field('summary',p['summary'],'Review summary','text',400)]
    if kind=='artist_create':
        out.extend([
            _field('advertised_name',data.get('advertised_name',''),'Advertised name (must match workspace act)'),
            _field('canonical_name',data.get('canonical_name') or data.get('display_name') or data.get('advertised_name'),
                   'Canonical artist / band name'),
            _field('display_name',data.get('display_name',''),'Public artist display name'),
            _field('website_url',data.get('website_url',''),'Website URL','url',2048),
            _field('genre',data.get('genre',''),'Genre / style'),
            _field('image_candidate_url',data.get('image_candidate_url') or next(iter(_candidate_urls(data,p['evidence'])),'') ,
                   'Image candidate URL (research only)','url',2048),
            _field('image_filename',data.get('image_filename',''),'Existing Manager thumbnail filename', 'text',180),
        ])
        out.append('</div>')
        out.append('<fieldset class="agent-art-choices"><legend>Artwork choice when saving corrections</legend>')
        mode,_=selected_thumbnail(p,art)
        out.append('<label><input type="radio" name="art_choice" value="keep"'+
                   (' checked' if mode!='hermes' else '')+'> '+
                   ('Keep the selected thumbnail' if mode=='saved' else 'Do not add artwork')+'</label>')
        if art.get('crop'):
            out.append('<label><input type="radio" name="art_choice" value="hermes"'+
                       (' checked' if mode=='hermes' else '')+'> Use agent thumbnail</label>')
        out.append('</fieldset><p class="muted">Use the thumbnail editor above to replace the image.</p>')
    elif kind=='artist_metadata' and db is not None:
        current=_artist_metadata_context(db,data)
        patch=data.get('fields') or {}
        out.extend([
            '<div class="agent-field"><b>Existing catalog identity (preserved)</b><div class="agent-original-name">'+
                esc(current['original_name'])+'</div></div>',
            _field('display_name',current['display_name'],'Public artist display name'),
            _field('website_url',current['website_url'],'Website URL','url',2048),
            _field('genre',current['style_text'],'Genre / style'),
            _field('image_candidate_url',data.get('image_candidate_url') or next(iter(_candidate_urls(data,p['evidence'])),'') ,
                   'Image candidate URL (research only)','url',2048),
            _field('image_filename',current['image_filename'],'Existing Manager thumbnail filename','text',180),
            _research_status_field(patch.get('research_status') or ('confirmed' if any(patch.get(k) for k in ('website_url','style_text','image_filename')) else current['research_status'])),
            '</div>',
            '<p class="muted">Updates the existing artist and preserves event links.</p>'
        ])
        out.append('<fieldset class="agent-art-choices"><legend>Artwork choice when saving corrections</legend>')
        mode,_=selected_thumbnail(p,art)
        out.append('<label><input type="radio" name="art_choice" value="keep"'+
                   (' checked' if mode!='hermes' else '')+'> '+
                   ('Keep selected thumbnail' if mode=='saved' else 'Do not add new artwork')+'</label>')
        if art.get('crop'):
            out.append('<label><input type="radio" name="art_choice" value="hermes"'+
                       (' checked' if mode=='hermes' else '')+'> Use agent thumbnail</label>')
        out.append('</fieldset><p class="muted">Use the thumbnail editor above to replace the image.</p>')
    else:
        out.extend(['</div>',
                    '<label class="agent-field">Proposed payload (JSON)<textarea name="payload_json" rows="12">'+
                    esc(json.dumps(data,ensure_ascii=False,indent=2))+'</textarea></label>'])
        if kind=='artist_metadata':
            out.append('<fieldset class="agent-art-choices"><legend>Artwork choice when saving corrections</legend>')
            mode,_=selected_thumbnail(p,art)
            out.append('<label><input type="radio" name="art_choice" value="keep"'+
                       (' checked' if mode!='hermes' else '')+'> '+
                       ('Keep selected thumbnail' if mode=='saved' else 'Do not add new artwork')+'</label>')
            if art.get('crop'):
                out.append('<label><input type="radio" name="art_choice" value="hermes"'+
                           (' checked' if mode=='hermes' else '')+'> Use agent thumbnail</label>')
            out.append('</fieldset><p class="muted">Use the thumbnail editor above to replace the image.</p>')
    out.append('<label class="agent-field">Research evidence (JSON array)<textarea name="evidence_json" rows="7">'+
               esc(json.dumps(p['evidence'],ensure_ascii=False,indent=2))+'</textarea></label>')
    out.append('<button class="apply" type="submit">Save corrections</button></form></details>')
    return ''.join(out)


def _decision_form(csrf,pid,decision,label):
    return ('<form method="post" action="/agent/proposals/decision" class="agent-recovery">'
            '<input type="hidden" name="csrf" value="'+esc(csrf)+'"><input type="hidden" name="id" value="'+str(pid)+'">'
            '<input type="hidden" name="decision" value="'+esc(decision)+'"><button type="submit" class="secondary">'+esc(label)+'</button></form>')


def page(db,csrf,args):
    state=(args.get('status') or ['pending'])[0]
    if state not in ('pending','approved','rejected','processing','failed','all'):state='pending'
    raw_workspace=(args.get('workspace') or [''])[0]
    scoped=int(raw_workspace) if str(raw_workspace).isdecimal() else None
    rows=agent_api.list_proposals(db,state,100,0) if scoped is None else [
        dict(zip(('id','type','workspace_id','status','summary','submitted_at_utc','reviewed_at_utc','reviewer_note'),r))
        for r in db.execute('''SELECT id,proposal_type,workspace_id,status,summary,created_at_utc,
          reviewed_at_utc,reviewer_note FROM agent_proposals
          WHERE workspace_id=? AND (?='all' OR status=?) ORDER BY id DESC LIMIT 100''',
          (scoped,state,state))]
    counts=(dict(db.execute('SELECT status,COUNT(*) FROM agent_proposals GROUP BY status')) if scoped is None
            else dict(db.execute('SELECT status,COUNT(*) FROM agent_proposals WHERE workspace_id=? GROUP BY status',(scoped,))))
    counts['all']=sum(counts.values())
    parts=['<section class="box"><h2>Agent proposals</h2>',
           '<p>Proposals require your approval.</p>',
           '<p>'+' · '.join('<a href="'+('/workflow/review' if args.get('_embedded') else '/agent/proposals')+'?'+esc(urlencode({'status':s, **({'workspace':scoped} if scoped is not None else {}), **({'view':'proposals'} if args.get('_embedded') else {})}))+'">'+esc(s.title())+' ('+str(counts.get(s,0))+')</a>'
                            for s in ('pending','approved','rejected','failed','processing','all'))+'</p></section>']
    error=(args.get('review_error') or [''])[0]
    if error:parts.append('<p class="agent-recovery" role="alert"><strong>Proposal '+esc((args.get('error_proposal') or [''])[0])+' needs attention:</strong> '+esc(error)+' Review the current proposal state below.</p>')
    if not rows:parts.append('<section class="box">No proposals in this view.</section>')
    for p in rows:
        full=agent_api.proposal(db,p['id'])
        payload=full['payload'];evidence=full['evidence']
        parts.append('<section class="box" id="proposal-'+str(p['id'])+'"><div class="row"><strong>#'+str(p['id'])+' · '+esc(p['type'].replace('_',' ').title())+'</strong>'
                     '<span class="tag">'+esc('resolved: not a performer' if (full.get('result') or {}).get('resolution')=='not_performer' else p['status'])+'</span></div>')
        if p['type']=='artist_create':
            # Show the actual proposal fields BEFORE justification and artwork.
            # An absent website/genre must be visible without opening JSON.
            names=(('Advertised name',payload.get('advertised_name','')),
                   ('Canonical artist',payload.get('canonical_name') or payload.get('display_name') or ''),
                   ('Display name',payload.get('display_name','')))
            parts.append('<div class="agent-proposed-head"><div class="agent-name-grid">'+''.join(
                '<div class="agent-name-item"><span class="agent-field-label">'+esc(label)+'</span>'
                '<strong>'+esc(value or 'Not supplied')+'</strong></div>' for label,value in names)+'</div>')
            web=payload.get('website_url','') or ''
            try:
                parsed=urlsplit(web)
                safe_web=parsed.scheme in ('https','http') and bool(parsed.netloc) and not (parsed.username or parsed.password)
            except ValueError:safe_web=False
            parts.append('<div class="agent-detail-line"><span><b>Website:</b> '+
                         ('<a href="'+esc(web)+'" target="_blank" rel="noopener noreferrer">'+esc(web)+'</a>'
                          if safe_web else '<span class="agent-missing">Not supplied</span>')+
                         '</span><span><b>Genres:</b> '+
                         (esc(payload.get('genre')) if payload.get('genre') else '<span class="agent-missing">Not supplied</span>')+
                         '</span></div></div>')
        elif p['type']=='artist_metadata':
            current=_artist_metadata_context(db,payload)
            original=current['original_name']
            display=current['display_name']
            parts.append('<div class="agent-proposed-head"><div class="agent-name-grid">'
                         '<div class="agent-name-item"><span class="agent-field-label">Existing catalog artist</span>'
                         '<strong>'+esc(original or payload.get('id',''))+'</strong></div>'
                         '<div class="agent-name-item"><span class="agent-field-label">Public display name</span>'
                         '<strong>'+esc(display or 'Not supplied')+'</strong></div></div>'
                         '<div class="agent-detail-line"><span><b>Website:</b> '+
                         esc(current['website_url'] or 'Not supplied')+'</span><span><b>Genres:</b> '+
                         esc(current['style_text'] or 'Not supplied')+'</span></div></div>')
        parts.append('<p class="agent-justification">'+esc(p['summary'])+'</p>')
        parts.append('<p class="muted agent-submitted-meta">Workspace '+esc(p['workspace_id'] or '(none)')+' · Submitted '+esc(p['submitted_at_utc'])+'</p>')
        art=agent_artwork.info(args.get('_root') or '',p['id']) if args.get('_root') else {}
        back=('/workflow/review?'+urlencode({'workspace':scoped,'view':'proposals','status':state})
              if args.get('_embedded') and scoped is not None else '/agent/proposals?'+urlencode({'status':state,**({'workspace':scoped} if scoped is not None else {})}))
        parts.append(_images(full,art,p['id'],args.get('_root') or '',csrf,back))
        parts.append('<details><summary>Inspect proposed data and evidence</summary><pre style="white-space:pre-wrap;overflow-wrap:anywhere">'
                     +esc(json.dumps(payload,indent=2,ensure_ascii=False))+'</pre>')
        if evidence:
            parts.append('<h3>Evidence</h3><ul>')
            for item in evidence:
                parts.append('<li>'+esc(item.get('url',''))+' '+esc(item.get('note',''))+'</li>')
            parts.append('</ul>')
        parts.append('</details>')
        if full.get('result') and full['result'].get('resolution')=='not_performer':
            parts.append('<p class="agent-resolution">Resolved as <strong>not a performer</strong>. '
                         'No artist was created; original events were retained.</p>')
        if p['type']=='artist_create' and p['status'] in ('pending','failed'):
            from . import catalog_metadata as artist_meta
            try:
                existing=artist_meta._existing_artist_for_approval(
                    db,payload.get('advertised_name',''),payload.get('canonical_name',''),
                    payload.get('display_name',''))
                if existing:
                    row=db.execute('SELECT original_name,display_name FROM artists WHERE id=?',(existing,)).fetchone()
                    params={'artist':existing}
                    if p['workspace_id'] is not None:params['workspace']=p['workspace_id']
                    parts.append('<p class="agent-recovery"><strong>Existing catalog artist: '+
                        esc(row[1] or row[0])+'</strong> · <a href="/workflow/recovery?'+
                        esc(urlencode(params))+'">View / edit existing artist</a>. '
                        'Approval updates that record instead of creating a duplicate. '
                        'Existing event names and links are retained.</p>')
            except ValueError as err:
                parts.append('<p class="agent-recovery" role="alert">'+esc(err)+'</p>')
        if p['status']=='failed':
            parts.append('<div class="toolbar" style="margin-top:12px">'
                         '<form action="/agent/proposals/decision" method="post" class="agent-recovery">'
                         '<input type="hidden" name="csrf" value="'+esc(csrf)+'">'
                         '<input type="hidden" name="id" value="'+str(p['id'])+'">'
                         '<input type="hidden" name="decision" value="approve_failed">'
                         +('<input type="hidden" name="expected_artwork" value="'+
                           esc(approval_image_token(full,art))+'">' if full['type'] in
                           ('artist_create','artist_metadata') else '')+
                         '<button type="submit" class="apply">Approve anyway</button></form>'
                         '<form action="/agent/proposals/decision" method="post" class="agent-recovery">'
                         '<input type="hidden" name="csrf" value="'+esc(csrf)+'">'
                         '<input type="hidden" name="id" value="'+str(p['id'])+'">'
                         '<input type="hidden" name="decision" value="reopen">'
                         '<button type="submit" class="secondary">Reopen for editing</button></form></div>')
        if p['status']=='pending':
            parts.append(_editor(full,csrf,art,db))
            parts.append('<div class="toolbar" style="margin-top:12px">')
            for decision,label in (('approve','Approve proposed change'),('reject','Reject')):
                parts.append('<form action="/agent/proposals/decision" method="post" style="display:inline">'
                             '<input type="hidden" name="csrf" value="'+esc(csrf)+'">'
                             '<input type="hidden" name="id" value="'+str(p['id'])+'">'
                             '<input type="hidden" name="decision" value="'+decision+'">'
                             +('<input type="hidden" name="expected_artwork" value="'+
                               esc(approval_image_token(full,art))+'">' if decision=='approve' and
                               full['type'] in ('artist_create','artist_metadata') else '')+
                             '<button class="apply" type="submit">'+label+'</button></form>')
            parts.append('</div>')
        if full['type']=='artist_create' and p['status'] in ('pending','failed'):
            parts.append('<details class="agent-classify"><summary>Not a performer? Confirm that finding</summary>'
                         '<p>Removes incorrect performer links and remembers '
                         'the phrase for future imports. Event titles and source text are preserved.</p>'
                         '<form action="/agent/proposals/decision" method="post">'
                         '<input type="hidden" name="csrf" value="'+esc(csrf)+'">'
                         '<input type="hidden" name="id" value="'+str(p['id'])+'">'
                         '<input type="hidden" name="decision" value="not_performer">'
                         '<button type="submit" class="apply">Confirm: not a performer</button></form></details>')
        if p['status']=='rejected':
            parts.append('<form action="/agent/proposals/decision" method="post" class="agent-recovery">'
                         '<input type="hidden" name="csrf" value="'+esc(csrf)+'">'
                         '<input type="hidden" name="id" value="'+str(p['id'])+'">'
                         '<input type="hidden" name="decision" value="reopen_rejected">'
                         '<button type="submit" class="secondary">Reopen for editing / approval</button></form>')
        if p['status']=='pending' and p['type'] in agent_api.CATALOG_PATCH:
            table={'artist_metadata':'artists','venue_metadata':'venues','event_metadata':'events'}[p['type']]
            from .finalize_legacy import canonical_id
            target=canonical_id(db,p['type'].split('_')[0],payload.get('id')) if p['type']!='event_metadata' else payload.get('id')
            current=db.execute(f'SELECT revision FROM {table} WHERE id=?',(target,)).fetchone()
            if current and (current[0]!=payload.get('expected_revision') or target!=payload.get('id')):
                parts.append('<p><strong>The catalog or event changed since submission.</strong> Refresh against the current revision, then review the proposed fields before approval.</p>'+_decision_form(csrf,p['id'],'refresh_revision','Refresh proposal for editing'))
        if p['type'] in ('artist_create','artist_match') and p['workspace_id'] and p['status'] in ('pending','failed','rejected'):
            from .canonical import normalize_name
            key=normalize_name(payload.get('advertised_name',''))
            from .catalog_metadata import workspace_catalog
            if key in workspace_catalog(db,p['workspace_id'])['unlinked_acts']:
                parts.append(_decision_form(csrf,p['id'],'return_matching','Return name to matching / split'))
        parts.append(record_recovery.event_links(db,csrf,full))
        parts.append(record_recovery.artist_recovery_link(db,full))
        if p['reviewer_note']:parts.append('<p class="note">'+esc(p['reviewer_note'])+'</p>')
        if p['status']=='approved' and full['result']:
            parts.append('<details><summary>Applied result and edit history</summary><pre>'+esc(json.dumps(full['result'],indent=2))+'</pre></details>')
        parts.append('</section>')
    out=matching_pages.wrap(''.join(parts),'Agent proposals')
    return out.replace('</head>', '''<style>
.agent-recovery,.agent-classify{margin:12px 0}.agent-classify{padding:10px 13px;border:1px solid #cdd7e3;border-radius:8px}.agent-classify>summary{font-weight:600;cursor:pointer}.agent-classify p{font-size:13px}.agent-classify button{margin:7px 0}.agent-resolution{border-left:4px solid #357f65;padding:9px 12px;background:#edf8f2}
.agent-artwork-overview{display:grid;grid-template-columns:minmax(0,.65fr) minmax(0,.65fr) minmax(0,2fr);gap:10px;margin:11px 0}
.agent-artwork-cell{border:1px solid #dae4ed;border-radius:9px;padding:12px;min-width:0;background:#fafcfe}
.agent-artwork-cell h3,.agent-artwork-cell .agent-final-art h3{font-size:14px;margin:0 0 8px}
.agent-artwork-cell>img{width:135px;height:135px;max-width:100%;object-fit:contain;display:block;border-radius:6px;background:#edf1f6}
.agent-artwork-cell small,.agent-artwork-cell a{font-size:12px;display:block;margin-top:5px;overflow-wrap:anywhere}
.agent-artwork-cell .agent-final-art{padding:0;border:0;background:none;margin:0}
.agent-artwork-cell .agent-final-image{width:200px;height:200px;max-width:100%}
.agent-artwork-cell .agent-final-art p{font-size:12px;line-height:1.3}
.agent-quick-crop{margin:0}
.agent-quick-crop .thumb-editor{padding:0;border:0;background:transparent}
.agent-quick-crop .thumb-row{gap:12px;flex-wrap:wrap}
.agent-quick-crop .thumb-row>div:last-child{flex:1 1 170px;min-width:150px}
.agent-quick-crop .crop-file{display:block;width:100%;margin-top:5px}
.agent-quick-crop .crop-zoom{display:block;margin:5px 0}
.agent-quick-crop label{display:block;font-size:12px;font-weight:600}
.agent-quick-crop .thumb-note{margin:5px 0;font-size:11px}
.agent-quick-crop-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:9px 0}
.agent-quick-crop-actions .muted{font-size:12px}
@media(max-width:900px){.agent-artwork-overview{grid-template-columns:repeat(2,minmax(0,1fr))}.agent-current-art{grid-column:1/-1}}
@media(max-width:560px){.agent-artwork-overview{grid-template-columns:1fr}.agent-current-art{grid-column:auto}}
.agent-identity{padding:9px 12px;background:#f2f6fb;border-radius:6px;margin-bottom:10px;line-height:1.8}
.agent-image-grid{display:flex;gap:14px;flex-wrap:wrap;margin:9px 0 15px}
.agent-image-grid a{display:block;max-width:180px;overflow-wrap:anywhere}
.agent-image-grid img,.agent-existing{width:160px;height:160px;object-fit:contain;background:#f0f3f7;border-radius:6px;border:1px solid #d6dce5;display:block}
.agent-image-grid small{display:block}
.agent-final-art{margin:16px 0;padding:12px 15px;border:1px solid #c3d2e2;border-radius:7px;background:#f3f7fc}
.agent-final-art h3{margin:0 0 10px}.agent-final-art p{margin:8px 0 0}
.agent-final-image{display:block;width:200px;height:200px;object-fit:contain;background:white;border:1px solid #b8c9db;border-radius:7px}
.agent-filename{font-family:ui-monospace,monospace;font-size:12px;overflow-wrap:anywhere}
.agent-art-warning{color:#9d3434;font-weight:600}
.agent-source-links{margin:12px 0}.agent-source-links li{overflow-wrap:anywhere}
.agent-art-choices{margin:14px 0;padding:12px;border:1px solid #cdd7e3;border-radius:6px}.agent-art-choices label{display:block;margin:8px 0;font-weight:400}.agent-art-choices input{margin-right:7px}
.agent-edit{margin:12px 0;border:1px solid #cfdae8;border-radius:8px;padding:12px}
.agent-fields{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:12px 0}
.agent-field{display:block;min-width:0;font-size:13px;font-weight:600;margin:10px 0}
.agent-field input,.agent-field textarea,.agent-field select{display:block;width:100%;margin-top:5px;font:inherit;font-size:14px;border:1px solid #b8c4d2;border-radius:5px;padding:8px}
.agent-field textarea{white-space:pre-wrap;font-family:ui-monospace,monospace;resize:vertical}
.agent-original-name{padding:8px 0;font-weight:600}.agent-art-crop{margin:12px 0}
@media(max-width:680px){.agent-fields{grid-template-columns:1fr}}
.agent-proposed-head{border:1px solid #d6e3ef;background:#f0f6fc;border-radius:9px;padding:12px 15px;margin:10px 0 8px}
.agent-name-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.agent-name-item{min-width:0;overflow-wrap:anywhere}
.agent-name-item .agent-field-label{display:block;font-size:12px;color:#4f6e87;font-weight:650;margin-bottom:3px}
.agent-name-item strong{display:block;font-size:17px;font-weight:750;line-height:1.3;color:#173956}
.agent-detail-line{display:flex;flex-wrap:wrap;column-gap:30px;row-gap:5px;margin-top:10px;border-top:1px solid #d4e0ed;padding-top:9px;font-size:14px;overflow-wrap:anywhere}
.agent-detail-line b{color:#193d5b}.agent-detail-line a{overflow-wrap:anywhere}
.agent-missing{color:#708394;font-style:italic}.agent-justification{font-weight:400;line-height:1.45;margin:9px 0!important}
.agent-submitted-meta{font-size:12px;margin:5px 0!important}
@media(max-width:760px){.agent-name-grid{grid-template-columns:1fr}.agent-name-item strong{font-size:16px}}
</style></head>''')
