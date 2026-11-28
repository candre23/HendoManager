'use strict';
(() => {
  const panel = document.getElementById('hm-backup-progress');
  if (!panel) return;
  const status = document.getElementById('hm-backup-status');
  const bar = document.getElementById('hm-backup-bar');
  const current = document.getElementById('hm-backup-current');
  const transfer = document.getElementById('hm-backup-transfer');
  const result = document.getElementById('hm-backup-result');
  const cloud = document.getElementById('hm-cloud-list');
  const select = document.getElementById('hm-cloud-select');
  const descriptions = {
    create: 'Local backup', 'cloud-upload': 'Cloud upload',
    'cloud-download': 'Cloud download', 'cloud-list': 'Cloud backup listing'
  };

  function readable(bytes) {
    const value = Math.max(0, Number(bytes) || 0);
    if (value < 1024) return `${Math.round(value)} B`;
    if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KiB`;
    if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} MiB`;
    return `${(value / 1024 ** 3).toFixed(2)} GiB`;
  }

  function show(data) {
    if (data.state === 'idle') {
      panel.hidden = true;
      return false;
    }
    panel.hidden = false;
    const operation = descriptions[data.operation] || 'Backup operation';
    status.textContent = data.state === 'running'
      ? `${operation}: ${(data.phase || 'starting').replaceAll('-', ' ')}…`
      : data.state === 'completed' ? `${operation} completed`
      : `${operation} failed`;

    current.textContent = [data.current,
      data.total > 1 ? `${data.done || 0} / ${data.total} archives completed` : '']
      .filter(Boolean).join(' · ');

    const workTotal = Number(data.work_total) || 0;
    const countTotal = Number(data.total) || 0;
    const maximum = workTotal > 0 ? workTotal : countTotal;
    if (data.state === 'completed') {
      bar.hidden = false;
      bar.max = maximum > 0 ? maximum : 1;
      bar.value = bar.max;
    } else if (maximum > 0) {
      bar.hidden = false;
      bar.max = maximum;
      bar.value = Math.max(0, Math.min(maximum,
        workTotal > 0 ? Number(data.work_done) || 0 : Number(data.done) || 0));
    } else {
      // Unknown totals are not displayed as an endlessly bouncing progress bar.
      bar.hidden = true;
      bar.max = 1;
      bar.value = 0;
    }

    if (transfer) {
      const hasBytes = data.bytes_total > 0;
      if (hasBytes) {
        const fileTotal = Number(data.file_total) || 0;
        const fileDone = Number(data.file_done) || 0;
        const transferred = Number(data.bytes_transferred) || 0;
        const rate = Number(data.speed_bps) || 0;
        const percent = maximum > 0 ? Math.floor(100 * Math.min(1, bar.value / maximum)) : 0;
        const parts = [`${percent}% overall`];
        if (fileTotal && data.state === 'running') {
          parts.push(`Current ZIP: ${readable(fileDone)} / ${readable(fileTotal)}`);
        }
        parts.push(`${data.operation === 'cloud-download' ? 'Downloaded' : 'Uploaded'} ${readable(transferred)} / ${readable(data.bytes_total)}`);
        if (rate > 0 && data.state === 'running') parts.push(`${readable(rate)}/s`);
        transfer.textContent = parts.join(' · ');
      } else {
        transfer.textContent = '';
      }
    }

    result.textContent = data.error || (data.result ? JSON.stringify(data.result) : '');
    if (data.result && Array.isArray(data.result.remote_pairs)) {
      cloud.hidden = false;
      select.replaceChildren();
      for (const id of data.result.remote_pairs) {
        const option = document.createElement('option');
        option.value = id;
        option.textContent = id;
        select.append(option);
      }
      if (!data.result.remote_pairs.length) result.textContent = 'No completed cloud backup pairs found.';
    }
    return data.state === 'running';
  }

  async function poll() {
    try {
      const response = await fetch('/backups/status', {cache: 'no-store'});
      if (!response.ok) throw Error('Status unavailable');
      if (show(await response.json())) window.setTimeout(poll, 800);
    } catch (_) {
      // Retry after a temporary WebUI connection failure.
      window.setTimeout(poll, 2500);
    }
  }
  poll();
})();
