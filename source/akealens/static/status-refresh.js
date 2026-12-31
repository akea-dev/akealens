// Only the two diagnostics panels use this refresh loop. Commands are never scheduled.
window.akealensStatus = (() => {
  async function request(url, options, controller = new AbortController()) {
    const {signal} = controller;
    // Bound the whole read, even if the transport delivers a late response or body.
    const aborted = new Promise((_, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason), {once: true});
    });
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await Promise.race([
        fetch(url, {...options, signal, cache: 'no-store', redirect: 'manual'}), aborted
      ]);
      const denied = response.redirected || response.type === 'opaqueredirect' ||
        response.status === 401 || response.status === 403;
      const html = response.ok && !denied && options.method === 'GET'
        ? await Promise.race([response.text(), aborted]) : null;
      return {response, denied, html};
    } finally {
      clearTimeout(timer);
    }
  }

  function watch(panel, {interval, fixedRate = false, url, render, running = () => true, onError, onDenied}) {
    let timer, pending;
    let paused = false, stopped = false, retry = false;
    const visible = () => !document.hidden && !panel.hidden && panel.isConnected;
    const needed = () => !paused && !stopped && visible() && (retry || running());

    function cancel() {
      clearTimeout(timer);
      timer = null;
      pending?.abort();
      pending = null;
    }

    function stop(response) {
      stopped = true;
      cancel();
      onDenied?.(response);
    }

    function schedule(delay = interval) {
      if (needed()) timer = setTimeout(poll, delay);
    }

    async function poll() {
      timer = null;
      if (pending || !needed()) return;
      const started = performance.now();
      const controller = pending = new AbortController();
      try {
        const {response, denied, html} = await request(url(), {method: 'GET'}, controller);
        if (pending !== controller || !visible()) return;
        if (denied) return stop(response);
        if (!response.ok) throw new Error('Status unavailable');
        render(new DOMParser().parseFromString(html, 'text/html'));
        retry = false;
      } catch {
        if (pending !== controller || !visible()) return;
        retry = true;
        onError?.();
      } finally {
        if (pending === controller) {
          pending = null;
          schedule(fixedRate ? Math.max(0, interval - (performance.now() - started)) : interval);
        }
      }
    }

    function visibilityChanged() {
      if (!visible()) cancel();
      else if (!timer && !pending) poll();
    }
    document.addEventListener('visibilitychange', visibilityChanged);
    new MutationObserver(visibilityChanged).observe(panel, {attributeFilter: ['hidden']});
    schedule();

    return {
      get stopped() { return stopped; },
      pause() { paused = true; cancel(); },
      refresh() {
        cancel();
        paused = false;
        retry = true;
        return poll();
      },
      stop
    };
  }
  return {watch, request};
})();
