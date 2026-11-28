"""Catalog metadata review pages."""
from __future__ import annotations
from urllib.parse import urlencode,quote
from . import event_reconciliation_pages as ui
from . import catalog_metadata as core
from .event_reconciliation import workspace

h=ui.h

CSS='''<style>
.metadata-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.metadata-grid label{display:block;font-size:13px}
.metadata-grid input,.metadata-grid select,.metadata-grid textarea{width:100%;padding:8px;min-width:0}
.metadata-grid textarea{grid-column:1/-1}
.metadata-item summary{cursor:pointer;font-weight:600}
.metadata-nav{display:flex;flex-wrap:wrap;gap:10px;margin:14px 0}
.metadata-nav a{background:#e5edf6;padding:7px;border-radius:6px}
.metadata-item{border:1px solid #dce1e8;border-radius:8px;padding:10px 14px;margin:8px 0;background:white}
.metadata-item small{color:#566173}.metadata-actions{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.metadata-actions form{display:inline}
@media(max-width:650px){.metadata-grid{grid-template-columns:1fr}}
</style>'''


def wrap(body,title):
    return ui._wrap(body,title).replace('</head>',CSS+'</head>')


def hidden(csrf,wid,extra={}):
    return ('<input type="hidden" name="csrf" value="'+h(csrf)+'">'
            '<input type="hidden" name="workspace" value="'+str(wid)+'">'+
            ''.join('<input type="hidden" name="'+h(k)+'" value="'+h(v)+'">' for k,v in extra.items()))


def form_text(name,val='',label=None,typ='text',limit=2048):
    return '<label>'+h(label or name.replace('_',' ').title())+'<input name="'+h(name)+'" type="'+h(typ)+'" maxlength="'+str(limit)+'" value="'+h(val)+'"></label>'


def status_select(current='unreviewed'):
    names={'unreviewed':'Needs research','confirmed':'Information checked','no_reliable_information_found':'No reliable info available',
           'not_applicable':'Not applicable','intentionally_skipped':'Skip research'}
    return '<label>Research status<select name="research_status">'+''.join('<option value="'+h(key)+'"'+(' selected' if key==current else '')+'>'+h(label)+'</option>' for key,label in names.items())+'</select></label>'


def group_skip(csrf,wid,kind,key):
    return ('<form method="post" action="/metadata/skip">'+hidden(csrf,wid,{'category':kind,'item_key':key,'reason':'no_reliable_information'})+
            '<button class="secondary" title="Hide from this workspace metadata queue without inventing data">No info needed / skip</button></form>')


def catalog_form(csrf,wid,kind,aid,item):
    fields= ('display_name','website_url','image_url','style_text') if kind=='artist' else ('display_name','town','website_url','maps_url','image_url')
    labels={'style_text':'Genre / style','website_url':'Website URL','image_url':'Thumbnail URL','maps_url':'Maps URL','town':'Town','display_name':'Display name'}
    content=['<form action="/metadata/catalog" method="post">',hidden(csrf,wid,{'entity_type':kind,'entity_id':aid,'revision':item['revision']}),'<div class="metadata-grid">']
    for field in fields:
        content.append(form_text(field,item.get(field,''),labels.get(field), 'url' if field.endswith('_url') else 'text',2048 if field.endswith('_url') else 200))
    content.append(status_select(item['research_status']))
    content.append('</div><button type="submit">Save '+kind+' metadata</button></form>')
    return ''.join(content)


def workspace_page(db,csrf,params):
    raw=(params.get('workspace') or [''])[0]
    wid=workspace(db,int(raw) if raw.isdecimal() else None)['id']
    allmode=(params.get('show') or ['needs'])[0]=='all'
    info=core.workspace_catalog(db,wid,include_all=allmode)
    out=['<div class="box"><h2>Workspace metadata</h2><p>Only active events are shown. '
         'Optional fields may remain blank.</p>',
         '<form method="get" action="/metadata">Workspace <select name="workspace">']
    for id,start,end in db.execute('SELECT id,start_date,end_date FROM workspaces ORDER BY id DESC'):
        out.append('<option value="'+str(id)+'"'+(' selected' if id==wid else '')+'>'+h(start)+' to '+h(end)+'</option>')
    out.append('</select> <button>Open workspace</button></form></div>')
    out.append('<div class="metadata-nav"><a href="#new-acts">Unmatched acts ('+str(len(info['unlinked_acts']))+')</a>'
               '<a href="#new-venues">Unmatched venues ('+str(len(info['unlinked_venues']))+')</a>'
               '<a href="#artists">Catalog artists ('+str(len(info['artist_items']))+')</a>'
               '<a href="#venues">Catalog venues ('+str(len(info['venue_items']))+')</a>'
               '<a href="#special">Event posters / links ('+str(len(info['special']))+')</a>'
               '<a href="/metadata/url-groups?workspace='+str(wid)+'">Shared-URL identity groups</a></div>')

    out.append('<h2 id="new-acts">Unmatched performers</h2><p>One artist can link all matching names in this workspace. '
               'For an existing performer, use Match artist instead. Generic titles do not require artist records.</p>')
    for key,act_list in sorted(info['unlinked_acts'].items(),key=lambda x:x[0])[:110]:
        act,eid,name=act_list[0]
        out.append('<details class="metadata-item"><summary>'+h(name)+' <small>('+str(len(act_list))+' occurrences)</small></summary>'
                   '<p><a href="/review/artist?'+h(urlencode({'workspace':wid,'event':eid,'act':act}))+'">Match to existing artist</a> · '
                   '<a href="/events/edit?id='+quote(eid)+'">View event</a></p>'
                   '<form method="post" action="/metadata/create-artist">'+hidden(csrf,wid,{'name':name})+'<div class="metadata-grid">'
                   +form_text('display_name',name,'Display name')+form_text('website','','Artist website','url')
                   +form_text('genre','','Genre / style')+form_text('image','','Thumbnail URL','url')
                   +'</div><button>Create new artist and link '+str(len(act_list))+' occurrence(s)</button></form>'
                   +group_skip(csrf,wid,'artist',key)+'</details>')
    if not info['unlinked_acts']:out.append('<div class="box">No unlinked performer names.</div>')

    out.append('<h2 id="new-venues">Unmatched venues</h2><p>Create a venue once and assign it to all matching events in this workspace. '
               'If it already exists, use Match venue instead.</p>')
    for key,entries in sorted(info['unlinked_venues'].items(),key=lambda x:x[0])[:100]:
        eid,title,date,advertised=entries[0]
        out.append('<details class="metadata-item"><summary>'+h(advertised)+' <small>('+str(len(entries))+' event(s))</small></summary>'
                   '<p><a href="/review/venue?'+h(urlencode({'workspace':wid,'event':eid}))+'">Match to existing venue</a></p>'
                   '<form method="post" action="/metadata/create-venue">'+hidden(csrf,wid,{'name':advertised})+'<div class="metadata-grid">'
                   +form_text('display_name',advertised,'Display name')+form_text('town','','Town')
                   +form_text('website','','Venue website','url')+form_text('maps','','Maps link','url')
                   +form_text('image','','Thumbnail URL','url')+'</div>'
                   '<button>Create venue for '+str(len(entries))+' event(s)</button></form>'
                   +group_skip(csrf,wid,'venue',key)+'</details>')
    if not info['unlinked_venues']:out.append('<div class="box">No unmatched venues.</div>')

    switch=('<a href="/metadata?'+h(urlencode({'workspace':wid,'show':'needs' if allmode else 'all'}))+'">'
            +('Show only unresearched records' if allmode else 'Show all linked artists and venues')+'</a>')
    out.append('<h2 id="artists">Existing catalog artists</h2><p>Default view shows artists with no website, image or genre and no research decision. '
               +switch+'</p>')
    for aid,item,examples in sorted(info['artist_items'],key=lambda r:(r[1]['display_name'].casefold(),r[0]))[:80]:
        name=item['display_name'] or db.execute('SELECT original_name FROM artists WHERE id=?',(aid,)).fetchone()[0]
        item=dict(item);item['display_name']=name
        out.append('<details class="metadata-item"><summary>'+h(name)+' <small>('+str(len(examples))+' appearances)</small></summary>'
                   +catalog_form(csrf,wid,'artist',aid,item)+'</details>')
    if not info['artist_items']:out.append('<div class="box">No catalog artists need attention.</div>')

    out.append('<h2 id="venues">Existing catalog venues</h2><p>Edit linked venues in place. '+switch+'</p>')
    for vid,item,examples in sorted(info['venue_items'],key=lambda r:(r[1]['display_name'].casefold(),r[0]))[:80]:
        out.append('<details class="metadata-item"><summary>'+h(item['display_name'])+' <small>('+str(len(examples))+' events)</small></summary>'
                   +catalog_form(csrf,wid,'venue',vid,item)+'</details>')
    if not info['venue_items']:out.append('<div class="box">No catalog venues need attention.</div>')

    out.append('<h2 id="special">Festival / special-event artwork and links</h2><p>Event posters take priority over performer thumbnails. '
               'These fields belong to the event, not a fictitious artist.</p>')
    for eid,title,date,advertised,venue_id,tags,event_url,artwork,description,pref,rev in info['special'][:100]:
        out.append('<details class="metadata-item"><summary>'+h(title)+' <small>'+h(date)+'</small></summary>'
                   '<p><a href="/events/edit?id='+quote(eid)+'">Full event editor and individual artist links</a></p>'
                   '<form method="post" action="/metadata/event">'+hidden(csrf,wid,{'event':eid,'revision':rev})+'<div class="metadata-grid">'
                   +form_text('event_url',event_url,'Event website','url')
                   +form_text('artwork_url',artwork,'Event poster URL','url')
                   +'<label>Thumbnail preference<select name="image_preference">'+''.join('<option value="'+h(option)+'"'+(' selected' if pref==option else '')+'>'+h(option.title())+'</option>' for option in ('auto','event','artist','venue','none'))+'</select></label>'
                   +'<label>Description<textarea name="description" maxlength="5000" rows="2">'+h(description)+'</textarea></label></div>'
                   '<button>Save event metadata</button></form>'+group_skip(csrf,wid,'event',eid)+'</details>')
    if not info['special']:out.append('<div class="box">No event-specific metadata requires attention.</div>')
    out.append('<p><small>Entries are capped per section for responsiveness. Use Show all to edit previously researched records. '
               'Saved changes are immediate and can be reversed from the metadata history.</small></p>'
               '<p><a href="/metadata/history?workspace='+str(wid)+'">View metadata edit / creation history</a></p>')
    return wrap(''.join(out),'Workspace metadata')


def groups_page(db,csrf,params,settings=None):
    raw=(params.get('workspace') or [''])[0];wid=workspace(db,int(raw) if raw.isdecimal() else None)['id']
    groups=core.shared_url_groups(db,settings)
    actionable=[g for g in groups if g['new_associations'] or g['new_sources']]
    count=sum(len(g['new_sources']) for g in actionable)
    associated=sum(len(g['new_associations']) for g in actionable)
    out=['<div class="box"><h2>Shared-website artist identities</h2>',
         '<p>Conservative automatic grouping: eligible legacy single-artist entries sharing an identical normalized website '
         'are grouped for reference purposes. Only equivalent performer names (case, punctuation, optional The) are linked as one identity. '
         'Distinct names remain separate artists; redundant shared-URL suggestions are deferred. Multi-act/event titles are excluded. No rows are deleted and Different decisions remain untouched.</p>',
         '<p><b>'+str(len(actionable))+' website groups, '+str(associated)+' record associations, '+str(count)+' name-equivalent aliases</b>. '
         'The groups reduce duplicate review work without claiming that all associated acts are the same performer.</p>',
         '<form method="post" action="/metadata/group-urls">'+hidden(csrf,wid)+'<button type="submit" data-confirm="Apply safe same-name identity aliases and defer website-only duplicate suggestions? All changes are reversible.">Apply website relationships</button></form>',
         '<p><a href="/metadata?workspace='+str(wid)+'">Back to metadata workspace</a></p></div>']
    for g in actionable:
        target=g['representative']
        examples=', '.join(p['name'] for p in g['members'][:10]);more=' ...' if len(g['members'])>10 else ''
        out.append('<details class="metadata-item"><summary>'+h(target['name'])+' <small>'+h(g['url_key'])+' · '
                   +str(len(g['new_sources']))+' new aliases</small></summary><p>'+h(examples)+more+'</p></details>')
    out.append('<p><a href="/metadata/history?workspace='+str(wid)+'">Grouping history and Undo</a></p>')
    return wrap(''.join(out),'Shared artist websites')


def history_page(db,csrf,params):
    raw=(params.get('workspace') or [''])[0];wid=workspace(db,int(raw) if raw.isdecimal() else None)['id']
    out=['<p><a href="/metadata?workspace='+str(wid)+'">Back to metadata workspace</a></p><h2>Metadata history</h2>']
    for aid,kind,eid,created,undone in db.execute('''SELECT id,entity_type,entity_id,created_at_utc,undone_at_utc
                          FROM catalog_metadata_edits ORDER BY id DESC LIMIT 80'''):
        out.append('<div class="metadata-item">'+h(created)+' · '+h(kind)+' metadata edited'
                   +(' · Undone' if undone else '')
                   +(ui._form(csrf,'/metadata/undo-edit',{'workspace':wid,'action':aid},'Undo') if not undone else '')+'</div>')
    for aid,kind,eid,created,undone in db.execute('''SELECT id,entity_type,entity_id,created_at_utc,undone_at_utc
                          FROM workspace_metadata_creations WHERE workspace_id=? ORDER BY id DESC LIMIT 80''',(wid,)):
        out.append('<div class="metadata-item">'+h(created)+' · New '+h(kind)
                   +(' · Undone' if undone else '')
                   +(ui._form(csrf,'/metadata/undo-creation',{'workspace':wid,'action':aid},'Undo') if not undone else '')+'</div>')
    for kind,key,reason in db.execute('''SELECT category,item_key,reason FROM metadata_workspace_skips
                              WHERE workspace_id=? ORDER BY category,item_key LIMIT 120''',(wid,)):
        out.append('<div class="metadata-item">Skipped '+h(kind)+' · '+h(key)+' · '+h(reason)
                   +ui._form(csrf,'/metadata/unskip',{'workspace':wid,'category':kind,'item_key':key},'Restore to queue')+'</div>')
    for bid,created,changes,undone in db.execute('''SELECT id,created_at_utc,changes_json,undone_at_utc
                                           FROM artist_identity_batches ORDER BY id DESC LIMIT 15'''):
        import json
        change=json.loads(changes)
        if change.get('migration_finalization'):
            out.append('<div class="metadata-item">'+h(created)+' · Legacy identity consolidation: '+str(len(change.get('groups',[])))+' artist groups. Pre-migration backup and report retained.</div>')
            continue
        out.append('<div class="metadata-item">'+h(created)+' · Shared URL group batch: '+str(len(change.get('redirects',[])))+' aliases / '+str(len(change.get('associations',[])))+' associations'
                   +(' · Undone' if undone else '')
                   +(ui._form(csrf,'/metadata/undo-groups',{'workspace':wid,'action':bid},'Undo grouping') if not undone else '')+'</div>')
    return wrap(''.join(out),'Metadata history')
