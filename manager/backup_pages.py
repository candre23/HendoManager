"""Backup and restore controls for the local maintenance interface."""
from __future__ import annotations
import html
import json
from urllib.parse import urlencode
from . import backup_store, backup_cloud, backup_retention


def e(value):
    return html.escape(str(value), quote=True)


def hidden(csrf):
    return '<input type="hidden" name="csrf" value="' + e(csrf) + '">'


def page(root, csrf, message='', retention_preview=False):
    cfg = backup_cloud.config(root)
    retention = backup_retention.plan(root)
    local = backup_store.pairs(root)
    pending = backup_store.pending(root)
    last_restore = root/'instance/reports/last-restore.json'
    try:
        last = json.loads(last_restore.read_text('utf-8')) if last_restore.is_file() else None
    except (OSError, ValueError):
        last = None
    h = hidden(csrf)
    policy = retention['settings']
    free_mib = retention['total_bytes'] / 1048576
    preview_names = (['SQLite: ' + name for name in retention['snapshot_files']] +
                     ['Complete pair: ' + name for name in retention['pair_ids']])
    preview_block = ('<ul>' + ''.join('<li><code>' + e(name) + '</code></li>' for name in preview_names[:100]) +
                     ('<li>Additional eligible files omitted from preview</li>' if len(preview_names) > 100 else '') + '</ul>') if preview_names else '<p>No backups currently qualify for removal.</p>'
    retention_box = ('''
    <section class="hm-subtask"><h2>Automatic backup housekeeping</h2>
    <p>SQLite snapshots are cleaned after new snapshots are created. Local complete ZIP pairs are cleaned after successful backup creation. Cloud retention is configured separately below.</p>
    <form method="post" action="/backups/retention">''' + h +
    '<label>Snapshot age (days) <input type="number" name="snapshot_days" min="1" max="3650" required value="' + e(policy['snapshot_days']) + '" style="width:100px"></label> ' +
    '<label>Always keep latest snapshots <input type="number" name="snapshot_minimum" min="1" max="1000" required value="' + e(policy['snapshot_minimum']) + '" style="width:100px"></label> ' +
    '<label>Local complete pairs to keep <input type="number" name="local_pairs" min="1" max="100" required value="' + e(policy['local_pairs']) + '" style="width:100px"></label> ' +
    '<button type="submit">Save retention settings</button></form>' +
    '<p class="hint">Currently eligible: ' + str(retention['snapshot_count']) + ' SQLite snapshot(s), ' +
    str(retention['pair_count']) + ' complete pair(s), approximately ' + f'{free_mib:,.1f}' + ' MiB. Pending restores are protected.</p>' +
    '<a href="/backups?retention_preview=1">Preview files eligible for cleanup</a>' +
    (preview_block if retention_preview else '') +
    '<form method="post" action="/backups/cleanup" style="margin-top:12px">' + h +
    '<button type="submit" class="secondary">Clean up eligible backups now</button></form></section>')
    selected = ''.join('<option value="' + e(p['id']) + '">' + e(p['id']) + ' (' +
                       f"{(p['data_bytes']+p['images_bytes'])/1048576:,.1f} MiB" + ')</option>' for p in local)
    pending_box = (f'<div class="hm-status-note hm-warning"><strong>Restore staged: {e(pending["backup_id"])}</strong>'
                   '<p>Stop the WebUI and agent API, then restart the WebUI. The restore is applied before the site starts. '
                   'A recovery backup of the current data is created automatically.</p>'
                   f'<form method="post" action="/backups/cancel">{h}<button type="submit" class="secondary">Cancel staged restore</button></form></div>') if pending else ''
    return ('''<!doctype html><html><head><meta charset="utf-8"><title>Backups &amp; restore</title></head><body>
    <h1>Backups &amp; restore</h1><p class="hint">A full backup consists of a compressed database/settings ZIP and a store-only image ZIP. Both are required to restore.</p>'''
    + ('<p class="hm-status-note">Last restore: '+e(last['restored'])+'; emergency backup: '+e(last['emergency_backup'])+'</p>' if isinstance(last,dict) and 'restored' in last and 'emergency_backup' in last else '') + ('<p class="hm-status-note">' + e(message) + '</p>' if message else '') + pending_box +
    '''<section class="hm-subtask"><h2>Local backups</h2>
    <p>Save a consistent database snapshot, editable site files and all managed images. Older local pairs are removed according to the configured retention policy.</p>
    <form method="post" action="/backups/create">''' + h + '''<button type="submit">Create complete backup</button></form>
    <div id="hm-backup-progress" class="hm-subtask" role="status" aria-live="polite" hidden>
    <strong id="hm-backup-status"></strong><progress id="hm-backup-bar" style="width:100%;height:18px"></progress>
    <p id="hm-backup-current" class="hint"></p><p id="hm-backup-transfer" class="hint"></p><p id="hm-backup-result" style="overflow-wrap:anywhere"></p></div>
    <h3>Available local backup pairs</h3>''' +
    ('<ul>' + ''.join('<li><code>' + e(p['id']) + '</code>: ' +
                     f"{p['data_bytes']/1048576:.1f} MiB data + {p['images_bytes']/1048576:.1f} MiB images" +
                     ' · <a href="/backups/download?' + e(urlencode({'file':p['data']})) + '">Download data ZIP</a>' +
                     ' · <a href="/backups/download?' + e(urlencode({'file':p['images']})) + '">Download images ZIP</a>' +
                     '</li>' for p in local[:30]) + '</ul>' if local else '<p>No complete local backups yet.</p>') +
    '''<h3>Prepare a restore</h3><p>Restoring replaces the database and included files. The Manager must be restarted to apply a staged restore. Save any work first.</p>
    <form method="post" action="/backups/stage">''' + h +
    '<label>Backup pair <select name="backup_id" required>' + selected + '</select></label> ' +
    '<label><input type="checkbox" name="confirm" value="yes" required> I understand this replaces current site data on restart</label> ' +
    '<button type="submit"' + (' disabled' if not local or pending else '') + '>Stage local restore</button></form></section>' +
    retention_box +
    '''<section class="hm-subtask"><h2>Cloud backup (SFTP)</h2>
    <p>Uses the existing authenticated SFTP connection. Backups are stored in a sibling directory outside the configured website document root. The host must not serve this directory publicly.</p>
    <p class="hm-status-note hm-warning">These ZIPs contain site and catalog data without archive encryption. Verify the remote directory is private before using cloud backup. A random folder name alone does not provide access control.</p>
    <form method="post" action="/backups/settings">''' + h +
    '<label>Remote folder <input name="folder" required pattern="backups_[A-Za-z0-9_-]{12}" maxlength="20" value="'+e(cfg['folder'])+'"></label> ' +
    '<label>Pairs to retain <input name="retention" type="number" min="1" max="50" value="'+e(cfg['retention'])+'" required style="width:90px"></label> ' +
    '<label>Private SFTP parent (optional) <input name="parent" value="'+e(cfg['parent'])+'" placeholder="Default: sibling of website root" style="min-width:260px"></label> ' +
    '<button type="submit">Save backup settings</button></form>' +
    '''<p class="hint">Keep the folder name somewhere safe. You can enter it here on a fresh installation to retrieve older cloud backups.</p>
    <div style="display:flex;flex-wrap:wrap;gap:12px">''' +
    '<form method="post" action="/backups/cloud-upload">'+h+'<button type="submit"'+(' disabled' if not local else '')+'>Upload latest local pair</button></form>' +
    '<form method="post" action="/backups/cloud-list">'+h+'<button type="submit">List cloud backups</button></form></div>' +
    '''<div id="hm-cloud-list" class="hm-subtask" hidden><h3>Remote backup pairs</h3>
    <form method="post" action="/backups/cloud-download">''' + h +
    '<select name="backup_id" id="hm-cloud-select" required></select> <button type="submit">Download selected pair</button></form></div>' +
    '''<p class="hint">After downloading, choose the pair under Local backups and stage a restore. Only completed pairs count toward retention.</p>
    </section><script src="/assets/backup_progress.js" defer></script></body></html>''')
