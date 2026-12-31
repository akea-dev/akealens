# Recording policies, audio and recovery

[1.1.0 RC1 guides](README.md) · [Storage and retention](SMB.md) · [Find or export footage](ARCHIVE.md) · [Investigate missing video](TROUBLESHOOTING.md)

**Start with All motion** on a new camera. Once you can play back a walk past the camera, decide what to keep. Akealens uses the camera’s motion and person reports. It does no image recognition of its own.

Set the default in **Settings → General → Recording**. Check each exception under **Cameras → select a camera → Recording**. [Choose an audio format](#recording-audio) or [review what happens during a restart](#controlled-stops-and-recorder-changes).

| Goal | Site policy | Individual camera |
| --- | --- | --- |
| Save clips when the camera reports motion | All motion | Inherit the default |
| Save only motion associated with people | All motion | Select **People only** for a camera that sends both alerts |
| Record one camera continuously | Either event policy | Select Continuous recording (24/7) |
| Record every enabled camera continuously | Continuous recording (24/7) | Event policies and timings are suspended and kept for later |

**For a front door and a garden**, leave the site on **All motion**. Set the front door to **Continuous recording (24/7)** if you need to see what happened between alerts. Leave the garden on **All motion** or try **People only** if the camera reports people. With People only, a missed classification can mean a missing clip. Verify several expected events in [Live & Archive](ARCHIVE.md) before depending on it.

## How much will I see before and after an event?

With the defaults, motion reported at 14:03:00 and ending at 14:03:08 targets a clip from 14:02:50 to 14:03:33. Further motion can extend the event. Segment boundaries affect the exact cut. If recording has just started, earlier video may be unavailable.

**An event recorder still reads the camera stream while the scene is quiet.** It needs the rolling buffer to keep video before the trigger. Choose a lower recording quality if bandwidth is limited. Selecting SD in a live player only changes that viewer's picture.

Set **Pre-roll** (0–120 s before motion) and **Post-roll** (0–600 s after motion) independently. The defaults are 10 s and 25 s. Clear **System default** beside a duration to keep a fixed value, including zero or a number equal to today's default. Select it again to follow future changes. An active episode keeps its starting rule through post-roll and file rotation. Allow time for a longer buffer to fill.

On a [Managed Site](FEDERATION.md#managed-recording-defaults) in 1.1.0 RC1, check the defaults supplied by the manager as well as the camera's overrides. [1.0.0 Stable](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md#motion-recording) uses local defaults.

## Motion recording

**All motion** saves clips in response to motion reports. **People only** captures the same
motion and pre-roll while the camera classifies it. If the camera also reports a person,
Akealens keeps the available footage, including earlier parts and pre-roll.
For camera-triggered recording, People only requires the camera to send both motion and person notifications.

An authorized [Home Assistant trigger](HOME-ASSISTANT.md#example-automation) can also request a clip, for example when a door sensor opens. This can save footage without a person report and leaves the camera’s policy in place.

Existing `MOTION_EVENTS=IsMotion` and `MOTION_EVENTS=IsMotion,IsPeople` values
and equivalent saved settings map to All motion. `MOTION_EVENTS=IsPeople`
and equivalent saved settings map to People only.

### Which camera events count?

Akealens uses the camera's `CellMotionDetector/Motion` `IsMotion` or
`VideoSource/MotionAlarm` `State` notifications. It starts with the first
observed motion source. It can prefer IsMotion upon observing it while the
alternate source is inactive or reporting the same state in the same burst.
The selected source stays in use across idle periods and is rediscovered
after disconnect. Motion controls the start, post-roll and continuation.
Repeated confirmations refresh motion. A person transition within one second
before motion or up to one second into post-roll can qualify an episode.
An initialized or repeatedly active person state cannot qualify a new episode.
A camera that omits person-off notifications can consequently miss subsequent
classifications until it reports an inactive person state or reconnects.

### Staging limits for People only

Unqualified clips share the existing buffer and disk reserve. Per camera,
the rolling staging window is limited to 30 minutes or 512 MiB, with room
for the current segment and ring buffer. If the limit is exceeded, Akealens
reports the condition and older unqualified footage can age out. A late
qualification retains the footage still available, and Recording Integrity
checks the full expected episode for gaps. Qualified footage survives a
recorder restart through the existing motion journal. An interrupted episode
with no recorded qualification is discarded. Recorded policy snapshots and
the results of previous audit windows are preserved.

### If the camera stops sending events

**Motion state timeout** defaults to 300 seconds. ONVIF subscription renewal
remains independent at about 255 seconds. If synchronization is enabled and
motion is active without a confirmation, Akealens requests a snapshot after
half the configured motion timeout, capped at 30 seconds. At the minimum 30-second timeout this leaves
15 seconds for the response. At the default it avoids waiting minutes. Only one request is made for that
silence interval. Subscription and renewal can satisfy a nearby request.
A successful SOAP response acknowledges the request. Actual initialized
motion notifications are logged separately when observed, and a valid active
or inactive notification updates recording state. If the camera does not
respond, the configured motion timeout still applies.

In 1.1.0 RC1, **Callback capacity reached** in the application
log means the ONVIF listener refused work. It allows 24 simultaneous requests
and up to four per subscription. The listener requests space for up to
96 pending connections in the operating system to absorb short bursts.
A busy listener tries to return HTTP 503.
Some cameras may not retry, so a transition could be missing. Check for
repeated reconnects and compare recorder activity with the camera's own
events. The warning alone does not establish a gap in the video.

## Continuous recording

Under **Settings → General → Recording → Recording policy**, select **Continuous recording (24/7)** to record every enabled camera. Open the question mark beside the policy to see the estimated daily size and, when available, approximate local storage time. The deployment default is configurable with `MOTION_EVENTS=Continuous`. The factory setting remains **All motion**.

- A global 24/7 policy temporarily takes precedence over event mode and timing. The retained rule is shown. Quality and format remain editable. Returning to a global motion policy restores the individual settings. To mix policies, use a motion policy globally and choose 24/7 under **Cameras → select a camera → Recording** for each continuous camera.
- Pre-roll and post-roll are inactive during 24/7 recording. In motion modes each duration follows **System default** independently until you clear its checkbox. Changes apply between motion episodes, after any post-roll.
- The recorder saves the same stream without waiting for ONVIF notifications. The clip duration and closed video segment boundaries determine file rotation. The default target is two minutes. Finalized files use normal retention and SMB rules. Check available storage before enabling this mode. A 3 Mbit/s stream produces about 32.4 GB of video per day, plus audio, temporary working space and container overhead.

The expected daily size in decimal GB is approximately `average video bitrate in Mbit/s × 10.8`. Measure day and night separately. For example, two 3 Mbit/s streams need about 64.8 GB per day for video alone. Free space, the quota and [retention policy](SMB.md#retention) can shorten the history available.

The preview uses indexed local clips from the last seven days, up to 24 entries per camera with at least 60 seconds of usable samples. Otherwise it assumes 3 Mbit/s. Day and night rates may differ. The estimate uses current free space after reserve, capped by the shared archive limit and age policy. It excludes motion-only cameras, existing quota consumption, temporary writes and export space. Work and archive space can refer to the same disk. Network retention is unknown. The preview never triggers cleanup.

**Recording** estimates continuous growth in GiB per day. The combined figure includes the selected camera and other enabled continuous cameras. A recent archive sample may span earlier settings. Changing the proposed stream uses a 3 Mbit/s assumption until saved. Missing samples use the same assumption. These estimates do not predict how long NAS or local storage will retain footage and never change storage policy.

The first continuous part can be shorter when several cameras share the same rotation interval. Recording starts immediately. [Staggering file boundaries](RECORDER-LIFECYCLE.md#continuous-clip-timing) spreads some of the assembly work across time. Always check the archived timeline for actual coverage.

## Recording audio

| Option | Result on compatible streams | What to consider |
| --- | --- | --- |
| Compatible (default) | H.264 video with AAC audio in MP4 | Suitable for browser playback and downloads |
| Prefer original audio | H.264 video with camera G.711 A-law audio in MOV | Avoids encoding that audio while recording. May use more disk space and require conversion during playback |

These settings control the format saved by Akealens. Sound in the player, microphone talkback and [the camera's own recording option](TAPO-DEVICE.md#sound-alarms-and-detectors) are separate.

**Recording quality** selects the stream for buffering and future recordings. Open the camera under **Cameras**.

| Version | Where to save changes |
| --- | --- |
| [1.0.0 Stable](https://github.com/akea-dev/akealens/tree/v1.0.0) | Select the stream under **Connection**. Under **Recording**, save format separately from mode and event timing. |
| 1.1.0 RC1 | Choose quality during setup or change it later alongside format, mode and timing under **Recording**. |

Existing clips keep their original quality. Home Assistant uses the recording feed. The separate HD/SD selector belongs to the Akealens WebRTC player. Emergency HLS uses the other profile. When you change the stream on an active camera, confirm the pause for automatic verification. Recording resumes on success. If the check fails, review the connection settings and repeat the connection test. Recording stays paused until the test succeeds.

The **Recording** page saves these choices together. The server validates them before committing the change. Review a disruptive change once, even if you change both quality and format. The previous event keeps its timing until the event boundary. Unchanged effective settings do not restart a recorder. Select **System default** on each value you want to inherit. An explicit zero or a value equal to today’s default stays independent. **Use default mode and timing** leaves quality and format alone. Hiding timing by selecting 24/7 keeps the previously saved timing. When global 24/7 is active, Recording shows the saved rule and the pre-roll and post-roll values that apply when event recording resumes.

As an administrator, open **Settings → Advanced settings → Recording Engine → Recording format**. The default is **Compatible** (MP4 with AAC). Choose **Prefer original audio** to prefer direct copy where supported. The optional deployment default is `NATIVE_AUDIO=0`. Review the change before applying it. Recorders whose effective preference changes drain and restart, which can briefly interrupt coverage. Check the first finalized recording after a change.

New cameras inherit the system format. Choose an explicit format on a camera to keep it independent. Upgrades retain existing original-audio selections and the 24/7 switch leaves all audio choices intact.

### Verify the actual format

For original audio, a short probe on startup and reconnect checks for one H.264 video track, one mono 8 kHz G.711 A-law track and actual audio packets. It closes before the recorder connects. Unconfirmed or incompatible sources use the MP4 path for this connection. Akealens checks a closed segment at startup and periodically samples media headers for timed audio data. It does not decode every recording or measure audibility. Missing audio does not restart video. If the container rejects the codec or two sampled native segments have inconsistent audio, that recorder switches once to AAC. The saved preference remains in place and is retried when the camera worker starts again.

Open **Diagnostics → System Health** and expand a camera to see the sampled format, missing samples or a fallback reason. File View shows each file's extension. A format change may split an episode across files. Existing recordings remain in place.

During final assembly, 1.1.0 RC1 writes a global segment index (`global_sidx`) to **new native MOV files only**. This can reduce seeking delays at file boundaries. Existing recordings stay untouched. [Real-camera measurements across Federation](https://github.com/akea-dev/akealens/issues/238) are pending.

Use **MOV** to keep the original file. The MP4 download converts audio only. The browser tries direct HTTP playback when it can verify decoded audio. Otherwise it requests a compatible MP4. A player may pause at a file boundary or wait while audio is converted, especially on long clips or network storage. Akealens processes one conversion at a time at reduced priority. The temporary playback cache holds at most three files totalling 2 GiB and expires idle entries after five minutes on the next sweep. The playback conversion requires an input below 2 GiB, sufficient free space and completion within 180 seconds. Use the original download or a smaller range if a limit is reached. Archive permissions still apply.

Compare [Pi audio measurements](measurements/native-audio.md) before changing retention estimates. These measurements apply to the tested setup. Native audio can take more space, especially on low bitrate streams. Live playback uses [WebRTC with an HLS fallback](LIVE-STREAMING.md). Archive playback uses seekable HTTP responses.

## Clip rotation

A two-minute rotation target does not cut off a longer event. Akealens can save it in several files and play the parts as a sequence. Change this interval only if you need different file sizes or publishing intervals.

In **Settings → Advanced settings → Recording Engine**, choose the buffer segment length and **Recording clip rotation interval (seconds)** together. The segment can be 2–30 seconds. The interval must span at least five nominal segments, in whole multiples up to 1800 seconds. For example, changing the segment from 5 to 7 seconds makes a 60-second interval invalid. Select **Use 63 s** or enter another multiple before saving.

The interval is a target. With 5-second segments, 5 seconds of pre-roll and a 30-second interval, the first MP4 can run for roughly 35–40 seconds. Files rotate on closed segment boundaries. Event end and post-roll determine the last part.

See an earlier [rotation example](screenshots/clip-rotation.png) with six nominal segments.

The optional environment values are `BUFFER_SEGMENT_SECONDS` and `MAX_CLIP_SECONDS`. Omit the clip override to derive the smallest valid multiple at or above 120 seconds (126 for 7-second segments). Reset restores deployment defaults. An invalid explicit pair locks edits and logs a configuration error. Repair the deployment or the preserved settings file and restart. No database conversion or historic video rewrite is needed.

Changing only the rotation interval applies at the next part or new event. Changing segment length drains and restarts the recorder. The journal retains the previous pre-roll and nominal segment length for queued media. A restart can interrupt capture. Recovered active footage is marked interrupted and fresh motion starts a separate episode. ONVIF freshness and post-roll remain independent. During long motion or post-roll the recorder waits for a closed successor and assigns each crossing segment to its preceding file. Keyframes, the first pre-roll and the last post-roll affect actual file length.

[Timeline groups and downloads](ARCHIVE.md#playing-a-sequence) can span more than one file. [Time-range exports](ARCHIVE.md#recording-duration-and-export) have their own elapsed-time limit.

## Controlled stops and recorder changes

Before changing a stream or restarting the service, allow active recordings to finish if possible. After the change, play the last clip from before the interruption and the first new one. [Check a suspected gap](TROUBLESHOOTING.md#follow-a-missing-event) against the camera’s reports.

The supplied Compose service gives Akealens 60 seconds to stop. Keep this value in overrides and update tools. [Existing installations](../UPDATE.md) must recreate the service to adopt it. SIGTERM starts a shared 55-second budget. Idle workers finish promptly. Active workers keep accepting motion and post-roll for up to 30 seconds in parallel. A file rotation alone does not finish an episode. The remaining time lets FFmpeg close its upload and the controller protect the journal and selected segments before optional assembly. A subsequent start resumes pending work. Hung storage, SIGKILL and power loss can still lose open or volatile media.

A settings save records the desired values immediately. Changing the buffer segment length drains and restarts the affected recorder workers. Motion policy, pre-roll, post-roll and timeout changes apply between events. Synchronization and disk reserve changes do not require a worker restart. Repeated edits use the latest valid settings without extending the wait. Rotation alone applies at the next part. Changing the RAM switch affects new writes without restarting the recorder. Account and appearance changes leave recorders running. Camera connection or credential changes, disable and deletion skip the natural wait. A writer that takes too long retains its files until it exits. Refresh Settings for the pending or delayed notice and inspect camera and storage health if it persists.

ONVIF subscriptions belong to camera workers. A replacement subscribes again and accepts a confirmed active state, including an initialization notification. Some cameras only send changes. No motion is inferred across the gap. The observation and first completed segment can resume at different times. Keep the existing archive mount in place until all pending recordings have published. There is no live storage migration.

When enabled, [Recording Integrity](TROUBLESHOOTING.md#recording-integrity) checks expected footage independently using receipt times, qualification and post-roll. A planned stop can still leave Partial or Missing footage. History identifies planned shutdown or recorder reconfiguration when a measured gap overlaps the interruption. This is timing evidence and cannot exclude a simultaneous stream or storage fault. Monitoring interruptions appear separately. During recovery, a recent check can show Pending while publication or indexing finishes. A stale check, unverified index after ten minutes, or outstanding staging after an hour can show Unknown and retry. An unconfirmed handoff means persistence could not be established. A confirmed checkpoint can still have missing media. Unknown remains appropriate for insufficient evidence. Disabling monitoring leaves recording enabled and stops audit collection.

Earlier simulated examples show a [pending recorder change](screenshots/recorder-pending.png) and a [four-second gap during reconfiguration](screenshots/recorder-interruption.png).

## Recording buffer and recovery

The recorder allocates memory as it needs it. If it switches to disk, check the [capacity report](CAPACITY.md#memory-and-temporary-disk-use) for write load and archive delays. A disk fallback alone does not mean a recording failed.

**Version matters.** [1.0.0 Stable](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md#recording-buffer-and-recovery) uses a configurable RAM allowance (`RAM_BUFFER_MIB`, 250 MiB by default). The automatic allocation described below applies to **1.1.0 RC1**. [Read the upgrade notes](../UPDATE.md#recording-buffer-in-this-update) before changing versions.

**Settings → Advanced settings → Recording Engine** enables RAM buffering by default. Set `RAM_BUFFER_ENABLED=0` to use disk throughout. The recorder, Quick Test and Full Benchmark allocate on demand. There is no buffer size or test allowance to configure.

Linux usage is `1 − MemAvailable / MemTotal`. Akealens also checks usage against every visible finite cgroup memory limit, including ancestor limits and cgroup v2 `memory.high`. A write must fit in every scope. At 95% usage, or if a write would exceed 95%, the recorder switches to temporary disk storage. The same rule applies when starting on a busy host. Missing readings also cause fallback. After five monitored seconds below 90% in every scope, new segments can use RAM again. A sample at 90% or above interrupts recovery. A gap longer than two seconds restarts the observation period.

The service and capacity process share an admission lock. Live writers take priority. Each admitted chunk reaches RAM before the next sample, so existing buffers and concurrent writes are counted once. The private recording tmpfs at `/run/akealens-recording` can retain its existing size. Linux anonymous memory files extend it automatically when full or absent. No mount change or additional privilege is required. Both types of volatile storage may use swap. If memory allocation fails, the recorder copies the open segment prefix to disk and continues the same upload. It still checks the disk reserve. Expired data and safely persisted copies release their pages.

### Persistent work

The event journal records motion and its time window. Completed pre-roll and event segments are synced and atomically handed off on the persistent filesystem, including during long events and post-roll. The recorder assembles and validates closed footage for the archive worker to publish after journal acknowledgement. On restart the recorder reconciles interrupted handoffs and tries to recover unfinished events. Recoverable source segments remain available for retry, and repeated assembly failures are retained under `buffer/quarantine`. Incomplete disk writes are retained as `.incomplete` for inspection.

### Recovery after damage

Before committing a new MP4, the recorder compares the video sample count
in the output with the input sample tables. This check reads container
headers and cannot detect every damaged frame. If a closed segment has no
usable timing evidence, the recorder keeps hard links to the originals in
`buffer/quarantine` before assembling the verified segments. Later video
keeps its own time on the timeline and in exports. Check the storage log
for **Unverified MP4 sources preserved** and review the retained files
before any configured quarantine cleanup runs. A partially readable segment
may contain additional frames that need manual recovery.

A bad journal row no longer discards independent,
qualified work. Conflicting file or episode identities, ambiguous qualification
and unreadable JSON require manual inspection. The controller pins closed disk
segments and the damaged journal under that camera’s `buffer/quarantine`
before replacing the journal. The original journal is also accessible as
`motion-journal.corrupt-*.json`. These are hard links on the same filesystem.
Keep a separate backup. The recovery limit per camera is 32 sets, 4,096 files
per set and 2 GiB of logical payload in total. If that limit, a filesystem
failure or low space prevents protection, the controller reports an error
and retries without clearing the journal or pruning its sources. Check free
space promptly. A journal larger than the 4 MiB inspection limit also stays
in place for manual review. Preserve the stopped recording tree and matching keys before
reviewing or moving evidence. Configured quarantine retention applies to
completed sets. Never place unverified files directly in the archive.

An MP4 or MOV already renamed but still awaiting journal acknowledgement
is compared with its retained input tracks on replay. A playable prefix or
different payload is isolated and the recorder retries from available
segments. Actual camera gaps can remain. A pending index or unresolved
handoff alone cannot establish missing footage. Normal new assemblies
do not perform this extra comparison.

When several cameras finish together, an archive lock can briefly delay
publication. The recorder can reuse its original validation result for up to
30 seconds while waiting for the lock. Waiting never extends that interval.
The result is consumed once, after both publication locks are held. A restart,
expired result, changed file or changed metadata requires a fresh check.

A power cut can lose footage in the open segment, footage whose event has yet to be detected and files still waiting to sync. Physical durability depends on the drive and filesystem honouring flushes. Shorter segments reduce the normal handoff interval and increase filesystem work. Keyframes, delayed notifications and slow storage affect the interval. Keep the persistent disk reserve of at least 1 GiB above expected recording and archive needs. The reserve does not apply to tmpfs.

See the [recorder lifecycle](RECORDER-LIFECYCLE.md) for the order of handoff, journal acknowledgement and publication, and [field validation](VALIDATION.md#physical-raspberry-pi-and-camera-acceptance) for recovery checks.
