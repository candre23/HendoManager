'use strict';
(function () {
  // Preserve the user's open/closed metadata groups across POST redirects and refreshes.
  // Scope state to the workspace and current browser tab; changing record counts
  // must not reset the user's choice. Storage failure simply leaves defaults.
  const finishMetadata = document.querySelector('[data-hm-finish-workspace]');
  if (finishMetadata) {
    const key = 'hm:finish-accordion:v1:' + finishMetadata.dataset.hmFinishWorkspace;
    let saved = {};
    try {
      const value = JSON.parse(sessionStorage.getItem(key) || '{}');
      if (value && typeof value === 'object' && !Array.isArray(value)) saved = value;
    } catch (_) { /* A disabled or invalid session store must not break the page. */ }
    finishMetadata.querySelectorAll('details[data-hm-finish-accordion]').forEach(function (group) {
      const name = group.dataset.hmFinishAccordion;
      if (typeof saved[name] === 'boolean') group.open = saved[name];
      group.addEventListener('toggle', function () {
        saved[name] = group.open;
        try { sessionStorage.setItem(key, JSON.stringify(saved)); }
        catch (_) { /* The form continues working if storage is unavailable. */ }
      });
    });
  }

  const group=document.getElementById('hm-scraper-group');
  if (group) {
    const run=document.getElementById('hm-run-group');
    const included=document.getElementById('hm-group-included');
    const skipped=document.getElementById('hm-group-skipped');
    const update=()=>{
      const opt=group.selectedOptions[0];
      if (!opt) return;
      const pending=(opt.dataset.textIds||'').split(/\s+/).filter(Boolean);
      const hasPasted=(id)=>{
        const field=document.querySelector('textarea[name="text_'+id+'"]') ||
                    (id==='facebook-text' ? document.querySelector('textarea[name="facebook_text"]') : null);
        return Boolean(field && field.value.trim());
      };
      const count=Number(opt.dataset.ready||0)+pending.filter(hasPasted).length;
      if (run) {
        run.textContent='Run group ('+count+' ready)';
        run.disabled=count===0 || document.getElementById('hm-batch-status')?.dataset.initial==='running';
      }
      if (included) included.textContent=opt.dataset.included||'None';
      if (skipped) skipped.textContent=opt.dataset.skipped||'None';
    };
    group.addEventListener('change',update);
    document.querySelectorAll('textarea[name^="text_"], textarea[name="facebook_text"]').forEach(field=>field.addEventListener('input',update));
    update();
  }

  const picker = document.getElementById('hm-workspace-pick');
  const dates = document.getElementById('hm-dates');
  if (picker && dates) {
    const start = dates.querySelector('[name="start"]');
    const end = dates.querySelector('[name="end"]');
    const workspaceLink = document.getElementById('hm-open-workspace');
    const updateLink = function () {
      if (!workspaceLink) return;
      workspaceLink.hidden = !picker.value;
      if (picker.value) workspaceLink.href = '/workflow/collect?workspace=' + encodeURIComponent(picker.value);
    };
    picker.addEventListener('change', function () {
      const option = picker.selectedOptions[0];
      if (option && option.dataset.start && start && end) {
        start.value = option.dataset.start;
        end.value = option.dataset.end;
      }
      updateLink();
    });
    const checkDates = function () {
      const option = picker.selectedOptions[0];
      if (option && picker.value && start && end &&
          (start.value !== option.dataset.start || end.value !== option.dataset.end)) {
        picker.value = ''; // Edited dates create/select a new weekly workspace.
        updateLink();
      }
    };
    if (start) start.addEventListener('change',checkDates);
    if (end) end.addEventListener('change',checkDates);
    updateLink();
  }
  const status = document.getElementById('hm-batch-status');
  if (!status) return;
  const pendingRun = new URL(window.location.href).searchParams.has('scrape_pending');
  let lastState = status.dataset.initial || 'idle';
  let refreshed = false;
  const update = function (job) {
    if (!job || !job.state || refreshed) return;
    const wasRunning = lastState === 'running';
    lastState = job.state;
    if (job.state !== 'running' && (pendingRun || wasRunning)) {
      refreshed = true;
      const url = new URL(window.location.href);
      url.searchParams.delete('scrape_pending');
      window.location.replace(url.pathname + url.search + url.hash);
      return;
    }
    if (job.state === 'idle') { status.textContent = 'Ready to run.'; return; }
    const complete = (job.completed || []).length;
    const failed = (job.errors || []).length;
    const current = job.current ? ' · Running ' + job.current : '';
    const qualityMessage = function (quality) {
      if (!quality) return '';
      const found = Number(quality.possible_duplicate_pairs || 0);
      const review = quality.candidate_review_status;
      if (!review) return ' ' + found + ' potential duplicate pairs checked.';
      const pending = Number(quality.pending_workspace_pairs ?? quality.pending_candidate_pairs ?? 0);
      const decided = Number(review.previously_merged || 0) + Number(review.previously_rejected || 0);
      const deferred = Number(review.deferred || 0);
      let msg = ' ' + found + ' potential duplicate pairs checked; ' + pending + ' awaiting review';
      if (decided || deferred) msg += ' (' + decided + ' previously decided' +
        (deferred ? ', ' + deferred + ' deferred' : '') + ')';
      return msg + '.';
    };
    status.textContent = job.state === 'running'
      ? 'Running scrapers: ' + (complete + failed) + ' / ' + job.total + current
      : 'Scraper run finished: ' + complete + ' succeeded, ' + failed + ' failed.' +
        qualityMessage(job.quality);
    const failures = document.getElementById('hm-batch-errors');
    if (failures && failed) failures.textContent = job.errors.map(x => x.plugin + ': ' + x.error).join(' | ');
  };
  const poll = function () {
    fetch('/workflow/run-status', {cache: 'no-store'}).then(r => r.ok ? r.json() : null)
      .then(update).catch(() => {});
  };
  poll(); setInterval(poll, 2500);
}());
