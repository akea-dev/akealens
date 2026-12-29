"""Camera settings shared by local recording and live playback."""
from akealens.runtime_settings import FACTORY
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from camera_recovery import Recovery
    from recorder.rotation import RotationSchedule
    from recording_buffer import SegmentSpool
from urllib.parse import quote

from durable_files import ensure_dir

BASE = Path(__file__).resolve().parent


def bracketed(host):
    """An IPv6 literal needs square brackets inside a URL."""
    return f"[{host}]" if ":" in host else host


@dataclass(frozen=True)
class CameraContext:
    name: str
    host: str
    port: int = 554
    user: str = ""
    password: str = ""
    stream: str = "stream1"
    # ONVIF can sit behind a different host/port than RTSP (e.g. a second port forward); "" means host
    onvif_host: str = ""
    onvif_port: int = 2020
    data_dir: Path = Path(".")
    pre: int = FACTORY['motion_pre_seconds']
    post: int = FACTORY['motion_post_seconds']
    segment: int = FACTORY['buffer_segment_seconds']
    # Legacy setting values. IsPeople alone selects people-only retention.
    motion_events: frozenset = frozenset({"ismotion", "ispeople"})
    motion_state_timeout: int = FACTORY['motion_state_timeout']
    motion_sync_enabled: bool = FACTORY['motion_sync_enabled']
    motion_watchdog: Optional[object] = None
    motion_ingress: Optional[object] = None  # Serialize ONVIF receipt with controller idle ticks.
    disk_min_free_gb: Optional[float] = None
    live_video_copy: Optional[bool] = None
    recorder_copy: bool = False
    playlist_prefix: str = "Tapo"
    record_name: str = "recordings"
    buffer_name: str = "buffer"
    events_name: str = "events"
    # local archive for this camera
    storage: Optional[object] = None
    archive_lock: Optional[object] = None
    index_recording: Optional[object] = None
    segment_spool: Optional["SegmentSpool"] = None
    segment_url: Optional[str] = None
    audit_detection: Optional[object] = None
    recording_activity: Optional[object] = None
    recording_published: Optional[object] = None

    rotation_settings: Optional[object] = None
    rotation_default: int | None = None
    recovery: Optional["Recovery"] = None
    drain: Optional[object] = None

    # Shared with the evidence callback. Publish one immutable policy at idle.
    policy_slot: Optional[list] = None
    native_audio: bool = False
    finalization_dir: str | None = None
    rotation_schedule: Optional["RotationSchedule"] = None

    @property
    def continuous(self):
        return self.motion_events == {'continuous'}

    def with_motion_settings(self, values):
        if values['buffer_segment_seconds'] != self.segment:
            return self
        return replace(self, pre=values['motion_pre_seconds'], post=values['motion_post_seconds'],
                       motion_events=frozenset([values['motion_events'].lower()]),
                       motion_state_timeout=values['motion_state_timeout'])

    def option(self, key, default):
        return self.rotation_settings().get(key, default) if self.rotation_settings else default

    def reserve_bytes(self, default=FACTORY['disk_min_free_gb']):
        return max(1, self.option('disk_min_free_gb', self.disk_min_free_gb
                                 if self.disk_min_free_gb is not None else default)) * 1024**3

    def clip_duration(self):
        if self.rotation_settings:
            values = self.rotation_settings()
            if values['buffer_segment_seconds'] == self.segment:
                return values['max_clip_seconds']
        from akealens.runtime_settings import rotation
        return self.rotation_default or rotation(self.segment)

    def credentials(self):
        return f"{quote(self.user, safe='')}:{quote(self.password, safe='')}"

    def rtsp_url(self):
        return f"rtsp://{self.credentials()}@{bracketed(self.host)}:{self.port}/{self.stream}"

    def scrub(self, text):
        """ffmpeg and ffprobe echo the full rtsp:// URL in their errors: never log the password."""
        text = text.replace(self.credentials(), "***")
        if self.segment_spool:
            text = text.replace(self.segment_spool.token, "***")
        return text

    @property
    def onvif_address(self):
        return self.onvif_host or self.host

    @property
    def onvif_netloc(self):
        return f"{bracketed(self.onvif_address)}:{self.onvif_port}"

    @property
    def record_dir(self):
        return self.data_dir / self.record_name

    @property
    def buffer_dir(self):
        return self.data_dir / self.buffer_name

    @property
    def events_dir(self):
        return self.data_dir / self.events_name

    def ensure_dirs(self):
        for path in (self.data_dir, self.record_dir, self.buffer_dir, self.events_dir):
            ensure_dir(path)

