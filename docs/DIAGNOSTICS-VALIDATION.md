# Historical diagnostics validation

The issue numbers here, including #176, refer to the earlier development repository. They do not identify the current Tapo or Federation changes. [Current test guide](VALIDATION.md).

## Scope and status

Historical WSL measurements from the private development repository, comparing baseline d5ed4e5 with 1c1dc9a. These runs did not deploy to production or migrate production data. For current settings and procedures see [Recorder diagnostics](RECORDER-DIAGNOSTICS.md).

* #177 and #181 add persisted controls, separate tabs, disabled-target handling and source gating. Watchdog, spool, Integrity, ping and application messages remain separate consumers. The incident thread sleeps when disabled except for hourly expiry. Pending RAM evidence is discarded and saved incomplete checkpoints remain partial. Disabled ping skips empty periodic saves after flushing accepted samples. Integrity keeps its existing persisted epochs.
* #178–180 use an allowlist for both capture paths, a non-waiting writer lock, independent capacity, restart handoff and server-side matching. A snapshot copies row references under the lock. Expensive filters and TXT formatting run outside it. A simultaneous writer can drop a message and increment the counter. Search, export and the ring all have the same capacity bound. The Debug detail set remains limited, especially outside the recorder.
* #174 prioritizes transitions over routine data at admission and compaction, summarizes older metrics and reports omitted detail and persistence errors. The shared queue still has no per-camera fairness guarantee. Overflow counts are process-wide. A critical storm or a failure before the initial checkpoint can still lose evidence.
* #173 adds counter windows, age and spacing, segment measurements and explicit evidence limitations. A second bounded metadata pass may be needed when Extended encounters a cached profile. No payload reads, live packet interception, redirected video or production debug_ts. FFmpeg owns the RTSP socket. Its ordinary progress pipe cannot expose original RTP sequence and timing before timestamp replacement. The missing observations remain unavailable. No attribution to the camera is inferred.
* #175 separates manual capture, temporary Extended and saved reports. Admin access, confirmation, JSON and Integrity navigation are retained. New labels and help are in all eight catalogs. Some low-level trigger codes remain technical. Remaining minutes reflect page render time.

## Reproduce on an isolated Linux host

Use the existing test virtual environment with FFmpeg, GStreamer GI, Chromium and temporary DATA_DIR. Export each revision into a fresh Linux directory with git archive to avoid Windows CRLF conversion of shell fixtures. Run python -m unittest discover -s tests. DIAGNOSTIC_SCREEN_DIR optionally points to an existing private screenshot folder.

Run python tests/rtsp/monitoring.py with identical dependencies for both revisions, copying only that harness to the baseline. It uses the existing two loopback sources, H.264 640×360 at 15 fps, two-second segments, seven-second warmup, eight seconds per condition, live switches, ping off and Normal logs. First quiet, then continuous synthetic motion. No additional camera stream. The harness samples /proc every 250 ms for the Python process and its direct FFmpeg children. Synthetic source processes are excluded. A short-lived child can be missed, CPU deltas can miss exited children, and summed RSS double-counts shared pages. The last column is completed segments per camera. See [raw measurements](monitoring-wsl.jsonl).

| Integrity | Recorder | Quiet CPU % | Quiet RSS mean / peak MiB | Motion CPU % | Motion RSS mean / peak MiB | Segments |
|---|---|---:|---:|---:|---:|---|
| On | Baseline Standard | 4.98 | 147.7 / 147.7 | 5.23 | 147.7 / 147.8 | 4 + 4 |
| On | Standard | 5.36 | 146.9 / 146.9 | 5.35 | 146.9 / 146.9 | 4 + 4 |
| On | Disabled | 5.37 | 146.9 / 146.9 | 6.14 | 148.1 / 168.9 | 4 + 4 |
| Off | Standard | 5.00 | 146.9 / 146.9 | 5.89 | 149.5 / 200.7 | 4 + 4 |
| Off | Disabled | 5.25 | 146.9 / 146.9 | 5.63 | 147.5 / 147.5 | 4 + 4 |
| On | Extended | 5.63 | 146.9 / 146.9 | 6.26 | 150.1 / 200.1 | 4 + 4 |

All sampled backlogs and error counts were zero. Thread peaks were 53–58. Accounted writes ranged from 303,104 to 1,576,960 bytes per window. Physical reads were zero in the sampled counters. This does not establish absence of cached reads. No reliable system-level savings were demonstrated. Clip rotation, process lifetimes, host contention from other WSL tests and fixed condition order confound the short windows. Segment continuity does not prove frame retention. SQL statement counts, per-window frame references and reliable launch counts were not instrumented in this matrix.

## Application log load

Run python tests/benchmark_logging.py CAPACITY MODE in nine fresh processes. [Results](logging-wsl.jsonl) measure accepted messages at each threshold, a no-change console poll, full-ring search, two concurrent snapshot queries and one save/restore. At 50,000 records the search took 10.25–11.53 ms, save 41.54–43.37 ms and restore 121.09–129.21 ms. Whole process peak RSS reached 58,372 KiB. Single runs do not predict browser latency or sustained performance.

With MONITORING_EXPORT_TEST=1 the paired harness also exercised three simultaneous authenticated Flask requests during motion. A complete 50,000-line TXT response took 134.4 ms, a filtered 2,500-line TXT response 48.7 ms and the newest 1,000 matches 106.1 ms. Both cameras completed four segments. This excludes transport and browser rendering. The browser layout test uses five widths and both themes. Browser peak memory, sustained open/closed console cost, real Docker recreation, power-cut simulation and prolonged storage exhaustion remain open.

## Historical compatibility check with the VFR lab

The original comparison combined the diagnostics branch and VFR draft 206d3d4 in a temporary tree. The source release already contains the [VFR tests](../tests/rtsp/VFR.md). Run them directly in an isolated checkout. The monitoring harness measures resource changes with the paired camera fixture.

The two deterministic tests passed with 3,250 retained frames and the known 240 ms cumulative discrepancy (#172). All four incident cases retained their transmitted pictures. Both sparse source and delayed reception produced a 2.048 s longest picture with receive timing. With source timing the delayed case measured 0.062 s. A source reset kept 303 pictures yet reduced duration to 8.048 s. In the independent RTSP during --extended recovery test the intentional outage produced two launches, one clip, an 8.904 s gap and 381 selected / 381 published samples.

## Completed checks

The clean WSL extraction of 1c1dc9a passed all 395 discovered tests in 229.302 s. This includes the eight-language Chromium navigation and keyboard checks, permission checks, retention tests and the 32,481 / 1,245 / 1,000 regression. Earlier development runs exposed an ambiguous browser selector after adding nested help, a missing disabled-state explanation and fixture line endings on the Windows mount. The selector and disabled-state content were corrected. The final suite used the Linux archive. A timeline reconciliation timeout on the mounted workspace also passed on targeted rerun and in the clean suite.

The temporary combined tree with draft #171 passed both reference tests, all four incident cases, all sixteen default cases and the twenty delay/omission matrix cases from 100 ms to 30 s. At 30 s the delayed case stored 769 of 769 generated frames. The omission case generated 769, sent 269 and stored all 269. Longest samples were 29.9802 and 30.0399 seconds respectively. The real-time vfr_workers run produced two clips per camera with one start each. Stable had 4,182 sent pictures and verified coverage. Switch had 3,478 sent pictures, partial coverage due to short timestamp gaps and zero loss alerts. These are lab observations. They do not provide original packet telemetry in the production app. The separate vfr.py pair scenario was not used in this comparison.

## Follow-up checks for a deployment

Before a production trial, repeat the matrix on a spare Pi 4 with fixed workloads over multiple full rotations, collect child CPU, SQLite transactions, queue watermarks, sequence references and browser memory, and test Docker SIGTERM/recreation and rollback on disposable data. Resolve original RTP visibility separately if feasible without introducing a dependency on the capture path. No hardware results have been inferred from WSL.

For an approved trial back up settings, database and data volume consistently, record the old image digest, check disk reserve and schedule a maintenance window. Stop gracefully, preserve the volume and verify finalization before changing images. Check camera progress, watchdog, live view, ONVIF, archive playback and monitoring state immediately. A deployment can interrupt recording. Roll back to the previous image and compatible settings if recording regresses. Preserve new footage and incident files, avoid restoring an old volume over live data, and remove a pending application handoff via the admin control before downgrade when possible. Older builds ignore unknown setting keys and may drop them on subsequent saves.

## Live Console and text export (#223)

The console shows local time with milliseconds. The text export uses UTC with
milliseconds. Both resolve the current camera name when reading a page, falling
back to its numeric ID. Clip IDs link motion, rotation and storage events. A
local save and a later SMB upload are separate operations. Upload elapsed time
covers the SMB transfer call. ONVIF renewal is normally due after 255 seconds.
Repeated confirmations are DEBUG, transitions to online are INFO.

Only bounded, validated fields enter the existing history. Unknown notification
fields are represented without their payload. No additional event-detail store
is required. Run test_diagnostics and test_admin_overview for handoff, filtering,
levels, event delivery, display names and export.
