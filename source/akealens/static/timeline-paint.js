'use strict';

window.timelinePaint = (() => {
  const pad = 8;

  // Only event bars extend past their actual duration, both in paint and hit testing.
  const minimumWidth = event => event.continuous ? 0 : 2;

  // Pointer coordinates retain fractional CSS pixels. Only the drawing
  // buffer uses the rounded clientWidth and the device pixel ratio.
  function fraction(canvas, clientX) {
    const {left, width} = canvas.getBoundingClientRect();
    const ratio = (clientX - left - pad) / Math.max(1, width - 2 * pad);
    return Math.max(0, Math.min(1, ratio));
  }

  function timeAt(canvas, clientX, start, seconds) {
    return start + fraction(canvas, clientX) * seconds;
  }

  function snapTime(canvas, t, seconds, events) {
    if (events.some(e => e.start <= t && e.end > t)) return t;
    const secondsPerPixel = seconds / Math.max(1, canvas.getBoundingClientRect().width - 2 * pad);
    const painted = events.find(e => {
      const tolerance = minimumWidth(e) * secondsPerPixel;
      return e.end - e.start < tolerance && t >= e.start && t <= e.start + tolerance;
    });
    return painted ? painted.start : t;
  }

  function draw(canvas, {start, seconds, events, provisional = [], detections = [], ptzMarks = [],
                         cursor, now, today = false, fullDay = false, time}) {
    const width = canvas.clientWidth;
    if (!width) return false;
    const dpr = Math.min(3, window.devicePixelRatio || 1), height = 92;
    const W = Math.round(width * dpr), H = Math.round(height * dpr);
    if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    const track = width - 2 * pad, end = start + seconds;
    if (track <= 0) return false;
    const css = getComputedStyle(canvas), color = n => css.getPropertyValue(n).trim();
    const x = t => pad + (t - start) / seconds * track;
    ctx.fillStyle = color('--nvr-track');
    ctx.fillRect(pad, 32, track, 28);
    const tickCount = Math.max(2, Math.min(10, Math.floor(track / (seconds < 900 ? 95 : 75))));
    ctx.font = '11px system-ui';
    ctx.fillStyle = ctx.strokeStyle = color('--nvr-tick');
    ctx.lineWidth = .6;
    for (let i = 0; i <= tickCount; i++) {
      const t = start + seconds * i / tickCount, px = x(t);
      ctx.beginPath();
      ctx.moveTo(px, 25);
      ctx.lineTo(px, 65);
      ctx.stroke();
      ctx.textAlign = i === 0 ? 'left' : i === tickCount ? 'right' : 'center';
      const midnight = fullDay && i === tickCount && seconds === 86400;
      ctx.fillText(midnight ? '24:00' : seconds < 900 ? time(t) : time(t).slice(0, 5), px, 17);
    }

    // Batch only the paint geometry. A fractional shared edge painted twice
    // blends the track into the recording, even when there is no time gap.
    let run = null;
    function paint({e, left, right}) {
      const w = right - left;
      ctx.fillStyle = color(e.deleted ? '--nvr-deleted' : e.continuous ? '--nvr-continuous' : '--nvr-record');
      ctx.globalAlpha = e.approx ? .64 : 1;
      ctx.fillRect(left, 32, w, 28);
      ctx.globalAlpha = 1;
      if (e.approx && w > 5) {
        ctx.save();
        ctx.beginPath();
        ctx.rect(left, 32, w, 28);
        ctx.clip();
        ctx.strokeStyle = '#ffffff55';
        for (let j = left - 28; j < left + w; j += 6) {
          ctx.beginPath();
          ctx.moveTo(j, 60);
          ctx.lineTo(j + 28, 32);
          ctx.stroke();
        }
        ctx.restore();
      }
    }
    const limit = Math.min(x(Math.min(end, now)), track + pad);
    for (const e of events) {
      if (e.end <= start || e.start >= end) continue;
      const left = x(Math.max(start, e.start)), edge = x(Math.min(end, e.end));
      const right = Math.min(limit, Math.max(left + minimumWidth(e), edge));
      if (right <= left) continue;
      const prev = run?.e;
      const gap = run ? (left - run.edge) * dpr : Infinity;
      if (prev && gap <= 0 && prev.continuous === e.continuous && prev.sequence &&
          prev.sequence === e.sequence && !prev.gapped && !e.gapped) {
        run.right = Math.max(run.right, right);
        run.edge = edge;
        run.e = e;
      } else if (prev && prev.url && prev.url === e.url && prev.identity === e.identity &&
                 prev.recording_id === e.recording_id && prev.approx === e.approx &&
                 !prev.deleted && !e.deleted && !prev.interrupted && !e.interrupted &&
                 !prev.outage && !e.outage && !e.continuous && gap >= 0 && gap < Math.min(dpr, 2)) {
        run.right = Math.max(run.right, right);
        run.edge = edge;
      } else {
        if (run) paint(run);
        run = {e, left, right, edge};
      }
    }
    if (run) paint(run);

    // Group subpixel detections into separated ticks. Keep the middle of
    // the recording bar clear, including at overlapping detections.
    for (const kind of ['motion', 'person']) {
      ctx.fillStyle = color('--nvr-' + kind);
      let lastTick = -Infinity;
      for (const [a, b, k] of detections) {
        if (k !== kind || b <= start || a >= end) continue;
        const left = x(Math.max(a, start)), right = x(Math.min(b, now, end));
        const y = kind === 'person' ? 54 : 32;
        if (right - left >= 1) ctx.fillRect(left, y, right - left, 6);
        else if (right > left && left - lastTick >= 4) {
          ctx.fillRect(Math.floor(left), y, 1.5, 6);
          lastTick = left;
        }
      }
    }
    ctx.save();
    ctx.strokeStyle = color('--accent');
    ctx.lineWidth = 1.5;
    ctx.setLineDash([4, 3]);
    for (const e of provisional) {
      const left = x(Math.max(start, e.start)), right = x(Math.min(end, now, e.end));
      if (right - left >= 2) ctx.strokeRect(left, 34, right - left, 24);
      else if (right > left) {
        ctx.beginPath();
        ctx.moveTo(right, 34);
        ctx.lineTo(right, 58);
        ctx.stroke();
      }
    }
    ctx.restore();
    if (cursor >= start && cursor <= end) {
      const px = x(cursor);
      ctx.strokeStyle = color('--nvr-marker');
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(px, 24);
      ctx.lineTo(px, 72);
      ctx.stroke();
      ctx.fillStyle = color('--nvr-marker');
      ctx.beginPath();
      ctx.moveTo(px - 5, 72);
      ctx.lineTo(px + 5, 72);
      ctx.lineTo(px, 79);
      ctx.fill();
    }
    if (ptzMarks.length) {
      ctx.fillStyle = '#168593';
      const half = Math.ceil(ctx.measureText('PTZ').width / 2) + 1;
      let lastCenter = -Infinity;
      for (const at of ptzMarks) {
        if (at < start || at > end) continue;
        // Keep the time anchor exact. Group labels by where the text fits.
        const px = x(at), left = px < half, right = px > width - half;
        const center = left ? px + half : right ? px - half : px;
        if (center - lastCenter < Math.max(28, 2 * half)) continue;
        ctx.textAlign = left ? 'left' : right ? 'right' : 'center';
        ctx.fillText('PTZ', px, 89);
        lastCenter = center;
      }
    }
    if (today && now >= start && now <= end) {
      ctx.fillStyle = '#20a878';
      ctx.fillRect(x(now), 26, 2, 5);
    }
    return true;
  }

  return {draw, fraction, timeAt, snapTime};
})();
