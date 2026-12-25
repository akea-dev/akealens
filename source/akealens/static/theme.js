// applied before the page paints, so there is no flash of the wrong theme
(function () {
  var saved = null;
  try { saved = localStorage.getItem('theme'); } catch (e) { /* storage may be blocked */ }
  var preferred = document.documentElement.dataset.preferredTheme;
  var theme = (preferred === 'auto' ? null : preferred) || (preferred === 'auto' ? null : saved) || (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  document.documentElement.setAttribute('data-theme', theme);
})();
