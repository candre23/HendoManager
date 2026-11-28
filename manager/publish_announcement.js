'use strict';
(() => {
  const field = document.getElementById('announcement-file');
  const payload = document.getElementById('announcement-data');
  const preview = document.getElementById('announcement-preview');
  const form = document.getElementById('announcement-form');
  const status = document.getElementById('announcement-upload-status');
  if (!field || !form || !payload) return;
  let preparing = false;
  form.addEventListener('submit', event => { if (preparing) event.preventDefault(); });
  field.addEventListener('change', async () => {
    payload.value = '';
    const file = field.files && field.files[0];
    if (!file) return;
    const buttons = Array.from(form.elements).filter(el => el.type === 'submit');
    const enabledButtons = buttons.filter(btn => !btn.disabled);
    preparing = true;
    field.disabled = true;
    enabledButtons.forEach(btn => { btn.disabled = true; });
    status.textContent = 'Preparing flyer…';
    try {
      if (!file.type.startsWith('image/')) throw new Error('Choose an image file');
      const bitmap = await createImageBitmap(file);
      const scale = Math.min(1, 1400 / Math.max(bitmap.width, bitmap.height));
      const canvas = document.createElement('canvas');
      canvas.width = Math.round(bitmap.width * scale);
      canvas.height = Math.round(bitmap.height * scale);
      canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      bitmap.close();
      const jpg = canvas.toDataURL('image/jpeg', 0.83);
      if (jpg.length > 2700000) throw new Error('Flyer still exceeds 2 MB; select a smaller image');
      payload.value = jpg;
      if (preview) { preview.src = jpg; preview.hidden = false; }
      status.textContent = 'Flyer ready. Save announcement or generate the website package to keep it.';
    } catch (err) {
      status.textContent = String(err.message || err);
      field.value = '';
    } finally {
      preparing = false;
      field.disabled = false;
      enabledButtons.forEach(btn => { btn.disabled = false; });
    }
  });
})();
