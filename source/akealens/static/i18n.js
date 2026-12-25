// UI-only translation helper. The server embeds the selected locale as inert JSON.
(function () {
  'use strict';
  const messages = JSON.parse(document.getElementById('ui-messages').textContent);
  window.akealensLocale = document.documentElement.dataset.uiLocale;
  window.akealensT = (key, values={}) => {
    const str = Object.prototype.hasOwnProperty.call(messages,key) ? messages[key] : String(key ?? '');
    return str.replace(/\{([a-zA-Z_]+)\}/g, (all,k) => Object.prototype.hasOwnProperty.call(values,k) ? String(values[k]) : all);
  };
  document.addEventListener('DOMContentLoaded', () => {
    const select = document.getElementById('ui-language');
    if (select) select.addEventListener('change', () => select.form.requestSubmit());
    const percentages = document.querySelectorAll('[data-percent]');
    if (percentages.length) {
      const percent = new Intl.NumberFormat(window.akealensLocale, {style: 'percent', maximumFractionDigits: 1});
      for (const value of percentages) value.textContent = percent.format(Number(value.dataset.percent) / 100);
    }
  });
})();
