"""WebUI controls for the local SFTP publisher. Passwords are never rendered."""
from __future__ import annotations
import html
from urllib.parse import urlencode
from . import sftp_publish


def e(value):
    return html.escape(str(value if value is not None else ''), quote=True)


def _hidden(csrf, wid):
    return f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="workspace" value="{int(wid)}">'


def panel(root, csrf, wid, params=None):
    try:
        config = sftp_publish.load(root)
    except ValueError as err:
        return '<section class="hm-subtask"><h3>SFTP publishing</h3><p>'+e(err)+'</p></section>'
    hidden = _hidden(csrf, wid)
    saved = bool(config['password_blob'])
    enabled = sftp_publish.ready(config)
    try:
        folder, data = sftp_publish.package(root, wid)
        package_msg = f'<p>Package: <code>{e(folder.name)}</code> ({len(data.get("events", []))} events, {e(data.get("start_date", ""))} to {e(data.get("end_date", ""))})</p>'
    except ValueError as err:
        folder = None
        package_msg = '<p class="hm-status-note">'+e(err)+'</p>'
    status = ''
    if params and (params.get('sftp_saved') or [''])[0] == '1':
        status = '<p class="hm-status-note">SFTP settings saved.</p>'
    upload = ''
    if folder and enabled:
        upload = (f'<form method="post" action="/publish/sftp/upload" id="hm-sftp-upload-form">{hidden}'
                  f'<input type="hidden" name="package" value="{e(folder.name)}">'
                  f'<input type="hidden" name="config_revision" value="{e(sftp_publish.revision(config))}">'
                  '<button class="hm-primary" type="submit">Upload via SFTP</button></form>')
    else:
        upload = '<button type="button" class="hm-disabled" disabled>Upload via SFTP</button>'
    destination = (f'<p>Destination: <strong>{e(config["username"])}@{e(config["host"])}:{e(config["port"])}</strong> · <code>{e(config["remote_dir"])}</code></p>' if config['host'] else '<p>Configure your SFTP server to enable uploading.</p>')
    return f'''<section class="hm-subtask" id="sftp-publishing" data-workspace="{int(wid)}"><h3>SFTP publishing</h3>{status}{destination}{package_msg}
     <div class="hm-publish-controls">{upload}</div>
     <div id="hm-sftp-progress" class="hm-subtask" hidden>
       <p id="hm-sftp-status" role="status" aria-live="polite" style="margin:0 0 8px;font-weight:600"></p>
       <progress id="hm-sftp-bar" aria-label="SFTP files processed" style="width:100%;height:20px;accent-color:#235b87"></progress>
       <p id="hm-sftp-package" class="hint" style="margin:6px 0;overflow-wrap:anywhere"></p>
       <p id="hm-sftp-counts" style="margin:6px 0"></p>
       <p id="hm-sftp-current" style="overflow-wrap:anywhere;margin:6px 0"></p>
       <p id="hm-sftp-error" role="alert" style="white-space:pre-wrap;overflow-wrap:anywhere;color:#9b281f" hidden></p>
       <div id="hm-sftp-recent-wrap" hidden><strong>Recent files</strong><ul id="hm-sftp-recent" style="max-height:160px;overflow:auto;overflow-wrap:anywhere;margin:6px 0;padding-left:22px;font-size:.88rem"></ul></div>
       <p class="hint">Progress includes unchanged files. Keep the Manager running; you may leave this page.</p>
     </div><script src="/assets/sftp_progress.js" defer></script>
     <p class="hint">Unchanged files are skipped. Existing images are retained. Rebuild after edits.</p>
     <details class="hm-subtask"{' open' if not enabled else ''}><summary>SFTP connection settings</summary>
     <form method="post" action="/publish/sftp/settings">{hidden}
     <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px">
     <label>Hostname or IP<input name="host" required maxlength="253" value="{e(config['host'])}" placeholder="sftp.example.com"></label>
     <label>Port<input type="number" name="port" min="1" max="65535" required value="{e(config['port'])}"></label>
     <label>Username<input name="username" required maxlength="255" value="{e(config['username'])}" autocomplete="username"></label>
     <label>Password<input type="password" name="password" autocomplete="new-password" maxlength="4096" placeholder="{'Saved; leave blank to keep' if saved else 'Enter SFTP password'}"></label>
     <label>Remote website directory<input name="remote_dir" required maxlength="1024" value="{e(config['remote_dir'])}" placeholder="/public_html"></label>
     <label>Verified SSH host fingerprint<input name="fingerprint" maxlength="80" value="{e(config['fingerprint'])}" placeholder="SHA256:..."></label>
     </div>
     {'<label><input type="checkbox" name="clear_password" value="1"> Forget saved password</label>' if saved else ''}
     <p class="hint">Passwords are stored locally using Windows DPAPI or a protected Linux encryption key. Re-enter the password if the server or username changes.</p>
     <p class="hint">Save the settings, then read the server fingerprint if necessary. Compare it with your hosting provider or trusted SFTP client before entering it and saving again.</p>
     <button type="submit">Save SFTP settings</button></form>
     <div class="hm-publish-controls"><form method="post" action="/publish/sftp/fingerprint">{hidden}<button type="submit"{' disabled' if not config['host'] else ''}>Read server fingerprint</button></form>
     <form method="post" action="/publish/sftp/test">{hidden}<button type="submit"{' disabled' if not enabled else ''}>Test connection</button></form></div>
     </details></section>'''


def result_page(wid, title, details, success=True, items=None):
    message = ''.join('<p>'+e(line)+'</p>' for line in details)
    if items:
        message += '<details><summary>Files updated</summary><ul>'+''.join('<li>'+e(item)+'</li>' for item in items)+'</ul></details>'
    return ('<!doctype html><html><head><meta charset="utf-8"><title>'+e(title)+'</title></head><body><section class="hm-work-section">'
            '<h1>'+e(title)+'</h1>'+message+'<p><a class="hm-button hm-primary" href="/workflow/finish?'+urlencode({'workspace':wid})+'#sftp-publishing">Return to publishing</a></p></section></body></html>')
