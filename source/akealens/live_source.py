"""Physical profile selection and private, per-run recorder copy registration."""
from dataclasses import dataclass, field, replace
from itertools import count
from threading import Lock

PROFILES = {'HD': 'stream1', 'SD': 'stream2'}
_lock = Lock()
_active = {}
_runs = count(1)
# Empty go2rtc publish targets are private and consume no camera connection.
# Bind each to one camera/profile for the lifetime of this process. A stale
# viewer must never receive another camera after deletion or reconfiguration.
PUBLISH_SLOTS = 128
_slots = {}


def camera_source(ctx, profile):
    return replace(ctx, stream=PROFILES[profile])


def emergency_profile(ctx):
    return 'HD' if ctx.stream == PROFILES['SD'] else 'SD'


@dataclass(frozen=True)
class RecorderFeed:
    slot: int
    generation: int = field(default_factory=lambda: next(_runs))
    warnings: dict = field(default_factory=dict, compare=False)

    @classmethod
    def reserve(cls, ctx):
        with _lock:
            key = (ctx.name, ctx.host, ctx.port, ctx.stream)
            if key not in _slots:
                if len(_slots) >= PUBLISH_SLOTS:
                    raise OSError('no free private publish slot')
                _slots[key] = len(_slots)
            return cls(_slots[key])

    def __post_init__(self):
        if type(self.slot) is not int or not 0 <= self.slot < PUBLISH_SLOTS:
            raise ValueError('invalid publish slot')

    def output(self):
        # No extra encoder. The FIFO owns RTSP negotiation, backpressure and
        # reconnects. The null slave keeps tee viable if the writer fails.
        # Some RTSP senders do not mark AAC packets as keyframes. Waiting for
        # such a flag can starve audio and fill both interleaving buffers.
        return ['-map','0:v:0','-map','0:a:0?', '-c','copy','-copyinkf:a',
                '-max_interleave_delta','100000',
                # Guard the RTSP muxer against non-H.264 packet types (including
                # wrapped raw frames). Only the optional slave can fail this check.
                '-f','tee', '[f=null]null|[f=fifo:onfail=ignore:bsfs/v=h264_mp4toannexb:fifo_format=rtsp:'
                r'format_opts=rtsp_transport=tcp\:max_interleave_delta=100000:'
                'queue_size=128:drop_pkts_on_overflow=1:'
                'restart_with_keyframe=1:attempt_recovery=1:recover_any_error=1:'
                'recovery_wait_time=1]' + self.url()]

    def url(self):
        return f'rtsp://127.0.0.1:8554/recorder_{self.slot}'

    def source(self):
        return self.url() + '#backchannel=0'

    def observe(self, line):
        # Counts are log observations, never an estimate of dropped frames.
        if 'queue full' in line.lower():
            key = 'queue_warnings'
        elif 'tcp://127.0.0.1:8554?' in line:
            key = 'connect_errors'
        elif 'Slave muxer #1 failed' in line:
            key = 'writer_errors'
        else:
            return
        self.warnings[key] = min(2**31-1, self.warnings.get(key,0)+1)

    def publish(self, ctx):
        with _lock:
            _active[ctx.name] = (ctx.rtsp_url(), self)

    def retire(self, ctx):
        with _lock:
            if _active.get(ctx.name, (None,None))[1] is self:
                del _active[ctx.name]


def diagnostics(name):
    with _lock:
        url, feed = _active.get(name, (None,None))
    if not feed:
        return {}
    return dict(copy_generation=feed.generation, copy_profile='HD' if url.endswith('/stream1') else 'SD',
                queue_warnings=feed.warnings.get('queue_warnings',0),
                connect_errors=feed.warnings.get('connect_errors',0),
                writer_errors=feed.warnings.get('writer_errors',0))


def resolve(ctx, profile):
    url = camera_source(ctx, profile).rtsp_url()
    with _lock:
        recorded, feed = _active.get(ctx.name, (None,None))
    if recorded == url and ctx.stream == PROFILES[profile] and not feed.warnings.get('writer_errors'):
        return feed.source()
    return url + '#backchannel=0'
