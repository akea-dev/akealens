'use strict';

for (const matrix of document.querySelectorAll('[data-rights]')) {
  const groups = new Map(), rows = new Map();
  const all = [...matrix.querySelectorAll('[data-right]')];
  for (const row of matrix.querySelectorAll('[data-camera-row]')) {
    const rights = [...row.querySelectorAll('[data-right]')];
    rows.set(row, Object.fromEntries(rights.map(box => [box.value, box])));
  }
  for (const bulk of matrix.querySelectorAll('[data-bulk]')) {
    const kind = bulk.dataset.bulk;
    let scope = all;
    if (kind === 'camera') scope = Object.values(rows.get(bulk.closest('[data-camera-row]')));
    if (kind === 'site') scope = [...bulk.closest('[data-site-group]').querySelectorAll('[data-right]')];
    if (kind === 'function') scope = all.filter(box => box.value === bulk.value);
    // Only an individual camera checkbox may grant a remote archive change.
    scope = scope.filter(box => !box.hasAttribute('data-individual'));
    // Require an explicit check in the permanent deletion column.
    if (kind !== 'function') scope = scope.filter(box => box.value !== 'purge');
    const editable = scope.filter(box => !box.disabled);
    bulk.disabled = !editable.length;
    groups.set(bulk, editable.length ? editable : scope);
  }
  function refresh() {
    for (const [bulk, scope] of groups) {
      const count = scope.filter(box => box.checked).length;
      bulk.checked = count > 0 && count === scope.length;
      bulk.indeterminate = count > 0 && count < scope.length;
    }
  }
  matrix.addEventListener('change', event => {
    const input = event.target;
    if (input.matches('[data-ptz-level], [data-convert]')) {
      const row = rows.get(input.closest('[data-camera-row]'));
      if (input.matches('[data-ptz-level]') && input.value !== 'off') row.live.checked = true;
      if (input.matches('[data-convert]') && input.checked) row.archive.checked = true;
      refresh();
      return;
    }
    for (const box of groups.get(input) || [input]) {
      if (box.disabled) continue;
      const container = box.closest('[data-camera-row]');
      const row = rows.get(container);
      box.checked = input.checked;
      if (box.checked) {
        if (box === row.talk) row.live.checked = true;
        if (box === row.delete || box === row.purge) row.archive.checked = true;
      } else {
        if (box === row.live) {
          row.talk.checked = false;
          container.querySelector('[data-ptz-level]').value = 'off';
        }
        if (box === row.archive) {
          for (const child of [row.delete, row.purge, container.querySelector('[data-convert]')]) {
            if (child) child.checked = false;
          }
        }
      }
    }
    refresh();
  });
  refresh();
}
