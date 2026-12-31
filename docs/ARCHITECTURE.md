# Architecture and source map

[All guides](README.md) · [API and trust boundaries](API.md) · [Testing](VALIDATION.md) · [Change rules](../AGENTS.md)

This map describes the **1.1.0 development tree**. For 1.0.0 use the [tagged source](https://github.com/akea-dev/akealens/tree/v1.0.0/source) and the [stable recorder notes](RECORDER-RC1.md). The [camera network diagram](INSTALLATION.md#camera-connectivity) shows who opens each connection. The diagram below follows the **data** once those connections exist.

```mermaid
flowchart TB
    cam["Camera"] -->|RTSP video and audio| capture["FFmpeg capture"]
    cam -->|ONVIF notifications| receipt["Local receipt time"]
    receipt --> controller["Motion and rotation controller"]
    capture --> buffer["Rolling segments in RAM or on disk"]
    controller -->|Select and protect| work["Persistent segments and journal"]
    buffer --> work
    work --> assembly["Assemble and validate"]
    assembly --> archive["Publish and index"]
    archive --> local["Local archive"]
    local -->|Optional transfer| smb["SMB storage"]
    receipt --> monitor["Optional Recording Integrity"]
    archive -->|Saved timing evidence| monitor
    capture -->|Optional live copy| gateway["go2rtc"]
    cam -->|Other profile on demand| gateway
    gateway -->|WebRTC or shared HLS| viewer["Browser"]
    local -->|Playback or export| viewer
    smb -->|Playback via recorder| viewer
```

The viewer can leave without stopping capture. The diagram omits access checks and emergency HLS for readability. [Live paths](LIVE-STREAMING.md#streaming-and-recording) cover alternate streams, transport recovery and the separate talkback channel.

## Trace one event

If a clip is missing, first [follow the event in the interface](TROUBLESHOOTING.md#follow-a-missing-event). Use the steps below to match each observation to its owner in the source. For pre-roll, trace the media and the notification separately. A healthy stream can coexist with a missing notification.

1. [Startup](../source/akealens/__main__.py) builds the [Flask application](../source/akealens/app.py), starts background services and serves the UI with Waitress. The [supervisor](../source/akealens/supervisor.py) owns the lifetime of each enabled [camera worker](../source/camera_worker.py). A disabled camera keeps its archive and grants.
2. [FFmpeg capture](../source/akealens_recorder.py) receives the configured RTSP profile and writes short segments. The [buffer](../source/recording_buffer.py) retains recent media for pre-roll. [Memory admission](../source/recorder/memory.py) accounts for the recorder and optional capacity simulation. Disk pressure can still stop capture.
3. The [receipt clock](../source/event_receipt.py) places notifications on the local timeline. The [motion policy](../source/motion_policy.py) qualifies an episode. [Recording transitions](../source/recorder/transitions.py) apply its policy and split parts at closed boundaries. In continuous mode video does not depend on a motion notification.
4. The [controller](../source/akealens_motion.py) coordinates [pending clips](../source/recorder/pending.py) and the [journal](../source/recorder/journal.py). The [durable handoff](RECORDER-LIFECYCLE.md#durable-boundaries) protects source segments through acknowledgement. A completed assembly can still be waiting for publication.
5. The [timeline index](../source/timeline_index.py) and [recording metadata](../source/timeline_metadata.py) support the [browser timeline](../source/akealens/timeline.py). A playable file does not prove complete coverage. [Recording Integrity](../source/akealens/integrity.py) compares expected windows from received observations with saved timing evidence. See [clock uncertainty](TIMELINE-CLOCK.md).
6. [Local retention](../source/akealens/retention.py) and optional [SMB work](../source/akealens/nas.py) affect availability over time. [Configuration backups](BACKUPS.md#coverage-and-limitations) carry the catalog and keys, excluding the actual video.

### Historical recording times

[Runtime settings](../source/akealens/runtime_settings.py) retain the startup pre-roll
estimate for recordings without reliable timing metadata. The [timeline](../source/akealens/timeline.py)
and [archive actions](../source/akealens/recordings.py) share `legacy_pre_seconds`.
Changing a camera or system policy leaves old timestamps in place. The camera context
reads environment defaults only for missing recording fields. See the
[legacy recording tests](../tests/test_legacy_recording_settings.py) for both HTTP paths.

### Browser timeline

[timeline.js](../source/akealens/static/timeline.js) owns the viewport, playback, gestures,
navigation and accessible seek control. [activity.js](../source/akealens/static/activity.js)
filters detections. The caller passes the visible rows, recording intervals, markers, clock
and viewport to [timeline-paint.js](../source/akealens/static/timeline-paint.js).
It draws the canvas and converts pointer positions to times, including the hit area for
short recordings. The drawing buffer uses the integer layout width and pixel density.
Pointer coordinates retain fractional CSS pixels and the same eight-pixel margins.
Drawing and hit testing share the two-pixel minimum for event recordings.
Continuous recordings use their actual intervals. PTZ labels change alignment
at the edges while keeping the timestamp as the anchor.
The [Chromium tests](../tests/test_timeline_paint.py) load this script directly.

### Archive time and visible detections

[Archive time](../source/akealens/archive_time.py) maps civil days, clock readings
and existing metadata to intervals. Callers own file access. The [detection module](../source/akealens/archive_detections.py)
groups motion and people independently across pauses of up to 30 seconds.
Local and federated timelines use the same rule. Exports still use individual
[source spans](../source/coverage_map.py) so a group cannot fill a gap
in the media. Run `PYTHONPATH=source:tests python -S -m unittest test_archive_time test_archive_detections`
to check the calculations without Flask.

## Ownership across sites

```mermaid
flowchart LR
    browser["Browser"] <-->|Session and media| a["A · controller"]
    a <-->|Private HTTPS| b["B · recording site"]
    a <-->|WebRTC via UDP 8555| b
    b <-->|Local camera protocols| camera["Camera at B"]
    b --> storage["Archive at B"]
```

A uses the site identity **and** camera ID. A checks the viewer's session and role. B authenticates the pairing, checks its scope and runs permitted operations locally. A limited share exposes selected capabilities. A confirmed Managed Site also accepts administration and [selected defaults](FEDERATION.md#managed-recording-defaults). If the link fails, B continues with the last accepted settings. A can view footage without a direct route to the camera. Remote viewing and playback consume network capacity while in use.

## Diagnostics refresh

[System health](../source/akealens/static/diagnostics.js) and [capacity](../source/akealens/static/capacity.js)
use a [shared refresh loop](../source/akealens/static/status-refresh.js) on the
[checks page](../source/akealens/templates/setup_checks.html). Each visible panel
owns one bounded read at a time. Health updates every 30 seconds. Capacity
checks an active run every three seconds and reconciles a start or stop with
a read. Only a user submission can send a command. The profile page uses
the history controls independently. See [Chromium tests](../tests/test_status_refresh.py).

## Where to start in the code

Paths are relative to the repository root. Start with the named boundary, then follow the relevant test. Check the results for the exact revision under review.

| Area | Implementation | Focused check |
| --- | --- | --- |
| Configuration and migrations | [Settings](../source/akealens/runtime_settings.py) · [SQLite](../source/akealens/db.py) · [Installation keys](../source/akealens/startup.py) | [Factory defaults](../tests/test_factory_defaults.py) · [Schema](../tests/test_schema.py) |
| Web interface | [Templates](../source/akealens/templates) · [Browser code](../source/akealens/static) · [Translations](../source/akealens/locales) | [UI matrix](../tests/ui_matrix.py) · [Languages](../tests/test_i18n.py) |
| Camera setup | [Camera routes](../source/akealens/cameras.py) · [Creation](../source/akealens/camera_actions.py) · [Connection edits](../source/akealens/camera_connection.py) · [Recording options](../source/akealens/camera_recording.py) · [Credential profiles](../source/akealens/credential_profiles.py) | [Connection](../tests/test_camera_connection.py) · [Profiles](../tests/test_camera_profiles.py) · [Policy](../tests/test_camera_recording.py) |
| Event recording | [Controller](../source/akealens_motion.py) · [Recorder modules](../source/recorder) | [Transitions](../tests/test_recorder_transitions.py) · [Lifecycle](../tests/test_recording_lifecycle.py) |
| Playback and export | [Media](../source/akealens/media.py) · [File View](../source/akealens/file_view.py) · [Exports](../source/akealens/daily_export.py) | [File View](../tests/test_file_view.py) · [Downloads](../tests/test_media_downloads.py) |
| Live paths | [Source selection](../source/akealens/live_source.py) · [Gateway](../source/akealens/gateway.py) · [HLS](../source/akealens/live.py) | [Gateway](../tests/test_gateway.py) · [Live recovery](../tests/test_live_monitor.py) |
| ONVIF transport | [SOAP requests and response limits](../source/akealens/onvif_transport.py) · [Event notifications](../source/recorder/notifications.py) | [Socket and import checks](../tests/test_onvif_identity.py) · [Response limits](../tests/test_onvif_limits.py) |
| Camera movement and device settings | [PTZ commands](../source/akealens/ptz.py) · [PTZ controller](../source/akealens/ptz_control.py) · [Tapo worker](../source/akealens/tapo_camera_worker.py) | [PTZ](../tests/test_ptz_controls.py) · [Tapo controls](../tests/test_tapo_controls.py) |
| Access and integrations | [Roles](../source/akealens/roles.py) · [Permission groups](../source/akealens/permission_groups.py) · [API map](API.md) | [Groups](../tests/test_permission_groups.py) · [Federation](../tests/test_federation_modes.py) · [Home Assistant](../tests/test_home_assistant.py) |
| Managed sites | [Controller](../source/akealens/managed_controller.py) · [Camera site](../source/akealens/managed_edge.py) · [Defaults](../source/akealens/managed_defaults.py) | [Cameras](../tests/test_managed_cameras.py) · [Defaults](../tests/test_managed_defaults.py) |
| Storage and recovery | [SMB](../source/akealens/smb_io.py) · [Backups](../source/akealens/backup.py) · [Restore](../source/akealens/backup_restore.py) | [Backup runtime](../tests/test_backup_runtime.py) · [Archive lifecycle](../tests/test_archive_lifecycle.py) |
| Diagnostics and load | [Health](../source/akealens/health.py) · [Integrity](../source/akealens/integrity.py) · [Capacity worker](../source/akealens/capacity_worker.py) | [Coverage](../tests/test_recording_integrity.py) · [Capacity](../tests/test_capacity.py) |

### Sequence playback and downloads

[timeline-download.js](../source/akealens/static/timeline-download.js) indexes the ordered
parts supplied by the server. It excludes duplicate parts and subtracts repeated prefixes
from the elapsed time and total. [timeline.js](../source/akealens/static/timeline.js) owns
player state and passes the selection, groups and day to the download controls. Each
selection clears the previous links and handlers before offering an original, compatible
MP4 or a single episode or sequence export. [daily-export.js](../source/akealens/static/daily-export.js)
submits the request. The server owns the 30-second grouping rule and enforces permissions.
The [Chromium tests](../tests/test_timeline_paint.py) load the download module without a player.

### Resolving camera recording preferences

[Recording policy](../source/akealens/recording_policy.py) applies camera overrides to
one site snapshot. Inherited values follow future defaults. Explicit zero and disabled
audio remain valid choices. Site-wide continuous recording suspends the camera's motion
mode and timing overrides until event recording resumes. Its audio choice still applies.

[Camera recording edits](../source/akealens/camera_recording.py) use the same effective
audio change for confirmation and supervisor notification. The [camera snapshot reader](../source/akealens/cameras.py)
reuses unchanged snapshots so the controller can adopt motion settings at its existing
episode boundary. [Capacity profiles](../source/akealens/capacity.py) use zero pre-roll
and post-roll for continuous workloads and keep the preferred and observed audio formats
separate. See the [policy tests](../tests/test_recording_policy.py).

### Changing the camera editor

The local routes and the managed endpoint call the same actions on the
recording site. `camera_actions.create` returns the inserted ID.
`camera_connection.save` and `camera_recording.save` return a signed preview
or a saved result with the outcome of any connection check. The connection
action binds confirmation to the submitted fields, camera and credential
profiles. It rechecks access and the revision before writing, releases shared
locks before probing, then checks authority again before saving the result.

Keep [preview wording](../source/akealens/camera_review.py) and navigation
outside the actions. The managed endpoint translates warnings using the
editor's language and selects the fields for the reply and receipt explicitly.

Run `PYTHONPATH=source:tests python -m unittest test_camera_connection test_camera_profiles test_managed_cameras`
to exercise the actions directly and through Flask, paired sites and Chromium.
The paired fixture uses the same camera number on both sites. Set each site's
`state['probe']` to a synthetic probe before changing an active stream.

The [camera checks module](../source/akealens/camera_checks.py) runs the manual connection
test, reads PTZ capabilities and sets the local direction mapping. Both HTTP
adapters pass a fresh authorization callback. Network reads stay outside shared
database locks. A setup check records evidence without activation. A manual test
rechecks access before optional Home discovery and before saving. The controller
looks up a lost response by ticket and keeps unresolved tests pending without
replaying the command. See [receipt recovery](../tests/test_managed_test_receipt.py),
[manual tests](../tests/test_manual_camera_check.py) and [PTZ actions](../tests/test_camera_ptz_actions.py).

## Before changing a boundary

- Read [AGENTS.md](../AGENTS.md) and [CONTRIBUTING.md](../CONTRIBUTING.md). Verify the checked-out commit, target branch and corresponding [release line](BRANCHES.md). A test report from another revision is historical evidence.
- For state changes, review [persistent paths](INSTALLATION.md#persistent-paths), [supported upgrades](../UPDATE.md#supported-installations) and [backup coverage](BACKUPS.md#coverage-and-limitations). Test against an isolated copy with matching keys.
- For permission changes, exercise the browser and direct request paths, an already open session, a peer with fewer rights and a revoked grant. Home Assistant has independent scopes.
- For performance claims, compare the same workload and distinguish physical feeds, synthetic streams and browser emulation. Use the [validation guide](VALIDATION.md) and retain outstanding hardware checks.
