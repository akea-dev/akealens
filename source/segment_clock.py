"""FFmpeg segment-list observations. No credentials or raw log lines are retained."""
from datetime import datetime, timezone
import math
import re
import secrets


START = re.compile(r'\bDuration: [^,]+, start: (\d+(?:\.\d+)?), bitrate:')
ENTRY = re.compile(r'(\d{8}_\d{6}Z\.(?:mp4|mov)),(\d+(?:\.\d+)?),(\d+(?:\.\d+)?)')
MAX_RECORDS = 4096


class SegmentClock:
    """One origin per FFmpeg process. The CSV clock survives -reset_timestamps.

    The receive clock has an epoch in FFmpeg's input header. A camera RTP
    clock has only relative timing. Its session start is an estimate.
    """
    def __init__(self, spool, launched, native):
        self.spool = spool
        self.launched = launched
        self.mode = 'rtp' if native else 'receive'
        self.origin = launched if native else None
        self.previous = None
        self.session = secrets.token_hex(8)
        self.sequence = 0

    def header(self, line):
        if self.origin is None and (match := START.search(line)):
            origin = float(match[1])
            if abs(origin-self.launched) < 60:
                self.origin = origin

    def entry(self, line):
        self.sequence += 1
        match = ENTRY.fullmatch(line.strip())
        if not match or self.origin is None:
            return
        name, left, right = match.groups()
        start, end = self.origin+float(left), self.origin+float(right)
        try:
            stamp = datetime.strptime(name[:-4], '%Y%m%d_%H%M%SZ').replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            return
        if not 0 < end-start <= 120 or not math.isfinite(start) or abs(stamp-start) > 30:
            return
        if self.previous is not None and start <= self.previous:
            return
        self.previous = start
        with self.spool.lock:
            entries = self.spool.clocks
            if name in entries:
                # A same-second filename collision cannot be resolved by guessing.
                entries[name] = None
                return
            entries[name] = (start, end, self.mode, self.session, self.sequence)
            if len(entries) > MAX_RECORDS:
                entries.pop(next(iter(entries)))
