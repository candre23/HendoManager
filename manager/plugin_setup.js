"use strict";
(() => {
  const message = document.getElementById("plugin-setup-status");
  if (!message) return;
  async function poll() {
    try {
      const response = await fetch("/plugins/setup-status", {cache: "no-store"});
      if (!response.ok) throw new Error("Unable to retrieve setup status");
      const job = await response.json();
      if (job.state === "idle") return;
      const name = job.plugin_id || "Plugin";
      if (job.state === "running") {
        message.textContent = `${name}: ${job.step} (${job.elapsed_seconds || 0}s elapsed).`;
        document.querySelectorAll('button[data-plugin-setup]').forEach(btn => btn.disabled = true);
        window.setTimeout(poll, 1400);
      } else if (job.state === "success") {
        message.textContent = `${name}: setup complete. Plugin is ready to run.`;
        document.querySelectorAll('button[data-plugin-setup]').forEach(btn => btn.disabled = btn.dataset.pluginSetup === name);
        const row = Array.from(document.querySelectorAll("tr[data-plugin-id]")).find(el => el.dataset.pluginId === name);
        if (row) {
          const status = row.querySelector('[data-plugin-state]');
          if (status) status.textContent = "Ready";
          const form = row.querySelector("form");
          if (form) form.remove();
        }
        document.querySelectorAll('select[name="plugin"] option').forEach(opt => {
          if (opt.value === name) {
            opt.disabled = false;
            opt.textContent = opt.textContent.replace(/ \(needs setup\)$/i, "");
          }
        });
      } else {
        message.textContent = `${name}: setup failed. ${job.error || "See Manager console for details."}`;
        document.querySelectorAll('button[data-plugin-setup]').forEach(btn => btn.disabled = false);
      }
    } catch (err) {
      message.textContent = String(err);
      window.setTimeout(poll, 3500);
    }
  }
  poll();
})();
