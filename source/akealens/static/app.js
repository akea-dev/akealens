(() => {
  const notice = document.getElementById('frontend-update');
  if (!notice) return;
  let checking = false, last = -Infinity;
  async function check() {
    if (document.hidden || checking || performance.now()-last < 30000 || notice.classList.contains('available')) return;
    checking = true;
    last = performance.now();
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(notice.dataset.check, {cache:'no-store', credentials:'same-origin', signal:controller.signal});
      if (!response.ok || response.redirected) return;
      const {build} = await response.json();
      if (/^[a-f0-9]{24}$/.test(build) && build !== notice.dataset.build) {
        console.info('Akealens update', {client:notice.dataset.build, server:build});
        notice.classList.add('available');
      }
    } catch { /* Offline or suspended. Check again on the next visible interval. */ }
    finally { clearTimeout(timer); checking = false; }
  }
  document.addEventListener('visibilitychange', check);
  window.addEventListener('pageshow', check);
  setInterval(check, 300000);
})();

document.addEventListener('DOMContentLoaded', function () {
  var button = document.getElementById('theme-toggle');
  if (!button) { return; }
  button.addEventListener('click', function () {
    var root = document.documentElement;
    var next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    root.setAttribute('data-theme', next);
    try { localStorage.setItem('theme', next); } catch (e) { /* storage may be blocked */ }
    if(root.dataset.account==='1') fetch('/profile/theme',{method:'POST',body:new URLSearchParams({theme:next,csrf_token:root.dataset.csrf})}).catch(()=>{});
  });
});

// Test audio decoding on the actual authenticated clip. A browser may
// accept MOV and display H.264 while dropping the entire G.711 track.
// Only try direct playback when decoded audio bytes can be observed.
window.archiveSource = function (video, url, ready) {
    const mov = url.endsWith('.mov');
    const direct = mov && 'webkitAudioDecodedByteCount' in video;
    const compatible = url + '?compatible=1';
    const original = direct || !mov ? url : compatible;
    const controller = new AbortController();
    const signal = controller.signal;
    const stop = () => controller.abort();
    let onMetadata;
    function load(source, offset) {
        video.pause();
        video.preload = 'metadata';
        if (onMetadata) video.removeEventListener('loadedmetadata', onMetadata);
        onMetadata = () => ready(offset);
        video.addEventListener('loadedmetadata', onMetadata, {once:true, signal});
        video.src = source;
        video.load();
    }
    if (direct) {
        const probe = new AbortController();
        signal.addEventListener('abort', () => probe.abort(), {once:true});
        let start;
        function check(event) {
            if (video.getAttribute('src') !== url) return;
            if (event.type !== 'error') {
                if (video.webkitAudioDecodedByteCount > 0) {
                    probe.abort();
                    return;
                }
                if (event.type === 'playing') start = video.currentTime;
                if (event.type !== 'ended' && (start == null || video.currentTime-start < .35)) return;
            }
            event.stopImmediatePropagation();
            probe.abort();
            load(compatible, event.type === 'ended' || start == null ? undefined : video.currentTime);
        }
        for (const event of ['error','playing','timeupdate','ended']) {
            video.addEventListener(event, check, {capture:true, signal:probe.signal});
        }
    }
    if (video.getAttribute('src') === original && video.readyState >= 1) ready();
    else load(original);
    return stop;
};

/* AKEALENS - LIVE DASHBOARD */

document.addEventListener('DOMContentLoaded', function () {

    const root = document.getElementById('akealens-dashboard');

    if (!root) return;

    const feed = document.getElementById('akealens-feed');
    const status = document.getElementById('akealens-sync');
    const dialog = document.getElementById('akealens-player');
    const stage = document.getElementById('akealens-player-stage');

    let busy = false;
    let lastHTML = feed.innerHTML;

    // Separate video player, outside the refreshed content.

    root.addEventListener('click', function (event) {

        const button = event.target.closest('[data-watch]');

        if (!button) return;

        event.preventDefault();
        event.stopPropagation();

        const card = button.closest('.video-card');

        if (!card || dialog.open) return;

        let player;

        const url = new URL(
            card.dataset.ref,
            location.href
        );

        if (
            url.origin !== location.origin ||
            !/^\/(media|pending)\//.test(url.pathname)
        ) return;

        player = document.createElement('video');

        player.controls = true;
        player.playsInline = true;
        player.preload = 'metadata';

        player.className = 'video-player';

        stage.replaceChildren(player);

        document.getElementById(
            'akealens-player-title'
        ).textContent = card.dataset.title || window.akealensT('Video');

        dialog.showModal();

        player.stopArchive = window.archiveSource(player, url.href, offset => {
            if (offset) player.currentTime = offset;
            player.play().catch(function () {});
        });
    });

    dialog.addEventListener('close', function () {

        const video = stage.querySelector('video');

        if (video) {
            video.stopArchive?.();
            video.pause();
            video.removeAttribute('src');
            video.load();
        }

        stage.replaceChildren();
    });

    if(root.querySelector('#file-browser'))return;
    // Fetch the existing authenticated dashboard.
    // Only replace the feed if its contents changed.

    async function refresh() {

        if (busy || document.hidden) return;

        busy = true;

        const ctrl = new AbortController();

        const timeout = setTimeout(function () {
            ctrl.abort();
        }, 8000);

        try {

            const response = await fetch(
                location.pathname + location.search,
                {
                    credentials: 'same-origin',
                    cache: 'no-store',
                    signal: ctrl.signal
                }
            );

            if (!response.ok || response.redirected) {
                throw new Error('HTTP/session');
            }

            const doc = new DOMParser().parseFromString(
                await response.text(),
                'text/html'
            );

            const next = doc.getElementById('akealens-feed');

            if (!next) {
                throw new Error('Session or page changed');
            }

            if (next.innerHTML !== lastHTML) {
                feed.innerHTML = next.innerHTML;
                lastHTML = next.innerHTML;
            }

            status.textContent =
                window.akealensT('Aktuell · ') +
                new Date().toLocaleTimeString(window.akealensLocale);

        } catch (err) {

            status.textContent =
                window.akealensT('Aktualisierung fehlgeschlagen – ') +
                window.akealensT('Seite ggf. neu laden');

        } finally {

            clearTimeout(timeout);
            busy = false;
        }
    }

    document.getElementById(
        'akealens-refresh'
    ).addEventListener('click', refresh);

    document.addEventListener(
        'visibilitychange',
        function () {
            if (!document.hidden) refresh();
        }
    );

    setInterval(refresh, 10000);

    refresh();
});


/* Keep settings fields enabled inside collapsed categories; reveal invalid fields. */
document.addEventListener('invalid', function (event) {
  const category = event.target.closest('details.settings-category');
  if (category) category.open = true;
}, true);

/* Desktop: visible categories. Mobile: start compact, except a linked category. */
document.addEventListener('DOMContentLoaded', function () {
  if (!window.matchMedia('(max-width: 650px)').matches) return;
  const categories = [...document.querySelectorAll('details.settings-category')];
  const linked = categories.find(category => '#' + category.dataset.settingsCategory === location.hash);
  categories.forEach(category => { category.open = category === (linked || categories[0]); });
});

document.querySelectorAll('[data-camera-auth]').forEach(form => {
    const selector = form.elements.auth;
    const group = form.querySelector('[data-auth-password]');
    const password = form.elements.password;
    function selectMethod() {
        const tapo = selector.value === 'tapo';
        group.hidden = !tapo;
        password.disabled = !tapo;
        password.required = tapo && password.hasAttribute('data-required');
        form.querySelectorAll('[data-auth-method]').forEach(detail => {
            detail.hidden = detail.dataset.authMethod !== selector.value;
        });
    }
    selector.addEventListener('change', selectMethod);
    selectMethod();
});

document.addEventListener('DOMContentLoaded', () => {
  const defaults = document.getElementById('camera-credentials');
  if (!defaults) return;

  // The credential form redirects back to the existing settings fragment.
  const syncDefaultsNavigation = () => {
    const shown = location.hash === '#' + defaults.id || defaults.classList.contains('is-selected');
    for (const [href, current] of [[defaults.dataset.camerasUrl, shown], [defaults.dataset.settingsUrl, !shown]]) {
      const link = document.querySelector('.drawer-links > a[href="' + CSS.escape(href) + '"]');
      if (link && current) link.setAttribute('aria-current', 'page');
      else link?.removeAttribute('aria-current');
    }
    const next = document.querySelector('.language-form input[name="next"]');
    if (next) {
      const target = new URL(location.href);
      if (shown) target.searchParams.set('view', 'camera-credentials');
      next.value = target.pathname + target.search + target.hash;
    }
  };
  syncDefaultsNavigation();
  window.addEventListener('hashchange', syncDefaultsNavigation);
});

window.akealensLocalTimes = (root = document) => {
  const dates = root.querySelectorAll('time[data-local-time]');
  if (!dates.length) return;
  const formatter = new Intl.DateTimeFormat(document.documentElement.dataset.uiLocale,
    { year:'numeric', month:'short', day:'numeric', hour:'2-digit', minute:'2-digit',
      second:'2-digit', timeZoneName:'shortOffset', calendar:'gregory' });
  for (const time of dates) {
    const date = new Date(Number(time.dataset.localTime) * 1000);
    if (Number.isNaN(date.valueOf())) continue;
    time.dateTime = date.toISOString();
    time.textContent = formatter.format(date);
  }
};
document.addEventListener('DOMContentLoaded', () => window.akealensLocalTimes());

document.addEventListener('submit', async event => {
  const form = event.target;
  if (!form.matches('[data-connection-review]')) return;
  event.preventDefault();
  const data = new FormData(form);
  const send = async () => {
    const response = await fetch(form.action, {method:'POST', body:data, headers:{'X-Review':'camera'}});
    if (!response.ok || response.redirected) throw Error();
    return response.json();
  };
  try {
    let result = await send();
    if (result.review && confirm(result.warning)) {
      data.set('review',result.review);
      result = await send();
    }
    if (result.saved) location.assign(form.action);
  } catch { alert(window.akealensT('settings_invalid')); }
});
