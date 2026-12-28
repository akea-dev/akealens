"""Values crossing the boundaries of a single recording attempt."""
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Literal, Protocol

VideoReport = Callable[[float | None], None]
Evidence = Callable[..., None]


class Report(Protocol):
    def __call__(self, state: Literal["waiting", "recording", "disk_low"],
                 modified: float | None = None) -> None: ...


class StopReason(Enum):
    EXIT = "process_exit"
    DISK_LOW = "disk_low"
    WATCHDOG = "watchdog"
    AUDIO_FALLBACK = "audio_fallback"
    STOP = "stop"


@dataclass(frozen=True)
class RecordingResult:
    reason: StopReason
    return_code: int
    duration: float
    video_detected: bool
    last_frame: int
    errors: Mapping[str, int]
    native_clock: bool
