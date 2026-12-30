# Recording lab procedures

[Validation overview](VALIDATION.md) · [Test dependencies](../CONTRIBUTING.md#run-tests) · [Recorder lifecycle](RECORDER-LIFECYCLE.md) · [Physical checks](VALIDATION.md#physical-raspberry-pi-and-camera-acceptance)

Perform these tests on an isolated Linux host with disposable data. Use the checked-out revision's test environment and run commands at the repository root. Capture commit, OS, FFmpeg, browser, clock policy and any resource limits. Real camera and long-duration tests require separate [field evidence](VALIDATION.md#field-validation-record).

| Exercise | What it can establish |
| --- | --- |
| [Loopback RTSP](#opt-in-rtsp-recording-lab) and [paired recording](#file-view-and-paired-diagnostics) | Reconnection, rotation and queue behavior with known input |
| [Episodes and range exports](#episode-and-range-validation) | Selected media, time boundaries, format compatibility and playback |
| [Controlled stop](#controlled-stop-and-recorder-changes), [backlog](#recorder-backlog) and [export admission](#export-admission-during-recording) | Capture and handoff under contention or interruption |
| [Capacity](#adaptive-camera-capacity) and [dynamic buffering](#dynamic-recording-buffer-checks) | Host telemetry, safeguards, spill and recovery |
| [Integrity](#continuous-diagnostics) | Expected coverage, observed media timing and limits of the evidence |

## Opt-in RTSP recording lab

On Ubuntu 24.04 install the normal test dependencies, FFmpeg, python3-gi,
python3-gst-1.0, gir1.2-gst-rtsp-server-1.0, gstreamer1.0-plugins-good
and gstreamer1.0-plugins-ugly. Run from the checkout using the project
virtual environment. Only the GStreamer helper uses /usr/bin/python3.

```sh
for case_name in normal between during rotate; do
    timeout 160 python tests/rtsp/run.py "$case_name" || exit 1
done
```

The helper listens on loopback with an ephemeral port (override with
--port). A shared 32 MiB allowance in /dev/shm and a temporary archive
keep this separate from deployed data. The four cases check publication,
reconnect between events, a gap during motion and sequenced clip rotation.
The last JSON line reports clip count, completed segments and gap lengths
in seconds. A nonzero exit indicates failure, including a missing dependency.
The decode check requires increasing video packet DTS in the stored file.
It preserves variable cadence on a 90 kHz video time base at the null sink
so that rounding to the nominal frame rate cannot merge nearby timestamps.
Motion enters the worker queue directly. Real ONVIF delivery needs separate
field validation. Never infer Pi capacity or a recovery deadline from this run.

For the separate [variable-frame-rate workflow](../.github/workflows/vfr-lab.yml), use the [VFR lab instructions](../tests/rtsp/VFR.md). The lab compares camera timing and transport delay with controlled inputs. The workflow runs for selected code paths or manual dispatch. A documentation-only PR may have no RTSP result.

## File View and paired diagnostics

Open File View from Activity to filter on the archive clock and current camera.
Dates without times include the whole day. Explicit times are half-open,
with the earlier start and later end on a repeated hour. Nonexistent local
times fail closed. Overlap includes the entire clip. Use Recent for pending,
unindexed or legacy files, retaining the previous ten-day read-only browser.
See [desktop](screenshots/files-1180.png) and [mobile](screenshots/files-390.png).

Index hints are copied in chunks of 512 into a private temporary SQLite
database per session (40 rows per page, 150,000 matches, 12 snapshots per
process, ten minutes). Opening another list, expiry, changed permissions or
process restart can require a refresh. Sorting and paging keep identities.
Select all matches only affects that snapshot. A confirmation includes whole
episode parts within it. Incomplete sets, changed identities or missing
evidence cannot expand the selection. One request handles up to 16 singles
or stops after a multi-part episode (256-part ceiling). Refresh and review
skips before retrying. Admins should check the hidden filter after a failed
purge. A purge is not a transaction across filesystem operations.
Production uses one application process. Separate processes cannot share a
snapshot and requests against the wrong process fail closed.

Run the following from the repository root with the RTSP and Chromium
prerequisites above. Use an isolated Linux development host with /dev/shm.

```sh
PYTHONPATH=source:tests python -m unittest test_file_view test_recording_deletion
timeout 160 python tests/rtsp/pair.py
```

The paired exercise enables integrity monitoring on a disposable database,
starts two local RTSP cameras, induces SQLite contention,
saturates the optional observation queues, forces RAM fallback and runs a
separate growing-episode Chromium fixture at 1× and 8× during rotation.
It checks a pending retry while locked, exactly one start and one stop
receipt per camera after recovery, durable stop and decode. Inspect printed segment
intervals and gaps separately. A passing process alone cannot certify continuity.
A media request close to a diagnostic observation may be a download or
prefetch. Neither its timing nor the separate browser fixture proves playback
caused an anomaly.

## Episode and range validation

Run these from the repository root with the regression dependencies and FFmpeg installed. The real playback check needs Chromium with H.264/AAC decoding. Set `CHROMIUM_EXECUTABLE` to the browser executable if needed.

```sh
python tests/episode_browser.py
PYTHONPATH=source:tests python -m unittest test_export_index test_recording_deletion test_assembly_capacity
```

Exercise a growing multi-part event at 1× and 8×. Check a seek across a boundary and the last part after publication. Compare requested and included source times, packet order, audio, download authorization and action scope when a range crosses a keyframe or an actual gap. See [previous comparisons and limits](measurements/validation-history.md#episode-and-range-validation).

- Repeat on Raspberry Pi 4 ARM64 with actual Tapo audio, variable GOPs, power loss, reconnects, RAM pressure and disk fallback. Measure physical writes and the oldest pending part under concurrent export.
- Verify Safari/iOS and real speakers. Frame counts and increasing audio timestamps do not establish sample-perfect AAC continuity. Browser fallback, an explicit seek, a format change or a real recording gap can interrupt playback.
- Segment filenames give whole-second UTC anchors. Sample timing refines duration within each segment. Independent subsecond UTC at the camera cannot be reconstructed from this input. Legacy clips may lack overlap evidence. Do not use this export as a frame-exact forensic time source.

## Controlled stop and recorder changes

Run `python -m unittest discover -s tests -p 'test_controlled_stop.py'` and the corresponding `test_recording_integrity.py` suite. These use accelerated deadlines, real worker threads, an injected producer, temporary storage, generated fragmented video and independent detection fixtures. Test both the migration from the previous database and a fresh database. The production Compose grace period is 60 seconds.

On a disposable Pi installation, repeat with real Tapo motion, long GOPs and audio. Save multiple segment and policy changes during motion, post-roll and rotation. Check unaffected cameras, confirmed active notifications after resubscription, pending and delayed indicators, a single replacement and no duplicate parts. Exercise simultaneous live view, playback and range export. Compare cgroup CPU, peak memory and device I/O with identical input. Check for orphan FFmpeg processes after repeated SIGTERM. Use separate sacrificial data for full, slow or disconnected disks, SIGKILL during upload/assembly and power loss. Verify the journal, protected pre-roll, archive identity, index recovery, actual gaps and independent verdicts after restart. Repeat with RAM disabled, exhausted and enabled. Never run destructive checks on a working archive.

See [earlier shutdown observations](measurements/validation-history.md#controlled-stop-and-recorder-changes) and the [current durable boundaries](RECORDER-LIFECYCLE.md#durable-boundaries).

## Recorder backlog

Compare two source trees on the same Linux host with the same Python environment.
Run the candidate's [controller benchmark](../tests/benchmark_segment_selection.py)
against each tree, changing only `PYTHONPATH`.

```sh
PYTHONPATH=/path/to/baseline/source python tests/benchmark_segment_selection.py
PYTHONPATH=source python tests/benchmark_segment_selection.py
```

The benchmark replays pending clips during a retry delay. It checks the journal,
disk files and persistence counts after each run. Each row reports the median
of seven runs after warmup, with 100 controller ticks per run and a process-wide
peak RSS. Logical writes include the journal. Placeholder files and a fixed clock
isolate selection and persistence costs. Use the RTSP lab and actual cameras to
assess recording continuity, publication delay and sustainable load.

Clip selection relies on one oldest-first snapshot per protection pass.
Each pending clip can locate its interval without scanning unrelated segments.
Do not reuse the snapshot across passes. Late uploads, migration from RAM to
disk and replaced files must remain visible. Keep pruning, durable-file checks
and acknowledgement in the controller and spool so a selection cannot authorize
source deletion on its own.

## Export admission during recording

Day and range exports enter the existing preparation phase immediately.
Before reading the first clip, the background job gives in-process clip
assemblies up to ten seconds to finish. Idle exports proceed immediately.
The wait counts against the original timeout, checks for cancellation at
least every 200 ms while waiting and runs once per job. No camera, archive
or conversion lock is held by the waiting worker. New recordings can still
start at any time. The application and the isolated capacity process each
prioritize their own recorder threads. Their existing cross-process assembly
slot limit is unchanged. Direct playback and downloads do not use this wait.

Use the [episode tests](#episode-and-range-validation). Check the HTTP export and hide paths while an
assembly owns a slot. No preparation should occur for an invalidated job.
Compare export time as well as publication time under the same motion waves
in the [Pi 4 comparison](PI4-CAPACITY.md).

## Adaptive camera capacity

To compare one fixed load across local images and isolate synchronized clip closures, see the [Pi 4 comparison procedure](PI4-CAPACITY.md).

The capacity worker uses the smaller of CPU affinity and visible Linux CPU
quotas, including fractional limits and tighter ancestor limits. An absent
or unlimited quota leaves affinity in control. If affinity is unavailable the
fallback is the OS CPU count, or one. A container cannot see stricter limits
above its mounted cgroup hierarchy. Test again after changing resource limits.

Recorder and simulator share one finalization slot per two effective CPUs
(rounded down, minimum one). Each admission checks the current limits.
The worker spaces starts using the same CPU count as its telemetry. With
eight CPUs visible and a two-CPU quota that means one assembly at a time
and four starts spaced 0.5 seconds apart. An unrestricted four-core Pi retains
two slots and 0.15 second spacing for four starts. A change to the workload version in
[capacity.py](../source/akealens/capacity.py) invalidates previous estimates.

Run `python -m unittest discover -s tests -p '*capacity*.py'` for the
controller, shared locks, quota fixtures and worker launch path. Compare
matching motion waves and continuous rotations with and without limits.
Check coverage, audio, publication delay, peak and final backlog, CPU
throttling and the drain period even if a stage is rejected.

Automated tests use fixed telemetry and simulated stage outcomes to check
the baseline plus four initial streams, growth from one stream to doubling,
midpoint refinement after recoverable stops, and the conditions that prevent
another stage. They cover recommendations including zero additional cameras,
stale reports, partial runs and the test ceiling. Desktop and mobile
Chromium tests cover both themes and all eight languages.

The CPU protection tests use actual interval lengths from a monotonic clock.
They cover a single 100% sample, intermittent peaks, host and container
saturation, quota throttling, missing or late measurements and mixed failures.
A synthetic stage needs at least two valid consecutive intervals and six
seconds of elevated load, including its first hot interval. A normal interval
is about two seconds and intervals over three seconds end the run safely.
If the worker stalls instead of returning a sample, the parent aborts after
14 seconds without a synthetic-stage checkpoint, plus its polling interval.
Baseline and recovery retain their previous CPU thresholds.

The recovery tests replay the Pi sequence of two and six cameras passing,
eight hitting CPU protection, and seven being tested only after synthetic
cleanup and production clearance. Both a pass and a repeat CPU stop at seven
are exercised. Further cases cover failed and adjacent recovery, persistent
external load, cleanup, production and worker failures, configuration changes,
cancellation and a run with too little time for an intermediate stage.
Only fully passed stages count toward a completed estimate.

For hardware validation on a Raspberry Pi 4, use two enabled cameras and
run the previous and adaptive Full Benchmarks at 1080p and 1440p with the same
recording settings. Compare the tested counts and wall time, CPU, memory
and storage readings, archived clips and recording health during and after
the test. At a soft limit check for full recovery before the next lower
stage. Compare high CPU utilization with the separate quota-throttling
reading before adjusting container limits. Repeat the test before adding
cameras if production activity or resource limits have changed.

## Dynamic recording buffer checks

Use an isolated Linux Docker host with enough free memory and disk. Build the image as described in [image lifecycle](VALIDATION.md#image-lifecycle-and-browser-transport). These commands use private disposable volumes, no external network and no camera credentials.

```sh
PYTHONPATH=source:tests python -m unittest test_adaptive_memory test_recording_buffer test_capacity
for check in growth quick full; do
    docker run --init --rm -i --network none --cap-drop ALL --memory 2g --memory-swap 2g \
      -v /data --tmpfs /tmp:size=32m,mode=1777 --tmpfs /run/akealens-recording:size=512m,mode=0700 \
      akealens:smoke python -Bu - "$check" < tests/image/adaptive_memory.py || exit 1
done
```

Growth verifies each byte of 528 MiB of simultaneous synthetic data alongside 10 MiB of live-path data with a legacy 400 MiB value. Check that both pools release all pages and temporary disk bytes stay zero. The Quick and Full runs use the bundled H.264 fixture, real RTSP workers, native audio, integrity checks, rotation, publication, playback, export and drain. Only the memory readings are controlled. Both tests use a five-stream ceiling so the initial four-stream stage can advance. The regular Quick ceiling is four. A sustained 95.1% must allow a pass and progression. Then exercise 94.9%, 95%, higher pressure and recovery. Never create real host memory exhaustion to reproduce the threshold.

For a matched Pi 4 comparison keep the same two active cameras and measure 4, 6 and 8 additional streams independently after a 30 s baseline. Use the Full 1440p H.264 fixture at 20 fps and 4 Mbit/s, all motion, 10 s pre-roll, 45 s post-roll, 10 s segments, 300 s rotation, G.711 MOV, and integrity monitoring. Keep the publication limit at 35 s. Report failed attempts alongside passes. Record host CPU, I/O wait, persistence, fallback bytes, archive delay, pending work and fresh live segments. A selected stage alone cannot establish sustained capacity.

## Continuous diagnostics

Automated coverage exercises Linux and cgroup memory admission, anonymous overflow, unavailable optional telemetry, passive camera health and persistent transitions. Recording integrity uses actual FFmpeg-generated video to check internal gaps, unrelated-camera footage, and recovery after late footage. Browser fixtures exercise mobile and desktop layouts and the supported translations. Check each camera and firmware combination, external WAN talkback, SD-card performance and host sensor permissions on the target installation.

Fragmented MP4 coverage tests exercise the recorder’s production stream-copy and muxer settings with deterministic file input. They compare video timing with FFprobe, exercise truncated fragments, and trace RAM and disk segments through archive validation and index reconciliation. For deployment verification, trigger motion on each camera and wait for archiving and integrity reconciliation. Confirm the new clip has segment timing and that an episode with complete footage is marked Covered. Existing clips without source timing can remain Unknown.

Akealens timestamps an ONVIF notification once on receipt. The recorder and audit consume observations in receipt order, even when they share the same time. Local wall time places recordings alongside the buffered segments, and a local monotonic clock drives timeouts. Camera event timestamps are ignored. The automated C210 regression replays repeated and reversed timestamps on both motion topics, then verifies that two distinct clips are archived, playable from the timeline and Covered in Recording Integrity. Legacy camera timestamps remain in historical database rows and are excluded from the current report.

### Independent integrity checks

The fault tests send ONVIF notifications through the authenticated callback and inject recorder-only faults. The verifier finds missing video when the recorder rejects both C210 motion sources, loses an individual event, selects the wrong recording eligibility or motion source, crashes, or returns clip success without producing media. Separate tests use actual fragmented video to exercise missing pre-roll and post-roll, internal gaps, the wrong camera, corruption, offline storage, late indexing and intentional removal. The audit ledger survives a verifier transaction failure, then reconciles after recovery. Overflow, malformed notifications and unavailable audit storage surface as audit gaps. Live toggling preserves three playable episodes across enabled and disabled periods and resumes with a clean observation state. Migration tests preserve the earlier ledger and verdicts. Browser tests exercise the switch location at mobile and desktop widths, both themes and all eight languages. Request tests verify administrator permissions and CSRF.

Run the [integrity measurement](VALIDATION.md#automated-tests) on Linux. See [the earlier fixture](measurements/validation-history.md#independent-integrity-checks) for what the counters include. The [publication latency comparison](measurements/validation-history.md#recording-publication-latency) separates journal acknowledgement, publication and first playable API response.

### Stream observations in Recording Integrity

The existing monitoring switch controls optional per-camera observations.
Current counters reset on worker replacement and monitoring changes. The
camera and 1/7/30-day filters select up to 30 recent observations. Repeated
receipts with the same camera, epoch, episode, status and availability
expand together within each page. A matching timestamp in an audit gap is
context only. Only the existing independent coverage check assigns verdicts.
See [desktop](screenshots/stream-light.png) and [mobile](screenshots/stream-dark.png)
for synthetic examples.

- FFmpeg reports output progress where available. Some stream-copy builds
  omit the counter. A dash means unavailable. A delay over five seconds
  and six times the smoothed report interval is recorded on recovery.
  Deltas, resets, retries and slow segment arrivals cannot prove packet loss.
- The health loop consumes up to one closed file per camera per pass and
  stops admitting work after 25 ms. A slow read can exceed this budget.
  The receiver never parses MP4. Reuse successful small metadata parses
  by file identity and limits. Never decode, open another stream or log
  camera URLs. Fragmented video sample counts exclude audio. Unsupported
  or moved files, large clips beyond parser limits and dropped jobs remain
  unverified. The first partial segment is excluded from boundary estimates.
- Compare the selected samples with the local assembled file. This can
  identify a count discrepancy, not verify which frames should have been
  selected or prove final storage durability. Whole-second anchor variance
  and long sample durations are separate from measured presentation holes.
- Each camera retains up to 32 pending inspections and 32 pending incidents.
  Coalesce each stage for 30 s. Persist only incidents in a zero-wait
  transaction at most every 30 s. Keep up to 2,048 rows, prune after 30 days
  and cascade on camera deletion. Optional pending data can be lost at
  shutdown or monitoring changes. A recent health sample, when available,
  supplies its own timestamp, temperature, free storage and indexing backlog.

Run the existing RTSP prerequisites and the following from repository root.

```sh
python tests/rtsp/run.py normal
python tests/rtsp/run.py normal --diagnostics
python tests/rtsp/run.py during --diagnostics & outage=$!
python tests/rtsp/run.py rotate --diagnostics & rotation=$!
sleep 12
python tests/episode_browser.py
wait "$outage"
wait "$rotation"
```

### Episode reporting

One incident per camera, monitoring epoch and episode. Legacy windows and
unassigned receipts keep independent identities. The first 64 receipts
expand in place, with separate paging for longer incidents. The overview
covers the entire filter. Missing seconds union confirmed intervals inside
expected windows. A planned association requires full interval containment
within a linked shutdown/reconfiguration and known media recovery. Times
are browser-local with numeric offsets. Diagnostic selection checks retain
only 256 persisted names per worker and compare nominal eligibility,
excluding interrupted recovery, legacy ownership and predecessor GOPs.
They cannot certify footage before observation or outside the retained set.

See [previous WSL observations](measurements/validation-history.md#stream-observations-in-recording-integrity) for measured results and their limitations.
