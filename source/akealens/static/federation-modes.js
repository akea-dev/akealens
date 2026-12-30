'use strict';
for (const panel of document.querySelectorAll('[data-mode-options]')) {
  const handover = panel.querySelector('[data-handover]');
  const cameras = panel.querySelector('[data-limited]');
  const all = panel.querySelector('[data-select-cameras]');
  const items = [...cameras.querySelectorAll('[name=selected]')];
  function update() {
    const managed = panel.querySelector('[name=mode]:checked')?.value === 'managed';
    if (handover) handover.hidden = handover.disabled = !managed;
    cameras.hidden = cameras.disabled = managed;
    all.checked = items.length > 0 && items.every(item => item.checked);
    all.indeterminate = !all.checked && items.some(item => item.checked);
    for (const item of items) {
      for (const option of item.closest('.settings-grid').querySelectorAll('select, [name^=talk-]')) {
        option.disabled = !item.checked;
      }
    }
  }
  all.addEventListener('change', () => { for (const item of items) item.checked = all.checked; });
  panel.addEventListener('change', update);
  update();
}
