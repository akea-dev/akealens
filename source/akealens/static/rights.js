'use strict';

// The hidden value retains the grouped form contract. Mixed checkboxes never
// round a partial grant up to a complete group on an unrelated form save.
const ptzRows = new Map();
for (const value of document.querySelectorAll('[data-ptz-value]')) {
  const row = value.closest('[data-camera-row]');
  const control = row.querySelector('[data-ptz=control]');
  const management = row.querySelector('[data-ptz=management]');
  const live = row.querySelector('[data-right][value=live], [name=selected]');
  const off = row.querySelector('[data-ptz-off]');
  if (value.value === 'keep') control.indeterminate = management.indeterminate = true;
  function change(box) {
    if (box === management && box.checked) control.checked = true;
    if (box === control && !box.checked) management.checked = false;
    if (control.checked) live.checked = true;
    value.value = management.checked ? 'management' : control.checked ? 'control' : 'off';
    if (!row.hasAttribute('data-ptz-legacy')) return;
    row.removeAttribute('data-ptz-legacy');
    for (const input of [control, management]) {
      input.indeterminate = false;
      input.removeAttribute('aria-description');
      const label = input.closest('label');
      label.classList.remove('rights-ptz-legacy');
      label.classList.toggle('rights-missing', input.disabled);
      label.removeAttribute('title');
    }
    row.querySelector('[data-ptz-info]').hidden = true;
    off.hidden = true;
  }
  for (const box of [control, management]) box.addEventListener('change', () => change(box));
  off?.addEventListener('click', () => {
    control.checked = false;
    control.dispatchEvent(new Event('change', {bubbles:true}));
    (control.disabled ? live : control).focus();
  });
  ptzRows.set(row, {control, management, change});
}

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
    if (kind === 'function') {
      scope = bulk.value.startsWith('ptz_') ?
        [...matrix.querySelectorAll('[data-ptz="' + bulk.value.slice(4) + '"]')] :
        all.filter(box => box.value === bulk.value);
    }
    // Only explicit deletion columns on editable roles may include remote
    // methods. Administrator exceptions and source shares stay per camera.
    if (!bulk.hasAttribute('data-remote-delete')) {
      scope = scope.filter(box => !box.hasAttribute('data-individual'));
    }
    // Require an explicit check in the permanent deletion column.
    if (kind !== 'function') scope = scope.filter(box => box.value !== 'purge');
    groups.set(bulk, scope);
  }
  function editable(box) {
    if (box.disabled) return false;
    // Bulk Live removal would also revoke the legacy PTZ grant.
    return !(box.dataset.ptz || box.value === 'live') || !box.closest('[data-ptz-legacy]');
  }
  function refresh() {
    for (const [bulk, boxes] of groups) {
      const scope = boxes.filter(editable);
      bulk.disabled = !scope.length;
      const count = scope.filter(box => box.checked).length;
      bulk.checked = count > 0 && count === scope.length;
      bulk.indeterminate = count > 0 && count < scope.length;
    }
  }
  matrix.addEventListener('change', event => {
    const input = event.target;
    if (input.matches('[data-ptz], [data-convert]')) {
      if (input.matches('[data-convert]') && input.checked) {
        rows.get(input.closest('[data-camera-row]')).archive.checked = true;
      }
      refresh();
      return;
    }
    for (const box of groups.get(input)?.filter(editable) || [input]) {
      const container = box.closest('[data-camera-row]');
      const row = rows.get(container);
      const ptz = ptzRows.get(container);
      box.checked = input.checked;
      if (box.dataset.ptz) {
        ptz.change(box);
      } else if (box.checked) {
        if (box === row.talk) row.live.checked = true;
        if (box === row.delete || box === row.purge) row.archive.checked = true;
      } else {
        if (box === row.live) {
          if (container.hasAttribute('data-ptz-legacy')) {
            row.live.checked = true;
            container.querySelector('[data-ptz-info]').click();
            continue;
          }
          row.talk.checked = ptz.control.checked = false;
          ptz.change(ptz.control);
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
