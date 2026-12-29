(() => {
  const {tools, storage} = document.currentScript.dataset;
  // The URL fragment stays client-side. Preserve previously bookmarked editors.
  function storageBookmark() {
    if (storage && ['#nas', '#local-policy', '#settings_category_retention', '#settings_category_storage_protection',
                    '#local_keep_days', '#local_quota_gb', '#disk_min_free_gb'].includes(location.hash)) {
      location.replace(storage + location.hash);
    }
  }
  storageBookmark();
  window.addEventListener('hashchange', storageBookmark);
  if (tools && ['#ping_history', '#recorder-diagnostics'].includes(location.hash))
    location.replace(tools + location.hash);
})();
