"""Minimal Manager WebUI for the read-only static-site builder."""
from __future__ import annotations

import html
from pathlib import Path
from urllib.parse import urlencode

from . import static_publisher, site_settings


def escape(value):return html.escape(str(value or ''),quote=True)


def page(db, root, csrf, args):
    workspaces=db.execute('SELECT id,start_date,end_date FROM workspaces ORDER BY id DESC').fetchall()
    if not workspaces:
        raise ValueError('No imported workspace is available')
    try:wid=int((args.get('workspace') or [str(workspaces[0][0])])[0])
    except (ValueError,TypeError):wid=workspaces[0][0]
    if wid not in [r[0] for r in workspaces]:wid=workspaces[0][0]
    cnt=db.execute('''SELECT we.review_state,count(*) FROM workspace_events we
       WHERE we.workspace_id=? GROUP BY we.review_state''',(wid,)).fetchall()
    counts=dict(cnt)
    active=db.execute('''SELECT COUNT(*) FROM workspace_events we JOIN events e ON e.id=we.event_id
       WHERE we.workspace_id=? AND we.review_state!='excluded' AND NOT EXISTS
       (SELECT 1 FROM event_reconciliations r WHERE r.absorbed_event_id=e.id AND r.reversed_at_utc IS NULL)''',(wid,)).fetchone()[0]
    latest=static_publisher.latest_publication(root)
    ann=site_settings.load(root)['announcement']
    saved=(args.get('saved') or [''])[0]=='1'
    current_flyer=site_settings.image_path(root,ann['image_filename'])
    flyer_preview=(f'<p><img id="announcement-preview" class="flyer-preview" src="/publish/image/{escape(ann["image_filename"])}" alt="Current announcement flyer"></p>'
                   if current_flyer else '<p><img id="announcement-preview" class="flyer-preview" alt="Announcement flyer preview" hidden></p>')
    announce_form=f'''<section class="card" id="announcement-editor"><h2>Special announcement (optional)</h2>
       <p>Shown above the event list when enabled.</p>
       {'<p class="saved">Announcement settings saved. Generate a new package to include them.</p>' if saved else ''}
       <form id="announcement-form" method="post" action="/publish/settings">
         <input type="hidden" name="csrf" value="{escape(csrf)}">
         <input type="hidden" name="announcement_form" value="1">
         <label><input type="checkbox" name="enabled" value="1"{' checked' if ann['enabled'] else ''}>
            Show announcement on the public website</label>
         <label>Message (plain text, up to 1,800 characters)
            <textarea name="text" maxlength="1800" rows="3" placeholder="Enter an announcement">{escape(ann['text'])}</textarea></label>
         <label>Optional link to event / information page
            <input type="url" name="url" placeholder="https://example.com/event" value="{escape(ann['url'])}"></label>
         <label>Optional flyer / promotional image
            <input id="announcement-file" type="file" accept="image/*"></label>
         <input id="announcement-data" type="hidden" name="image_data" value="">
         <p class="muted" id="announcement-upload-status">Flyers are resized in your browser and stored locally with the Manager. Original proportions are preserved.</p>
         {flyer_preview}
         {'<label><input type="checkbox" name="remove_image" value="1"> Remove current flyer</label>' if current_flyer else ''}
         <p><button type="submit">Save announcement settings</button></p>
       </form>
       <p class="hint">Generating a website package automatically saves these settings. Uncheck the announcement to remove it from the next package.</p>
       </section>'''
    opts=''.join(f'<option value="{i}"'+(' selected' if i==wid else '')+'>'+escape(f'#{i}: {start} – {end}')+'</option>' for i,start,end in workspaces)
    preview=''
    if latest:
        preview=(f'<section class="card"><h2>Last generated package</h2>'
          f'<p><strong>{escape(latest.name)}</strong></p>'
          '<p><a class="button" href="/site-preview/" target="_blank" rel="noopener">Open website preview</a></p>'
          f'<p class="muted">Package folder: <code>{escape(latest)}</code></p>'
          '<p>The package is ready to upload to your web host.</p></section>')
    warn=counts.get('needs_review',0)
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Build Website | HendoMusic Manager</title>
      <meta name="viewport" content="width=device-width,initial-scale=1"><script src="/assets/publish_announcement.js" defer></script><style>
      body{{background:#f5f6f8;color:#1d2936;font:15px system-ui;margin:20px auto;max-width:1100px;padding:0 20px}}
      .card{{background:white;border:1px solid #dce3ec;border-radius:11px;padding:20px;margin:15px 0}}
      h1{{font-size:1.6rem}}h2{{font-size:1.18rem}}.muted{{color:#637084;font-size:.89rem}}
      label{{display:block;font-weight:600;margin:10px 0}}select,button{{font:inherit;padding:9px;border-radius:7px;border:1px solid #a9b7c8}}
      button,.button{{background:#183e70;color:white;cursor:pointer;border:0;padding:10px 15px;border-radius:7px;text-decoration:none;display:inline-block}}
      .warning{{background:#fff4e4;padding:12px;border-left:4px solid #dc9c2f;border-radius:5px}}
      code{{overflow-wrap:anywhere}}.hint{{font-size:.9rem;color:#516070}}
      textarea,input[type=url]{{font:inherit;width:100%;border:1px solid #a9b7c8;border-radius:7px;padding:10px}}
      input[type=checkbox]{{margin-right:7px}} .flyer-preview{{max-width:350px;max-height:350px;height:auto;width:auto;border-radius:9px}}
      .saved{{background:#e6f5e8;border-left:4px solid #3b8c55;padding:11px}}
      #announcement-file{{font:inherit}}
      </style></head><body><h1>Build public website</h1>
      <section class="card"><p>Generate the website package from the selected workspace.
      Preview before uploading.</p>
      <label>Workspace <select name="workspace" form="announcement-form">{opts}</select></label>
      <p><strong>{active}</strong> eligible events. {counts.get('excluded',0)} excluded. {warn} still marked needs review.</p>
      {'<p class="warning">Unresolved review flags are included in the package. Check the preview before uploading.</p>' if warn else ''}
      <p class="muted">New performers without websites or images will still appear. Local artist, venue and event thumbnails are copied where available.</p>
      <button type="submit" form="announcement-form" formaction="/publish/build">Generate website package</button></section>
      {announce_form}{preview}<section class="card"><h2>SFTP publishing</h2>
      <p>Configure and upload from <a href="/workflow/finish?workspace={wid}#sftp-publishing">Complete &amp; publish</a>.</p></section>
      </body></html>'''
