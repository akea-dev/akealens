'use strict';

window.timelineDownload = (() => {
  const groupKey = item => item.sequence || item.episode || item.id;
  const openSequence = item => item.episode && !(item.sequence_closed ?? item.closed);
  const members = (groups, item) => groups.get(groupKey(item)) || [item];
  const position = (item, elapsed) => item.elapsedBefore + elapsed - (item.sequence_skip || 0);

  // Keep server order and the original objects used by playback and activity.
  // Only a server-confirmed duplicate or repeated prefix reduces playing time.
  function group(events) {
    const groups = new Map();
    for (const item of events) {
      if (item.sequence_duplicate) continue;
      const id = groupKey(item);
      if (!groups.has(id)) groups.set(id, []);
      const parts = groups.get(id);
      item.elapsedBefore = parts.total || 0;
      parts.total = position(item, item.duration);
      parts.push(item);
    }
    return groups;
  }

  function createDownload({$, time, message, t}) {
    const link = $('download'), original = $('original');

    function show(title) {
      link.title = title;
      link.setAttribute('aria-label', title);
      link.hidden = false;
    }

    return function setDownload(item, groups, day) {
      // Stopping, changing cameras and selecting a new part all retire the old action.
      original.hidden = link.hidden = true;
      original.removeAttribute('href');
      link.onclick = link.onkeydown = null;
      for (const attr of ['href', 'aria-disabled', 'tabindex', 'title', 'aria-label']) {
        link.removeAttribute(attr);
      }
      if (!item || link.dataset.restricted === '1') return;

      if (!item.deleted && openSequence(item)) {
        const pending = t('sequence_pending');
        show(pending);
        link.setAttribute('aria-disabled', 'true');
        link.tabIndex = 0;
        link.onclick = () => message(pending);
        // An anchor without href has no native keyboard activation.
        link.onkeydown = event => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            message(pending);
          }
        };
        return;
      }

      const mov = item.url.endsWith('.mov');
      if (mov) {
        original.href = item.url + '?download=1';
        original.hidden = false;
      }
      const parts = members(groups, item);
      const multipart = item.sequence_size > 1 || parts.length > 1 ||
        (!item.split_episode && (item.part !== 0 || !item.final));
      let title = t(mov ? 'MP4 herunterladen' : 'Download');
      if (!item.episode || !multipart) {
        link.href = item.url + (mov ? '?compatible=1&download=1' : '?download=1');
        show(title);
        return;
      }

      const button = $('export');
      if (item.deleted || !item.closed || !button || button.closest('.nvr-export')?.hidden) return;
      const multipleEpisodes = parts.some(part => part.episode !== item.episode);
      if (multipleEpisodes) title += ' · ' + time(parts[0].start) + ' – ' + time(parts.at(-1).end);
      // A whole episode can span midnight. Split or combined sequences use
      // the server token for the selected day, including any omitted duplicates.
      const bySequence = item.split_episode || item.sequence_size > parts.length || multipleEpisodes;
      link.href = '#nvr-export-status';
      link.onclick = event => {
        event.preventDefault();
        const detail = bySequence ? {sequence: item.sequence_token, day} : {episode: item.episode};
        document.dispatchEvent(new CustomEvent('episode-export', {detail}));
        $('export-status').scrollIntoView({block: 'nearest'});
      };
      show(title);
    };
  }

  return {groupKey, openSequence, group, members, position, createDownload};
})();
