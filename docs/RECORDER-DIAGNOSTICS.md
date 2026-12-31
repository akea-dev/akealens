# Recorder diagnostics

[1.1.0 RC1 guides](README.md) · [Troubleshooting by symptom](TROUBLESHOOTING.md) · [Ping history](TROUBLESHOOTING.md#camera-ping-history) · [Recording Integrity](TROUBLESHOOTING.md#recording-integrity)

For a single missing clip, [follow the event from trigger to playback](TROUBLESHOOTING.md#follow-a-missing-event). Use the incident tools below when a fault repeats or you need to compare healthy and affected cameras. For a problem confined to the live player, collect a [browser report](LIVE-STREAMING.md#diagnostics).

The linked settings and log examples come from an earlier interface. Use the menu names in the instructions below.

## Which check do I need?

| Question | Start here | Limit |
| --- | --- | --- |
| Is the camera reachable? | **System Health → Cameras → Ping** | A reply confirms network reachability only. |
| Did the event reach the archive? | **Recording Integrity** | Enable the monitor in advance. Movement the recorder never hears about can go unnoticed. |
| Why does the recorder keep restarting? | **Recorder diagnostics** and [incident capture](#observe-for-48-hours) | Compare timestamps and a second camera. A coincidence alone cannot identify the cause. |
| Why did my phone stop showing live video? | [Live playback diagnostics](LIVE-STREAMING.md#diagnostics) | Check saved video separately. |

Start with the smallest check that answers your question. Keep reports private and record the site time zone when comparing incidents.

## Recorder lifecycle

[The camera loop](../source/akealens_recorder.py) checks the free-space reserve before each launch. It pauses for 30 seconds below or at the reserve. While FFmpeg runs, [the monitor](../source/recorder/monitor.py) checks storage and write progress every two seconds. FFmpeg has 60 seconds to start writing. Once writing starts, a 90-second stall triggers a restart. A growing file alone cannot confirm video. Video evidence comes from increasing frame counts or a recent completed segment with video samples.

[Process management](../source/recorder/process.py) owns the child and the optional live registration. It retires the feed, requests termination if necessary, allows ten seconds for exit, then kills and reaps an unresponsive child. The readers drain with bounded waits. Failures in optional incident reporting count as skipped observations.

[Retry policy](../source/recorder/recovery.py) applies to one camera worker. Short attempts double the delay from five seconds up to five minutes. Runs longer than five minutes reset it to five seconds. Endpoint checks can shorten the wait. A stop interrupts the wait. RTP timestamp fallback applies at the next launch. An isolated unset timestamp during a run with confirmed video does not trigger that fallback.

## Independent monitoring

**Diagnostics → Diagnostic settings** controls ping, Recording Integrity, recorder incidents and application logs. Ping defaults to enabled. Integrity and recorder diagnostics default to disabled. Basic health checks remain active. Integrity retains its existing database preference. Other saved overrides in `application-settings.json` take precedence over startup environment values. Save applies both categories together. Reset restores all Diagnostic settings to ENV defaults and turns Integrity off (its database default). Reducing log capacity immediately removes the oldest entries. Advanced reset leaves these choices alone.

Turning off **Recorder diagnostics** (`RECORDER_DIAGNOSTICS=0` if there is no saved override) hides reports, rejects new captures, drops queued and rolling evidence, and cancels Extended. Existing checkpoints remain subject to expiry. Unfinished reports stay partial. Re-enable to start a fresh Standard history. Disabling does not undo options already passed to FFmpeg. Recording, recovery, watchdog and separately enabled Integrity checks continue. A suspended incident worker wakes for hourly retention. Operational warnings remain available in application logs.

## Observe for 48 hours

1. Check **Diagnostics → Diagnostic settings → Camera ping monitoring**. A saved change takes precedence over `PING_HISTORY`. Remove an inherited `PING_HISTORY=0` at the next deployment or enable it here. The reset button below both categories also resets the other Diagnostic settings. Resetting Advanced does not affect monitoring. Turning off Recording Integrity leaves an unmonitored interval and preserves history. A reply only shows network reachability.
2. Enable **Recorder diagnostics** and, for coverage checks, **Recording integrity monitoring** in [Diagnostic settings](screenshots/diagnostic-tools.png). Save the settings. Under [Recorder diagnostics](screenshots/diagnostic-recorder.png), select the affected camera and a healthy comparison camera. Leave all boxes clear to include every camera. Choose 48 h and start. This does not interrupt recording, live view, or ONVIF. The extra measurements expire automatically or when the application restarts. Warning verbosity changes at the next natural FFmpeg launch. Stop the mode at any time.
3. Keep Recording Integrity enabled for segment timing and assembly checks. For a visible glitch, use **Capture diagnostic report** immediately. The panel follows collection automatically. It may include up to 120 seconds of history plus 60 seconds after the latest trigger or recovery. Completion requires a saved checkpoint. The Integrity link opens the same report panel. The panel shows the most recent 30 reports, including partial reports marked Partial.
4. Export the JSON locally before deleting reports. No images, audio, IPs, credentials, stream URLs or raw stderr are collected. The report still contains activity times and numeric camera identifiers. Treat it as private.

## Read the timeline

Extended can inspect the latest readable closed segment even when Integrity is off. This sample can miss a segment that moves or is replaced between checks. The clock and sequence come from the segment list when available. They do not identify original RTP packets. Standard mode adds no such inspection. The incident queue admits routine samples up to 3,584 rows, reserves room for transitions including the first progress and segment after a stall, and limits each camera to four of the last 256 slots. The JSON export includes per-camera admission losses and their time bounds for the current queue. A sustained storm can still exhaust a camera's allowance.

For continuous variable-rate footage the archive corrects a short last sample only when all earlier durations agree and the next numbered segment in the same FFmpeg run starts exactly on that cadence. Both the stream-copy manifest and archive coverage use the correction. Unknown anchors, reordered video, session changes and whole missing frames retain their original timing.

Times in the UI are local. Each JSON row gives monotonic seconds, UTC epoch seconds, camera-local launch number, event code and event-specific values. Compare elapsed times using the monotonic clock within one process. Reports can have overlapping prehistory. Do not add their counts together without deduplicating events.

| Event | Meaning |
| --- | --- |
| worker, clock, launch | Worker identity, requested timing source, and initial attempt, reconnect after video, or retry without confirmed video |
| progress, first_frame | Cumulative FFmpeg output frame count and delta, or verified_segment plus completion time when the build lacks native frame telemetry. Neither proves when a packet first reached the network interface. |
| sample | Last spool write and completed segment, latest ping status and observation time, subscription status and free bytes. Extended mode adds Linux CPU and available RAM, pressure and temperature where available, backlog and existing HLS playlist modification time if available. A playlist update is not proof of client decoding. |
| frame_stall, segment_stall | Age since observed progress or launch in seconds. These are diagnostic thresholds. The recorder allows 60 seconds for the first write and 90 seconds between writes thereafter. |
| exit | Process exit, return code, lifetime, classified error counts, last native frame count. Code zero can also mean end of input. |
| watchdog, disk_low, launch_failed, stop | Recorder-initiated stop, reserve reached, process launch error, or planned stop. The exit code after intentional termination does not identify the original fault. |
| backoff, port_probe, waited | Maximum delay, TCP probe result and actual wait. A reachable port does not establish that a camera accepts RTSP sessions. |
| first_segment, segment, write_latency | Segment completion, peak per-chunk write path time in seconds, bytes and RAM flag. |
| video, timing, hole, anchor | Segment sequence, filename time, duration, sample count and longest interval. Timing and hole measurements concern the media timeline. An anchor difference is an estimate from the segment name and duration. |
| assembled, assembly_mismatch | Selected vs published video sample counts. Matching counts do not rule out an upstream loss. |

Look for the first change before launch. A late segment with continuing frame progress points to a different investigation than a timeout with no frame progress. Compare other cameras and live evidence. The trigger records the first observed symptom. A cause may remain unknown.

## Bounds and privacy

The recorder queues measurements without waiting for disk. A separate consumer keeps up to 120 seconds of history (512 entries per camera, 64 cameras, 4096 pending measurements globally). A trigger checkpoints to recorder-incidents.sqlite3 in the data directory. Related triggers extend the incident through recovery and at least 60 seconds afterwards. A hard shutdown can leave a partial report. The history starts empty on process launch. Extended measurements are not retroactive.

Retention is seven days with a 16 MiB logical payload budget. SQLite pages and transient journals require additional space. Routine producers leave 512 of 4,096 queue positions for transitions. Long checkpoints summarize older counters and numeric sample fields by run in ten-second buckets, with minimum and maximum, then prioritize transitions and adjacent rows up to 1,024 rows. Under extreme pressure detail can still be lost. Check aggregated, truncated, critical_lost and failed_checkpoints, plus process-wide overflow and error counters. Disk reserve, queue or storage errors can prevent capture. The UI and export expose the error count. An ongoing failure can produce another checkpoint after deletion.

## Observation limits

Output FPS uses differences between reported FFmpeg counters and their actual monotonic spacing. After the first advance, unchanged counters contribute to measured elapsed time. The 1, 5 and 30 second windows end at the last observation and return null if it is older than the window. Check coverage, report age, unchanged counts and advance age before interpreting a rate. Null or absent fields indicate missing evidence. Run extrema use sampled rates. A verified segment alone supplies no frame counter.

Extended video details require Integrity and a readable closed fragmented MP4. Size includes the file container. Video byte totals and rates exclude audio. Peak uses non-overlapping one-second decode bins starting with the first video sample. The longest eight entries include duration in seconds, sample index, decode offset in seconds and distance from an explicitly identified sync sample where available. Up to 32 sync intervals are listed. Missing sample flags can hide sync points. These figures cannot measure network traffic.

Original RTP arrival, sequence and pre-replacement PTS/DTS remain unavailable in the production subprocess interface. A long displayed picture does not establish loss. Use the separate [RTSP timing lab](../tests/rtsp/VFR.md) for known source timing, omissions and delayed delivery. The application does not enable FFmpeg debug output or connect another stream.

## Clock selection and validation

By default the recorder uses reception time for compatibility with cameras with unreliable timestamps. For a camera with verified stable RTP timing, set `RECORDER_SOURCE_CLOCK=camera-2` (comma-separated internal camera identifiers) at a planned deployment. Remove the entry to restore reception time. Input video remains stream-copied. A source clock can limit the freeze and catch-up effect when TCP delivers a burst. Missing input cannot be reconstructed. Segment filenames still describe wall-clock boundaries, so compare media timing as well as Integrity estimates.

If FFmpeg reports timestamp errors or invalid startup data (a missing initial timestamp alone does not count once video is established), the worker falls back to reception time at its next natural retry. This is not a general detector of silent clock drift. Check synchronization, motion pre-roll and rotation before enabling it broadly.

For isolated loopback tests use the Linux test environment with FFmpeg, ffprobe and system Python with GStreamer RTSP support. Run the following commands separately with no other benchmark running.

```sh
python tests/rtsp/timing.py
python tests/rtsp/run.py normal --diagnostics
python tests/rtsp/run.py normal --extended
python tests/rtsp/run.py during --extended
python tests/rtsp/run.py rotate --extended
```

The timing fixture holds four seconds of TCP data, then separately drops 15 input frames. Only this fixture uses the GStreamer pipeline's running time for RTCP sender reports. A host wall-clock adjustment during a test could otherwise move the reference for both tracks. The receiver still uses the selected recorder clock. Leave the source clock disabled on a real camera until its timing has been validated, including audio and sender reports.

On a spare Pi compare normal runs with and without extended mode at equal load. Compare CPU seconds, peak RSS, output blocks, selected and published frames and publication latency. These process metrics exclude separate FFmpeg processes. Check that enabling the mode itself never launches another recorder.

## Live application logs

Open [Diagnostics → Live application logs](screenshots/diagnostic-logs.png). `LOG_MODE` selects Minimum (0, default, warnings and higher plus restart markers), Normal (1, also informational messages) or Debug (2, also supported technical events). Only fixed application labels and validated identifiers enter history. Docker output, URLs, exception text and subprocess arguments are excluded. Debug does not activate Extended.

`LOG_CAPACITY` accepts 1000, 2500, 5000 (default), 10000, 25000 or 50000. Shrinking removes oldest entries. While visible and running, the console requests updates every three seconds. Search filters the entire ring. Copy and Clear view affect the latest 1,000 displayed matches. TXT downloads include all retained or all matching entries at request time. Delete history removes all messages and the pending transfer, independently of recorder reports.

`LOG_KEEP` defaults to 1. After safe recorder shutdown the application attempts one atomic `application-v1.json` replacement in the persistent data directory within the remaining shutdown budget. Startup validates the file, removes it on import and applies current capacity. Set `LOG_KEEP=0` or disable preservation to remove stale data and skip transfer. Keep the volume private. An interrupted write can leave a private temporary file. Power loss, SIGKILL, crashes, permission errors, full storage or timeout can lose history. There is no periodic application log file or additional log database.

## Configuration during recording

Reserve changes apply at the next free-space check with a minimum of 1 GiB for recording. Exports keep their additional margin. Increasing the reserve beyond available space may pause recording. Pre-roll, post-roll, the person filter and timeout switch when the controller is idle between events. A longer pre-roll takes time to accumulate. ONVIF synchronization requests follow the new setting without replacing the subscription. Rotation applies at the next file. Changing segment duration restarts the recorders because FFmpeg fixes it at launch. Changing the effective [recording format](RECORDING.md#recording-audio) also restarts affected recorders. Camera connection changes can interrupt coverage. Check the [restart and recovery guide](RECORDING.md#controlled-stops-and-recorder-changes) before planning a change. WebRTC startup changes require a manual application restart.

## Recording Integrity alerts

An open clip can outlast the first integrity check, especially during continuous recording. Overlapping clips in the recorder journal or staging directory keep the check pending until publication. Only validated archive media establishes coverage. If checks stop refreshing or publication stalls for an hour, the result becomes unverified. Home Assistant uses the same loss verdicts as the recording overview.

The default overview highlights missing recordings, continuous coverage gaps of at least one second, and genuine verification failures. Separate smaller gaps never add up to a loss alert. A late frame, restart or uncertain join alone does not establish loss. Stream warnings stay in diagnostics. The archive establishes coverage from recorded evidence. It cannot prove which frames a camera originally generated.

Use **Acknowledge** for a single incident or **Acknowledge all in filter** for all pages in the selected time and camera scope. This shared admin action keeps recordings, verifier results and history. **All notifications** shows acknowledged events and their timestamps. A different loss interval, new event or changed verdict can raise an alert again. The server checks the reviewed set before accepting a bulk acknowledgement. Pending checks and live monitor faults cannot be dismissed as recording alerts. Acknowledgements expire with the 30-day history cleanup.

A change in frame spacing alone cannot identify a day/night switch. For example, a gap just over one second at dusk still warrants investigation. Compare it with an independently recorded transition on the camera. FFmpeg progress describes output and cannot recover original RTP sequence numbers.
