"""Separate live FIFO diagnostics from recorder failures."""
import logging
from subprocess import Popen

from akealens.live_source import RecorderFeed
from akealens.stream_diagnostics import Stream
from camera_context import CameraContext
from segment_clock import SegmentClock

log = logging.getLogger("akealens")


def classify_error(line: str) -> str:
    text = line.lower()
    if 'could not find tag for codec' in text or 'codec not currently supported in container' in text:
        return 'mux_codec'
    for phrase, category in (('timed out', 'timeout'), ('timeout', 'timeout'),
                             ('end of file', 'eof'), ('connection refused', 'refused'),
                             ('connection reset', 'reset'), ('unauthorized', 'auth'),
                             ('no space left', 'storage'), ('broken pipe', 'pipe'),
                             ('timestamps are unset', 'unset_pts'),
                             ('non-monoton', 'timestamps'), ('timestamp', 'timestamps'),
                             ('missed', 'packet_loss'), ('invalid data', 'invalid')):
        if phrase in text:
            return category
    return 'unknown'


def pump_stderr(ctx: CameraContext, proc: Popen[str], errors: dict[str, int] | None = None,
                diagnostics: Stream | None = None, clock: SegmentClock | None = None,
                warnings: bool = False, feed: RecorderFeed | None = None) -> None:
    assert proc.stderr is not None
    for line in proc.stderr:
        if feed and (any(tag in line for tag in ('[tee @', '[fifo @'))
                     or 'tcp://127.0.0.1:8554?' in line or feed.url() in line):
            feed.observe(line)
            continue
        if clock:
            clock.header(line)
            # level+info exposes the input origin. Discard informational lines
            # and never persist raw URLs, including the local receiver token.
            if not any(tag in line for tag in ('[error]', '[fatal]', '[panic]')) and not (
                    warnings and '[warning]' in line):
                continue
        category = classify_error(line)
        if errors is None:
            log.warning("ffmpeg: %s", ctx.scrub(line.rstrip()))
            continue
        errors[category] = errors.get(category, 0) + 1
        if errors[category] == 1:
            log.warning("ffmpeg: %s", category)
        if diagnostics and diagnostics.extended() and errors[category] & (errors[category]-1) == 0:
            diagnostics.evidence('warning', category, errors[category])
