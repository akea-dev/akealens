(() => {
  const {tools, storage, general, remote} = document.currentScript.dataset;
  // The URL fragment stays client-side. Preserve previously bookmarked editors.
  function followBookmark() {
    // A fragment can target an inactive field. Keep its parent control reachable.
    for (const [url, category, keys] of [
      [general, 'settings_category_export', ['daily_export_enabled', 'max_export_hours', 'daily_export_retention_minutes']],
      [remote, 'settings_category_remote', ['turn_enabled', 'turn_tls_enabled', 'turn_ttl_seconds']]
    ]) {
      if (url && !document.getElementById(category) && [category, ...keys].includes(location.hash.slice(1))) {
        location.replace(url + '#' + category);
        return;
      }
    }
    if (storage && ['#nas', '#local-policy', '#settings_category_retention', '#settings_category_storage_protection',
                    '#local_keep_days', '#local_quota_gb', '#disk_min_free_gb'].includes(location.hash)) {
      location.replace(storage + location.hash);
    }
  }
  followBookmark();
  window.addEventListener('hashchange', followBookmark);
  if (tools && ['#ping_history', '#recorder-diagnostics'].includes(location.hash))
    location.replace(tools + location.hash);
})();
