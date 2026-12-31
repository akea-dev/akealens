'use strict';
for (const panel of document.querySelectorAll('[data-mode-options]')) {
  const handover = panel.querySelector('[data-handover]');
  const cameras = panel.querySelector('[data-limited]');
  const all = panel.querySelector('[data-select-cameras]');
  const items = [...cameras.querySelectorAll('[name=selected]')];
  const selectable = () => items.filter(item => !item.closest('[data-ptz-legacy]'));
  const options = new Map(items.map(item => [item, [...item.closest('[data-pair-row]')
    .querySelectorAll('[name^=talk-], [data-ptz]:not(:disabled), [data-ptz-off]')]]));
  function update() {
    const managed = panel.querySelector('[name=mode]:checked')?.value === 'managed';
    if (handover) handover.hidden = handover.disabled = !managed;
    cameras.hidden = cameras.disabled = managed;
    const available = selectable();
    all.disabled = !available.length;
    all.checked = available.length > 0 && available.every(item => item.checked);
    all.indeterminate = !all.checked && available.some(item => item.checked);
    for (const item of items) {
      for (const option of options.get(item)) {
        option.disabled = !item.checked;
      }
    }
  }
  all.addEventListener('change', () => { for (const item of selectable()) item.checked = all.checked; });
  panel.addEventListener('change', update);
  update();
}
