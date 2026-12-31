'use strict';

// The timeline API supplies time-ordered media and detections intersected with
// playable footage. Reuse its sequence boundaries and quiet periods.
window.recordingActivity = (() => {
  const kinds = ['motion', 'person'];
  const modes = ['all', 'recordings', 'detections'];
  const pageSize = 50;
  const t = window.akealensT;

  function derive(day, groups) {
    const rows = [], files = {motion: [], person: []}, ready = new Set(), episodes = new Set();
    let covered = 0, end = day.start, recordings = 0;
    for (const file of day.events) {
      if (file.recording_id) ready.add(file.recording_id);
      if (file.episode) episodes.add(file.episode);
      if (file.deleted || file.sequence_duplicate) continue;
      // Union of actual recorded intervals, never count overlapping pre-roll twice.
      const right = Math.min(file.end, day.end);
      covered += Math.max(0, right - Math.max(end, file.start));
      end = Math.max(end, right);
      if (file.continuous) files.motion.push(file);
      if (file.continuous || file.recording_mode === 'motion') files.person.push(file);
    }

    const pending = new Map(), statuses = new Map();
    for (const item of day.provisional || []) {
      if (item.episode) statuses.set(item.episode, item.status);
      const key = item.sequence || item.episode || item.id;
      if (!ready.has(item.id) && !groups.has(key) && !episodes.has(item.episode)) {
        pending.set(key, {key: 'pending:' + key, at: item.start, pending: item});
      }
    }
    rows.push(...pending.values());
    for (const [id, parts] of groups) {
      const file = parts[0], last = parts.at(-1);
      if (!file.deleted) recordings++;
      rows.push({key: 'record:' + id, at: Math.max(day.start, file.start),
        id, file, duration: parts.total, status: statuses.get(last.episode)});
    }

    // A motion marker can only start on continuous footage. A person marker
    // can also start on a recording made in All motion mode.
    const detections = [];
    const index = {motion: 0, person: 0};
    for (const detection of day.detections || []) {
      const [at, until, kind] = detection;
      if (!kinds.includes(kind) || until <= at) continue;
      while (files[kind][index[kind]]?.end <= at) index[kind]++;
      const file = files[kind][index[kind]];
      if (!file || at < file.start) continue;
      detections.push(detection);
      rows.push({key: kind + ':' + at, at, file, kind, duration: until - at});
    }
    rows.sort((a, b) => b.at - a.at);
    return {rows, detections, recordings, covered, available: kinds.filter(kind => files[kind].length)};
  }

  function attach({$, time, durationText, groupKey, openSequence, provisionalLabel, playEvent, draw}) {
    const list = $('events');
    const storageKey = 'akealens.activity.' + document.getElementById('timeline-app').dataset.viewer;
    let mode = 'all', start = 0, current = null, model, pendingKey;
    let visible = new Map(), selectedGroup = null, selectedMarker = null;
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey));
      if (modes.includes(saved?.mode)) mode = saved.mode;
      for (const kind of kinds) $('show-' + kind).checked = saved?.[kind] !== false;
    } catch (_) { /* Private browsing can disable storage. */ }

    function remember() {
      try {
        localStorage.setItem(storageKey, JSON.stringify({mode,
          motion: $('show-motion').checked, person: $('show-person').checked}));
      } catch (_) { /* Keep the current choice for this page. */ }
    }

    function highlight() {
      for (const el of list.querySelectorAll('button')) {
        const active = selectedMarker ? el.dataset.key === selectedMarker :
          selectedGroup != null && el.dataset.eventId === String(selectedGroup);
        el.classList.toggle('selected', active);
        if (active) el.setAttribute('aria-current', 'true');
        else el.removeAttribute('aria-current');
      }
    }

    function select(file) {
      const id = file && groupKey(file);
      if (selectedGroup !== id) selectedMarker = null;
      selectedGroup = id;
      highlight();
    }

    function updateRow(el, row, previous) {
      // A growing day often leaves the entire visible page unchanged.
      // Keep its nodes and labels but use the newest file objects for playback.
      if (previous && previous.at === row.at && previous.duration === row.duration &&
          previous.status === row.status && previous.pending?.status === row.pending?.status &&
          previous.pending?.id === row.pending?.id &&
          previous.file?.deleted === row.file?.deleted && previous.file?.approx === row.file?.approx &&
          (!row.file || openSequence(previous.file) === openSequence(row.file))) return;
      el.dataset.key = row.key;
      const [label, details] = el.children;
      label.textContent = time(row.at) + (row.file?.approx ? ' ≈' : '');
      if (row.pending) {
        el.className = 'nvr-provisional-event';
        el.dataset.recordingId = row.pending.id;
        details.textContent = provisionalLabel(row.pending.status);
      } else if (row.kind) {
        el.className = row.kind;
        details.textContent = t('timeline_' + row.kind) + ' · ' + durationText(row.duration);
      } else {
        el.dataset.eventId = row.id;
        el.className = row.file.deleted ? 'recording-deleted' : '';
        const parts = [t('Aufzeichnung'), durationText(row.duration)];
        if (row.file.deleted) parts.push(t('recording_deleted'));
        else if (openSequence(row.file)) parts.push(provisionalLabel(row.status || 'processing'));
        details.textContent = parts.join(' · ');
      }
    }

    function display(reset) {
      const hasDetections = model.detections.length > 0;
      const view = hasDetections ? mode : 'recordings';
      for (const kind of kinds) {
        $('show-' + kind).closest('label').hidden = !model.available.includes(kind);
      }
      const enabled = new Set(model.available.filter(kind => $('show-' + kind).checked));
      current.visibleDetections = model.detections.filter(d => enabled.has(d[2]));
      const rows = model.rows.filter(row => row.kind ?
        view !== 'recordings' && enabled.has(row.kind) : view !== 'detections');
      $('detections').hidden = $('detection-link').hidden = !hasDetections;
      $('detection-link-count').textContent = model.detections.length;
      $('detection-count').textContent = enabled.size === model.available.length ? model.detections.length :
        current.visibleDetections.length + ' / ' + model.detections.length;
      for (const button of $('activity-view').querySelectorAll('button')) {
        const active = button.value === view;
        button.setAttribute('aria-pressed', String(active));
        button.classList.toggle('btn-primary', active);
        button.classList.toggle('btn-neutral', !active);
      }
      $('summary').textContent = t('activity_recordings') + ' · ' + model.recordings +
        ' · ' + durationText(model.covered);
      $('count').textContent = rows.length;

      // Stay on the same entries while newer rows arrive, including at a page
      // boundary. Only render a bounded page and reuse focused controls.
      const focus = list.contains(document.activeElement) ? document.activeElement : null;
      const scroll = reset ? 0 : list.scrollTop;
      if (!reset && (focus || start || scroll)) {
        const anchor = focus || list.firstElementChild;
        const old = [...visible.keys()].indexOf(anchor?.dataset.key);
        const index = rows.findIndex(row => row.key === anchor?.dataset.key);
        if (old >= 0 && index >= 0) start = Math.max(0, index - old);
      }
      if (rows.length <= pageSize || start >= rows.length) start = 0;
      const previous = reset ? new Map() : visible;
      const page = rows.slice(start, start + pageSize);
      visible = new Map(page.map(row => [row.key, row]));
      $('detection-pages').hidden = rows.length <= pageSize;
      $('earlier').disabled = start === 0;
      $('later').disabled = start + pageSize >= rows.length;
      $('activity-page').textContent = (start + 1) + '–' + (start + page.length) + ' / ' + rows.length;
      const existing = new Map();
      for (const el of [...list.children]) {
        if (visible.has(el.dataset.key)) existing.set(el.dataset.key, el);
        else el.remove();
      }
      page.forEach((row, i) => {
        let el = existing.get(row.key);
        if (!el) {
          el = document.createElement(row.pending ? 'div' : 'button');
          if (!row.pending) el.type = 'button';
          el.append(document.createElement('strong'), document.createElement('small'));
        }
        updateRow(el, row, previous.get(row.key));
        if (list.children[i] !== el) list.insertBefore(el, list.children[i] || null);
      });
      $('activity-empty').hidden = rows.length > 0;
      $('activity-empty').textContent = t(hasDetections ? 'activity_empty' : 'Keine zeitlich zugeordneten Aufnahmen.');
      if (focus?.isConnected && document.activeElement !== focus) focus.focus({preventScroll: true});
      list.scrollTop = scroll;
      if (selectedMarker && !model.rows.some(row => row.key === selectedMarker)) selectedMarker = null;
      highlight();
    }

    function render(day, groups, reset) {
      if (reset) {
        start = 0;
        selectedMarker = selectedGroup = null;
      }
      if (!day) {
        current = model = null;
        visible.clear();
        list.replaceChildren();
        $('summary').textContent = '';
        $('count').textContent = '0';
        for (const id of ['detections', 'detection-link', 'detection-pages', 'activity-empty']) $(id).hidden = true;
        return;
      }
      const key = JSON.stringify((day.provisional || []).map(p => [p.id, p.episode, p.start, p.status]));
      if (!reset && current === day && key === pendingKey) return;
      pendingKey = key;
      current = day;
      model = derive(day, groups);
      display(reset);
    }

    list.addEventListener('click', event => {
      const row = visible.get(event.target.closest('button')?.dataset.key);
      if (!row?.file) return;
      selectedMarker = null;
      playEvent(row.file, row.at);
      if (row.kind) {
        selectedMarker = row.key;
        select(row.file);
      }
    });
    function change(view, persist = true) {
      if (!current) return;
      mode = view;
      start = 0;
      if (persist) remember();
      display(true);
      draw();
    }
    for (const kind of kinds) $('show-' + kind).addEventListener('change', () => change(mode));
    for (const button of $('activity-view').querySelectorAll('button')) {
      button.addEventListener('click', () => change(button.value));
    }
    $('detection-link').addEventListener('click', () => {
      change('detections', false);
      const panel = $('events-panel');
      panel.open = true;
      panel.querySelector('summary').focus({preventScroll: true});
      panel.scrollIntoView({block: 'start'});
    });
    for (const [id, step] of [['earlier', -1], ['later', 1]]) {
      $(id).addEventListener('click', () => {
        start = Math.max(0, start + step * pageSize);
        display(true);
      });
    }
    return {render, select};
  }

  return {derive, attach};
})();
