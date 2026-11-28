'use strict';
(() => {
  const form = document.getElementById('plugin-run-form');
  const status = document.getElementById('plugin-status');
  const submit = document.getElementById('plugin-submit');
  if (!form || !status || !submit) return;
  form.addEventListener('submit', () => {
    const selection = form.querySelector('[name="plugin"]');
    const dry = form.querySelector('[name="dry_run"]');
    const name = selection?.value || 'plugin';
    const mode = dry?.checked ? 'Dry run' : 'Import';
    const start = performance.now();
    status.textContent = `${mode}: ${name} running (0 seconds elapsed). Do not submit again.`;
    submit.disabled = true;
    window.setInterval(() => {
      const seconds = Math.floor((performance.now() - start) / 1000);
      status.textContent = `${mode}: ${name} running (${seconds} seconds elapsed). Do not submit again.`;
    }, 1000);
  });
})();
