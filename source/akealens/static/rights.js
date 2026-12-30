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
    scope = scope.filter(box => !box.hasAttribute('data-individual') && !box.value.startsWith('ptz_'));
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
    for (const box of groups.get(input) || [input]) {
      if (box.disabled) continue;
      const row = rows.get(box.closest('[data-camera-row]'));
      box.checked = input.checked;
      if (box.checked) {
        if (box === row.talk || box === row.ptz || box.value.startsWith('ptz_')) row.live.checked = true;
        if (box === row.export || box === row.delete || box === row.purge) row.archive.checked = true;
      } else {
        if (box === row.live) {
          row.talk.checked = row.ptz.checked = false;
          for (const child of Object.values(row)) if(child.value.startsWith('ptz_')) child.checked=false;
        }
        if (box === row.archive) {
          for (const child of [row.export, row.delete, row.purge]) if (child) child.checked = false;
        }
      }
    }
    refresh();
  });
  refresh();
}
