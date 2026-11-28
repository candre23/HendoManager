// Nonessential progressive enhancement: forms work normally without JavaScript.
window.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('button[data-confirm]').forEach(btn => {
    btn.addEventListener('click', event => {
      if (!window.confirm(btn.dataset.confirm)) event.preventDefault();
    });
  });
  const all = document.getElementById('review-select-all');
  if (all) all.addEventListener('click', () => {
    const items = [...document.querySelectorAll('.review-select')];
    const checked = items.every(input => input.checked);
    items.forEach(input => { input.checked = !checked; });
    all.textContent = checked ? 'Select shown' : 'Unselect shown';
  });
});
