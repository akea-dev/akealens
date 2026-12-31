'use strict';

// An execute request may have reached the source even if its response was
// lost. Ask once for status using the original scope. Never resend the action.
window.recordingOutcome = async function (send, remote) {
  let pending;
  async function receive(check) {
    const response = await send(check);
    if (response.redirected || !response.ok) {
      if (response.status >= 400 && response.status < 500 && !check) return {rejected: true};
      throw Error();
    }
    const result = await response.json();
    if (response.status === 202 || result.unknown) {
      pending = {...result, ok: false, unknown: result.unknown || 1};
      if (!check) throw Error();
      return pending;
    }
    return result;
  }
  try {
    return await receive(false);
  } catch (_) {
    if (remote) {
      try { return await receive(true); } catch (_) { /* No authoritative outcome. */ }
    }
    return pending || {uncertain: true};
  }
};

window.recordingTotals = function (result) {
  const parts = [];
  const keys = ['done', 'skipped', 'failed', 'unknown'];
  for (const key of keys) {
    if (Number.isInteger(result[key]) && (result[key] || key === 'done')) {
      parts.push(window.akealensT(key === 'unknown' ? 'remote_unknown' : 'files_' + key) +
        ' ' + result[key].toLocaleString(document.documentElement.lang));
    }
  }
  if (result.unknown || result.uncertain) parts.push(window.akealensT('remote_check_archive'));
  return parts.join(' · ');
};
