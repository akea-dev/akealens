# Recording policies, audio and recovery

[1.0.0 Stable guides](README.md) · [Storage and retention](SMB.md) · [Find or export footage](ARCHIVE.md) · [Investigate missing video](TROUBLESHOOTING.md)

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

To change the recording policy for a [shared camera](FEDERATION.md#access-and-playback), sign in at the site that records it.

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

## Continuous recording

Under **Settings → General → Recording → Recording policy**, select **Continuous recording (24/7)** to record every enabled camera. Open the question mark beside the policy to see the estimated daily size and, when available, approximate local storage time. The deployment default is configurable with `MOTION_EVENTS=Continuous`. The factory setting remains **All motion**.

- A global 24/7 policy temporarily takes precedence over event mode and timing. The camera’s mode and timing controls disappear while the global policy applies. Quality and audio format remain editable. Returning to a global motion policy restores the individual settings. To mix policies, use a motion policy globally and choose 24/7 under **Cameras → select a camera → Recording** for each continuous camera.
- Pre-roll and post-roll are inactive during 24/7 recording. In motion modes each duration follows **System default** independently until you clear its checkbox. Changes apply between motion episodes, after any post-roll.
- The recorder saves the same stream without waiting for ONVIF notifications. The clip duration and closed video segment boundaries determine file rotation. The default target is two minutes. Finalized files use normal retention and SMB rules. Check available storage before enabling this mode. A 3 Mbit/s stream produces about 32.4 GB of video per day, plus audio, temporary working space and container overhead.

The expected daily size in decimal GB is approximately `average video bitrate in Mbit/s × 10.8`. Measure day and night separately. For example, two 3 Mbit/s streams need about 64.8 GB per day for video alone. Free space, the quota and [retention policy](SMB.md#retention) can shorten the history available.

The preview uses indexed local clips from the last seven days, up to 24 entries per camera with at least 60 seconds of usable samples. Otherwise it assumes 3 Mbit/s. Day and night rates may differ. The estimate uses current free space after reserve, capped by the shared archive limit and age policy. It excludes motion-only cameras, existing quota consumption, temporary writes and export space. Work and archive space can refer to the same disk. Network retention is unknown. The preview never triggers cleanup.

[Use the timeline or Detections list](ARCHIVE.md#events-and-detections) to find a reported movement in a day of continuous video.

## Recording audio

| Option | Result on compatible streams | What to consider |
| --- | --- | --- |
| Compatible (default) | H.264 video with AAC audio in MP4 | Suitable for browser playback and downloads |
| Prefer original audio | H.264 video with camera G.711 A-law audio in MOV | Avoids encoding that audio while recording. May use more disk space and require conversion during playback |

These settings control the format saved by Akealens. Live audio and microphone talkback are separate.

**Recording quality** selects the stream for buffering and future recordings. Choose it during setup or under **Cameras → select a camera → Connection**. In **Recording**, save the format separately from the mode and event timing.

Existing clips keep their original quality. Home Assistant uses the recording feed. The separate HD/SD selector belongs to the Akealens WebRTC player. Emergency HLS uses the other profile. When you change the stream on an active camera, confirm the pause for automatic verification. Recording resumes on success. If the check fails, review the connection settings and repeat the connection test. Recording stays paused until the test succeeds.

As an administrator, open **Settings → Advanced settings → Recording Engine → Recording format**. The default is **Compatible** (MP4 with AAC). Choose **Prefer original audio** to prefer direct copy where supported. The optional deployment default is `NATIVE_AUDIO=0`. Review the change before applying it. Recorders whose effective preference changes drain and restart, which can briefly interrupt coverage. Check the first finalized recording after a change.

New cameras inherit the system format. Choose an explicit format on a camera to keep it independent. Upgrades retain existing original-audio selections and the 24/7 switch leaves all audio choices intact.

### Verify the actual format

For original audio, a short probe on startup and reconnect checks for one H.264 video track, one mono 8 kHz G.711 A-law track and actual audio packets. It closes before the recorder connects. Unconfirmed or incompatible sources use the MP4 path for this connection. Akealens checks a closed segment at startup and periodically samples media headers for timed audio data. It does not decode every recording or measure audibility. Missing audio does not restart video. If the container rejects the codec or two sampled native segments have inconsistent audio, that recorder switches once to AAC. The saved preference remains in place and is retried when the camera worker starts again.

Open **Diagnostics → System Health** and expand a camera to see the sampled format, missing samples or a fallback reason. File View shows each file's extension. A format change may split an episode across files. Existing recordings remain in place.

Use **MOV** to keep the original file. The MP4 download converts audio only. The browser tries direct HTTP playback when it can verify decoded audio. Otherwise it requests a compatible MP4. A player may pause at a file boundary or wait while audio is converted, especially on long clips or network storage. Akealens processes one conversion at a time at reduced priority. The temporary playback cache holds at most three files totalling 2 GiB and expires idle entries after five minutes on the next sweep. The playback conversion requires an input below 2 GiB, sufficient free space and completion within 180 seconds. Use the original download or a smaller range if a limit is reached. Archive permissions still apply.

Compare [Pi audio measurements](measurements/native-audio.md) before changing retention estimates. These measurements apply to the tested setup. Native audio can take more space, especially on low bitrate streams. Live playback uses [WebRTC with an HLS fallback](LIVE-STREAMING.md). Archive playback uses seekable HTTP responses.

## Clip rotation

A two-minute rotation target does not cut off a longer event. Akealens can save it in several files and play the parts as a sequence. Change this interval only if you need different file sizes or publishing intervals.

In **Settings → Advanced settings → Recording Engine**, choose the buffer segment length and **Recording clip rotation interval (seconds)** together. The segment can be 2–30 seconds. The interval must span at least five nominal segments, in whole multiples up to 1800 seconds. For example, changing the segment from 5 to 7 seconds makes a 60-second interval invalid. Select **Use 63 s** or enter another multiple before saving.

The interval is a target. With 5-second segments, 5 seconds of pre-roll and a 30-second interval, the first MP4 can run for roughly 35–40 seconds. Files rotate on closed segment boundaries. Event end and post-roll determine the last part.

See a [rotation example](screenshots/clip-rotation.png) with six nominal segments.

The optional environment values are `BUFFER_SEGMENT_SECONDS` and `MAX_CLIP_SECONDS`. Omit the clip override to derive the smallest valid multiple at or above 120 seconds (126 for 7-second segments). Reset restores deployment defaults. An invalid explicit pair locks edits and logs a configuration error. Repair the deployment or the preserved settings file and restart. No database conversion or historic video rewrite is needed.

Changing only the rotation interval applies at the next part or new event. Changing segment length drains and restarts the recorder. The journal retains the previous pre-roll and nominal segment length for queued media. A restart can interrupt capture. Recovered active footage is marked interrupted and fresh motion starts a separate episode. ONVIF freshness and post-roll remain independent. During long motion or post-roll the recorder waits for a closed successor and assigns each crossing segment to its preceding file. Keyframes, the first pre-roll and the last post-roll affect actual file length.

[Timeline groups and downloads](ARCHIVE.md#playing-a-sequence) can span more than one file. [Time-range exports](ARCHIVE.md#recording-duration-and-export) have their own elapsed-time limit.

## Controlled stops and recorder changes

Before changing a stream or restarting the service, allow active recordings to finish if possible. After the change, play the last clip from before the interruption and the first new one. [Check a suspected gap](TROUBLESHOOTING.md#follow-a-missing-event) against the camera’s reports.

The supplied Compose service gives Akealens 60 seconds to stop. Keep this value in overrides and update tools. [Existing installations](../UPDATE.md) must recreate the service to adopt it. SIGTERM starts a shared 55-second budget. Idle workers finish promptly. Active workers keep accepting motion and post-roll for up to 30 seconds in parallel. A file rotation alone does not finish an episode. The remaining time lets FFmpeg close its upload and the controller protect the journal and selected segments before optional assembly. A subsequent start resumes pending work. Hung storage, SIGKILL and power loss can still lose open or volatile media.

A settings save records the desired values immediately. Changing the buffer segment length drains and restarts the affected recorder workers. Motion policy, pre-roll, post-roll and timeout changes apply between events. Synchronization and disk reserve changes do not require a worker restart. Repeated edits use the latest valid settings without extending the wait. Rotation alone applies at the next part. RAM mode and capacity affect new allocations through the shared budget. Account and appearance changes leave recorders running. Camera connection or credential changes, disable and deletion skip the natural wait. A writer that takes too long retains its files until it exits. Refresh Settings for the pending or delayed notice and inspect camera and storage health if it persists.

ONVIF subscriptions belong to camera workers. A replacement subscribes again and accepts a confirmed active state, including an initialization notification. Some cameras only send changes. No motion is inferred across the gap. The observation and first completed segment can resume at different times. Keep the existing archive mount in place until all pending recordings have published. There is no live storage migration.

When enabled, [Recording Integrity](TROUBLESHOOTING.md#recording-integrity) checks expected footage independently using receipt times, qualification and post-roll. A planned stop can still leave Partial or Missing footage. History identifies planned shutdown or recorder reconfiguration when a measured gap overlaps the interruption. This is timing evidence and cannot exclude a simultaneous stream or storage fault. Monitoring interruptions appear separately. During recovery, a recent check can show Pending while publication or indexing finishes. A stale check, unverified index after ten minutes, or outstanding staging after an hour can show Unknown and retry. An unconfirmed handoff means persistence could not be established. A confirmed checkpoint can still have missing media. Unknown remains appropriate for insufficient evidence. Disabling monitoring leaves recording enabled and stops audit collection.

Earlier simulated examples show a [pending recorder change](screenshots/recorder-pending.png) and a [four-second gap during reconfiguration](screenshots/recorder-interruption.png).

## Recording buffer and recovery

With the default configuration, cameras share a 250 MiB RAM buffer. If the buffer fills up, new video can go to disk. RAM buffering can reduce writes during quiet periods. The archive and recovery still need persistent storage. [Check the buffer under load](CAPACITY.md#memory-and-temporary-disk-use) before increasing it.

### RAM and disk use

The Compose example mounts a dedicated, mode-0700 tmpfs at `/run/akealens-recording`. **Settings → Advanced settings → Recording Engine** enables the RAM buffer by default with a shared 250 MiB logical ceiling. Set `RAM_BUFFER_ENABLED` and `RAM_BUFFER_MIB` (16–4096) for deployment defaults. An application override can change the budget without restarting the RTSP stream. Docker/Linux sets the mount limit when no size is specified. It is commonly half the memory visible to the Linux kernel, including the Docker VM where applicable. This is a filesystem ceiling, allocated on demand, and is separate from the container memory limit. The effective buffer uses the actual mount capacity and Linux/cgroup headroom. tmpfs may use swap, which can still write to an SD card. At two simultaneous 3 Mbit/s streams, 100 MiB holds about 140 seconds per camera before filesystem overhead and reserves. Use **Diagnostics** to see actual usage and fallback. The benchmark shares the configured buffer budget with production and allocates on demand while maintaining at least 10% available memory for each visible Linux and finite cgroup limit. An absolute safety floor and room for production can apply first. Disk fallback counts track changes in mode or reason. Several segments may use disk during one fallback.

The recorder stores idle segments in tmpfs when available, then prunes expired footage. An unavailable mount, disabled setting, memory pressure or a full shared budget routes new data to the persistent buffer. The recorder can spill an open segment to disk while FFmpeg continues to stream-copy video. tmpfs may use Linux swap. The example requires no new capabilities. For custom Compose files, add the recording tmpfs alongside the existing mounts and recreate the container once. Existing Compose deployments without it use disk buffering.

The Timeline shows provisional recording ranges, including during live viewing. The next successful refresh shows accepted recording activity. The dashed range indicates intended recording time. Playback, downloads, and archive actions become available when a clip is validated and indexed. The archive worker wakes after the event journal durably acknowledges the assembled clip. Storage retries and restart reconciliation still run in the background.

### Persistent work

The event journal records motion and its time window. Completed pre-roll and event segments are synced and atomically handed off on the persistent filesystem, including during long events and post-roll. The recorder assembles and checks clips. The archive worker publishes them after journal acknowledgement. On restart the recorder reconciles interrupted handoffs and tries to recover unfinished events. Recoverable source segments remain available for retry, and repeated assembly failures are retained under `buffer/quarantine`. Incomplete disk writes are retained as `.incomplete` for inspection.

### Recovery after damage

Keep the stopped data directory, archive and matching keys together. Protect the original files before examining any pending or quarantined work. A configuration backup excludes those files. Review [camera and storage health](TROUBLESHOOTING.md#camera-diagnostics-and-recording-recovery) and [rehearse recovery on an isolated copy](../UPDATE.md#independent-restore-check).

A power cut can lose footage in the open segment, footage whose event has yet to be detected and files still waiting to sync. Physical durability depends on the drive and filesystem honouring flushes. Shorter segments reduce the normal handoff interval and increase filesystem work. Keyframes, delayed notifications and slow storage affect the interval. Keep the persistent disk reserve of at least 1 GiB above expected recording and archive needs. The reserve does not apply to tmpfs.
