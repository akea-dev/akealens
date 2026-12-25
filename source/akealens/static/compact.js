'use strict';
// Presentation only; no network calls or changes to media sources.
document.addEventListener('DOMContentLoaded', () => {
  const menu = document.getElementById('app-menu');
  const opener = document.getElementById('menu-open');
  if (menu && opener) {
    opener.addEventListener('click', () => {
      if (menu.open) return;
      if (typeof menu.showModal === 'function') menu.showModal();
      else menu.setAttribute('open', '');
      opener.setAttribute('aria-expanded', 'true');
    });
    const closed = () => { opener.setAttribute('aria-expanded', 'false'); opener.focus(); };
    const close = () => {
      if (typeof menu.close === 'function') menu.close();
      else { menu.removeAttribute('open'); closed(); }
    };
    document.getElementById('menu-close').addEventListener('click', close);
    menu.addEventListener('close', closed);
    menu.addEventListener('click', e => {
      if (e.target !== menu) return;
      const r = menu.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) close();
    });
  }
  const video = document.getElementById('nvr-video');
  if (!video) return;
  const pad = document.getElementById('nvr-ptz-pad');
  const ptz = document.getElementById('nvr-ptz-toggle');
  ptz.addEventListener('click', () => {
    pad.hidden = !pad.hidden;
    ptz.setAttribute('aria-expanded', String(!pad.hidden));
  });
  document.addEventListener('click', e => {
    if (!pad.hidden && !pad.contains(e.target) && !ptz.contains(e.target)) {
      pad.hidden = true; ptz.setAttribute('aria-expanded', 'false');
    }
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !pad.hidden) { pad.hidden = true; ptz.setAttribute('aria-expanded', 'false'); ptz.focus(); }
  });
  if (window.matchMedia('(max-width: 800px)').matches) {
    document.getElementById('nvr-calendar-panel').open = false;
    document.getElementById('nvr-events-panel').open = false;
  }
  const fullscreen = document.getElementById('nvr-fullscreen');
  const state = document.getElementById('nvr-fullscreen-state');
  fullscreen.addEventListener('click', async () => {
    state.textContent = '';
    try {
      // iOS native media fullscreen preserves the established rotation behavior.
      if (typeof video.webkitEnterFullscreen === 'function' && video.webkitSupportsFullscreen !== false) video.webkitEnterFullscreen();
      else if (typeof video.requestFullscreen === 'function') await video.requestFullscreen();
      else if (typeof video.webkitRequestFullscreen === 'function') video.webkitRequestFullscreen();
      else throw Error('fullscreen unavailable');
    } catch (_) { state.textContent = window.akealensT('Fullscreen unavailable'); }
  });
});
