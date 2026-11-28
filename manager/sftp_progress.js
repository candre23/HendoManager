'use strict';
(function () {
  const panel = document.getElementById('sftp-publishing');
  if (!panel) return;
  const form = document.getElementById('hm-sftp-upload-form');
  const button = form && form.querySelector('button[type="submit"]');
  const get = id => document.getElementById('hm-sftp-' + id);
  const box = get('progress'), status = get('status'), bar = get('bar');
  const packageLabel = get('package');
  const counts = get('counts'), current = get('current'), error = get('error');
  const recent = get('recent'), recentWrap = get('recent-wrap');
  let submitting = false, watching = false, lastState = 'idle', startError = '', requestEpoch = 0, polling = false;
  const labels = { preparing: 'Preparing package', connecting: 'Connecting to SFTP server',
    checking: 'Checking remote file', uploading: 'Uploading file', verifying: 'Verifying uploaded file',
    checked: 'File processed', finishing: 'Finishing upload' };
  function render(job) {
    if (job.state === 'idle' && watching && !startError) {
      startError = 'Upload status was lost. The Manager may have restarted. Check the site and retry if needed.';
      watching = false;
    }
    lastState = job.state;
    if (button) button.disabled = submitting || job.state === 'running' || job.state === 'busy';
    if (job.state === 'idle' && !startError && !watching) { box.hidden = true; return; }
    box.hidden = false;
    error.hidden = !(job.error || startError);
    error.textContent = startError || job.error || '';
    packageLabel.textContent = job.package ? 'Upload package: ' + job.package : '';
    const total = job.total || 0, uploaded = job.uploaded || 0, skipped = job.skipped || 0;
    if (total) { bar.max = total; bar.value = uploaded + skipped; }
    else bar.removeAttribute('value');
    bar.hidden = job.state === 'idle' || job.state === 'busy' || (job.state === 'failed' && !total);
    counts.textContent = total ? `${uploaded + skipped} / ${total} files processed (${Math.floor(100 * (uploaded + skipped) / total)}%) · ${uploaded} uploaded · ${skipped} unchanged` : '';
    current.textContent = job.current ? 'File: ' + job.current : '';
    status.textContent = job.state === 'running' ? (labels[job.phase] || 'Uploading') + '…' :
      job.state === 'completed' ? 'SFTP upload complete' : job.state === 'failed' ? 'SFTP upload stopped' :
      job.state === 'busy' ? 'An SFTP upload is running for another workspace.' :
      watching ? 'No upload status available. The Manager may have restarted. Check the site and retry if needed.' : 'Upload could not start';
    if (job.state === 'completed' || job.state === 'failed' || job.state === 'idle') watching = false;
    if (job.state === 'running') watching = true;
    recent.replaceChildren();
    (job.recent || []).slice().reverse().forEach(item => {
      const li = document.createElement('li');
      li.textContent = (item.outcome === 'uploaded' ? 'Uploaded: ' : 'Unchanged: ') + item.filename;
      recent.appendChild(li);
    });
    recentWrap.hidden = !recent.children.length;
  }
  async function poll() {
    if (submitting || polling) return;
    polling = true;
    const epoch = requestEpoch;
    try {
      const response = await fetch('/publish/sftp/status?workspace=' + encodeURIComponent(panel.dataset.workspace), {cache: 'no-store'});
      if (!response.ok) throw Error('Status unavailable');
      const job = await response.json();
      if (!submitting && epoch === requestEpoch) render(job);
    } catch (_) {
      if (epoch === requestEpoch && (watching || lastState === 'running' || lastState === 'busy')) {
        status.textContent = 'Connection to Manager interrupted. Trying to reconnect…';
      }
    } finally { polling = false; }
  }
  if (form && typeof fetch === 'function') form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submitting || lastState === 'running' || lastState === 'busy') return;
    requestEpoch += 1;
    submitting = true; startError = ''; watching = true;
    render({state: 'running', phase: 'preparing'});
    try {
      const response = await fetch('/publish/sftp/start', {method: 'POST', body: new URLSearchParams(new FormData(form)), cache: 'no-store'});
      const result = await response.json();
      if (!response.ok) { startError = result.error || 'Upload could not start.'; watching = false; }
      else render(result);
    } catch (_) {
      startError = 'Could not confirm the upload start. The status below shows the last upload known to the Manager.';
    } finally {
      submitting = false;
      await poll();
    }
  });
  // Poll sequentially, including after navigating away and back. Never overlap status requests.
  async function loop() { await poll(); setTimeout(loop, watching || lastState === 'busy' || submitting ? 1000 : 5000); }
  loop();
}());
