# Raspberry Pi 4 recording CPU study · Beta 13

**Two recording jobs and a health check caused the highest peak.** At +548.7 s the two FFmpeg concat processes used approximately 207% together and Docker's Python health check used 99%. The whole container reached **328.7% of one core, or 82.2% of the Pi**. That is the maximum of one 100 ms interval. The surrounding elevated period lasted 13.6 s and used 27.82 CPU-seconds, including both running recorders. The peak rate did not persist for that whole period.

The most frequent large spike was the health check. The most expensive recording operation was stitching the segments. The clearest duplication was a second validation of the same finalized media under its new filename. Continuous AAC encoding contributed 184.4 CPU-seconds throughout the run. It did not cause the multi-core bursts.

![Container load over time with ONVIF activity](overview.svg)

## Setup and scope

- Unmodified [1.0.0-beta.13](https://github.com/akea-dev/akealens/commit/95412e3aac34035c98f6c6fc96bae04c7de48c88), matching the installed image revision, four ARM64 cores, Linux 6.18, Python 3.15, local storage. The existing stopped container was started before measurement. Its startup and initial camera negotiation are outside the sample. No image, code or setting changed.
- Two physical Tapo cameras, camera 2 a C210. Continuous recording, 10 s target segments, 300 s target rotation, 400 MiB configured RAM buffer, integrity monitoring enabled. Local quota disabled, 30-day retention. The recorder's configured local copy remained active. No viewer, playback, download, manual diagnostics or camera test was launched for the baseline.
- **30.0 min, 18,000 intervals**, 600.77 container CPU-seconds. Mean 33.38% of one core (8.34% of host capacity), median 20.47%, p95 119.46%. CPU-seconds are summed work across cores. Four cores can provide four CPU-seconds per elapsed second. Times below are relative to the first sample.
- [The register of elevated periods](peaks.csv) includes start, end, wall time, CPU-seconds, peak, leading sampled group, coincident jobs, stack evidence where present and disk activity. The register uses ≥75% for at least one bin and bridges one low bin. It contains 138 periods. This descriptive threshold catches sub-core bursts. [Individual child lifetimes](processes.csv) and [background bursts](background.csv) retain overlapping work separately.

## Why the peaks line up

![Container CPU over the busiest rotation with individual job lifetimes](overlap.svg)

A rotation can wait for a closed successor segment. Both cameras then start independent assembly jobs. A later Docker check can occupy much of a third core. Its cadence is relative to the previous check's **completion**, so it drifts through the recording cycle. The largest 100 ms bin had 0.0% host I/O wait and 0.00 MiB written on the physical disk. At that instant the four host cores were 56%, 90%, 100% and 100% busy. Host utilization includes other services.

| Child role | Starts | Median wall s | Max wall s | Mean CPU s | Total CPU s | Max sampled process CPU |
|---|---:|---:|---:|---:|---:|---:|
| Docker health check | 58 | 1.14 | 1.53 | 1.15 | 66.84 | 104.0% |
| FFmpeg concat | 12 | 6.30 | 6.64 | 6.38 | 76.54 | 111.4% |
| FFprobe streams and duration | 24 | 0.57 | 0.68 | 0.57 | 13.59 | 101.0% |
| FFmpeg first frame | 24 | 0.66 | 0.89 | 0.67 | 16.18 | 117.7% |
| FFmpeg near-end frame | 24 | 0.94 | 1.74 | 1.17 | 28.17 | 112.5% |

**Health check.** The [Compose probe](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/compose.yaml#L41-L46) starts a fresh interpreter, imports urllib.request and opens a local connection. The [handler](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens/app.py#L246-L253) executes SELECT 1. Median spacing was 31.20 s. The client alone used 11.1% of all container CPU time. All Waitress threads combined used 0.116 s. Keep the HTTP and database readiness semantics. The check runs once per interval per container regardless of camera count.

**Assembly.** [Rotation](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L1319-L1367) and [tail readiness](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L1407-L1432) precede [save_clip](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L841-L931). Python prepares coverage, timing, metadata and the manifest. [join](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L704-L750) starts one concat demuxer with stream copy per clip. The concat input threads accounted for 63.41 of 76.54 CPU-seconds. The mux workers accounted for 4.68 s. Stream copy still reads, timestamps and remuxes packets. No video encoder ran here. This work produces the single MP4 used by the current design. CPU data alone cannot establish how much of the demuxer's work can be removed.

![Child CPU time per recording and camera](cost.svg)

**Two validations per recording.** [join calls validated_duration](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L741-L747) on the completed part. [publish](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/durable_files.py#L28-L31) fsyncs and renames it. After acknowledgement, [save_pending calls validated_media](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L1568-L1588) on the renamed MP4. In all 12 observed clips, the device, inode, size and nanosecond modification time matched across the rename. The [probe cache](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/recording_validation.py#L43-L93) also keys on the pathname. In each pass FFprobe reads stream and duration data, then two FFmpeg children decode a frame at the start and near the end. The latter can require decoding from an earlier keyframe. The trace contains exactly seven child starts per clip, including concat.

The first pass is a meaningful safeguard. The second accounted for **28.67 CPU-seconds** (21.3% of finishing child CPU, 4.8% of all CPU). Realized savings will depend on the cost of checking and transferring the proof. Any reuse must verify identity, metadata, freshness and recovery boundaries. A replacement, interrupted write, timeout, restart or absent proof must still lead to safe validation. Removing a repeat would shorten a peak and can leave its height unchanged.

**Publication and SQLite index.** Assembly through indexing took 10.33–13.67 s per clip. Of the archiving phase, 1.90–3.08 s went by before validation completed. Publication after that took 10.00–21.00 ms and indexing a further 13.00–21.00 ms. These are elapsed times. [LocalStorage.put](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_storage/local.py#L38-L60) tries a hard link and can fall back to copying. The [indexed phase](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L1601-L1645) indicates accepted proof with matching identity. No third probe sequence followed. [Per-clip costs](clips.csv) and [phase times](phase.csv) document each path.

## Recording states

| Selection | Elapsed s | CPU s | Mean | Median | p95 | Peak |
|---|---:|---:|---:|---:|---:|---:|
| No active motion or nearby receipt | 1350.0 | 290.20 | 21.5% | 18.8% | 40.8% | 154.0% |
| Short motion windows up to 5 s | 124.3 | 31.94 | 25.7% | 22.1% | 51.9% | 125.5% |
| Motion windows at least 10 s | 21.9 | 5.36 | 24.5% | 19.3% | 50.1% | 125.1% |
| Longer C210 activity series | 100.1 | 23.53 | 23.5% | 20.6% | 44.4% | 125.1% |
| Within 0.5 s of ONVIF receipt | 284.8 | 71.53 | 25.1% | 21.8% | 49.9% | 129.1% |
| Within 0.3 s of buffer publication | 138.2 | 38.31 | 27.7% | 22.5% | 68.1% | 111.7% |
| Away from segment publication | 1136.8 | 236.02 | 20.8% | 18.5% | 38.2% | 154.0% |
| One camera finishing | 28.5 | 33.53 | 117.7% | 118.9% | 137.3% | 199.8% |
| Both cameras finishing | 54.1 | 114.36 | 211.4% | 222.1% | 240.0% | 270.2% |
| Both finishing plus health check | 3.2 | 9.70 | 303.1% | 308.9% | 327.0% | 328.7% |
| Health check outside finishing | 68.1 | 76.54 | 112.4% | 115.6% | 129.2% | 234.3% |
| Full recording run | 1800.0 | 600.77 | 33.4% | 20.5% | 119.5% | 328.7% |

These are descriptive, overlapping selections. The first seven remove child and finishing windows plus the database observation interval. The two segment rows also omit nearby notifications and start with the file observer. Finishing runs from assembling through indexed. The one- and two-camera finishing rows exclude health checks. Both RTSP recorders ran throughout. This comparison describes concurrency on this host and cannot predict linear scaling to a larger installation. See [all filters](states.csv).

**Motion and pre/post-roll.** 413 unique local camera/receipt pairs were observed. The longer C210 exercise appeared as 12 short windows across +251.6 to +368.7 s. The longest in that series was 13.5 s. The camera supplied repeated confirmations and off/on transitions. Some of the series coincided with the first rotation. In [continuous mode](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L1280-L1317) notifications add markers to the open clip. They do not start per-event encoding or the configured 10 s pre-roll and 45 s post-roll. The [webhook delivery](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L221-L249) feeds the controller and integrity audit separately. Silent intervals mean no reported motion. They cannot establish physical stillness. [Windows](motion.csv) and [receipt times](receipts.csv) are separate because two properties often arrived together.

## Always-on recording and background work

| Thread or group | CPU s | Mean | p95 | Peak per 100 ms |
|---|---:|---:|---:|---:|
| Camera 1 recorder | 114.19 | 6.34% | 13.80% | 35.60% |
| ↳ AAC encoder | 57.44 | 3.19% | 9.04% | 32.46% |
| ↳ RTSP demux | 28.45 | 1.58% | 2.88% | 16.21% |
| Camera 2 recorder | 187.85 | 10.44% | 20.03% | 42.33% |
| ↳ AAC encoder | 126.97 | 7.05% | 14.89% | 30.32% |
| ↳ RTSP demux | 28.39 | 1.58% | 3.17% | 15.28% |
| go2rtc | 26.62 | 1.48% | 2.65% | 11.96% |
| Both recording controllers | 23.63 | 1.31% | 7.14% | 71.21% |
| Python assembly workers | 1.50 | 0.08% | 0.00% | 82.46% |
| Archive workers | 0.61 | 0.03% | 0.00% | 29.68% |
| System health and integrity | 10.96 | 0.61% | 2.51% | 101.25% |
| Timeline recovery | 10.95 | 0.61% | 4.50% | 76.37% |
| Supervisor including retention | 1.62 | 0.09% | 0.00% | 99.92% |
| Named ONVIF threads | 0.86 | 0.05% | 0.13% | 6.15% |
| Mixed request workers | 7.05 | 0.39% | 3.63% | 14.41% |

Indented rows belong to the recorder totals. Python workers exclude external children. Short-lived request workers are undercounted by thread polling and serve both segments and webhook requests. The named ONVIF threads alone do not measure all notification work.

**RTSP and audio.** The two recorder PIDs persisted throughout. [ffmpeg_cmd](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/recorder/command.py#L20-L43) copies video, transcodes PCM A-law audio to AAC mono at 16 kHz and writes fragmented segments. The AAC threads used 61.1% of recorder CPU. Input, encoder and muxer costs accrue per camera. Their unequal costs do not identify a cause for the difference. Both the tee/FIFO threads and go2rtc ran with the configured [local packet copy](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens/live_source.py#L45-L61). No interactive viewing workload is included. Changing the audio format has compatibility consequences tracked separately in [#51](https://github.com/akea-dev/akealens/issues/51).

**Segment boundaries.** 337 completed persistent segment moves were observed from +114.3 s onward. [SegmentSpool.receive](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/recording_buffer.py#L333-L413) accepts a local upload. [protect](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L1104-L1115) and [persist](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/recording_buffer.py#L436-L462) select and durably store closed segments. The short spikes near a move mix mux, request, controller and storage work. A move is a completion signal, not the exact time that FFmpeg changed files. [Time and size per segment](segments.csv).

**Recurring buffer scans.** [segments](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L617-L631) enumerates, checks and parses every buffered name. The [one-second controller timeout](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L1218-L1238) and [protection step](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_motion.py#L1378-L1392) can repeat this with no new segment or notification. There were 859 sampled stacks in segments and 811 in protect. During quiet bins the controllers used 4.3 ms CPU/s over 165.0 s with fewer than 10 files per camera on average, versus 11.5 ms CPU/s over 239.2 s with 20–39. The file count changes through each rotation. This association and the repeated directory opens support incremental discovery, with explicit recovery for late or replaced files. They do not predict the exact saving. [Quiet-window evidence](buffer.csv).

**Database and Recording Integrity.** [SystemHealth.run](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens/health.py#L101-L141) shares one thread between collection, [receipt capture and derivation](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens/integrity.py#L321-L399), stream inspection and [minute reconciliation](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens/integrity.py#L435-L524). The system-health burst at +886.2 s used 1.102 CPU-seconds in 1.2 s. Of 41 sampled application stacks on this thread from +886.0 through +887.6 s, 39 included [verify](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens/integrity.py#L525-L610) and 27 included [unindexed](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens/integrity.py#L679-L723). This attributes a burst to evidence checking, with no child probe. The directory inventory already has a per-round cache. SQL, Python and filesystem CPU inside this worker cannot be separated exactly. [Additional opening counts](integrity.csv) cover the later instrumented subset. Concurrent index recovery may contribute opens.

One SQLITE_BUSY incident near +288 s recovered after four retries with zero reported losses. A read-only observer query scanned detection history at that time and could have delayed the commit. Later extraction used a bounded primary-key range. The comparison excludes +286–290 s, and full totals retain it. During a continuous clip, the integrity grace interval can expire before the MP4 gets indexed. Some provisional missing verdicts changed on recheck after publication. Uncertain join timing and actual loss are distinct. This study does not certify gap-free playback.

**Background index.** [Indexer.run](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens/timeline.py#L191-L221) walks [recovery batches](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens/timeline.py#L328-L348) in groups of 32 between waits. It delays the next pass by 300 s after completion. Full observed passes used 2.29–2.43 CPU-seconds spread over 110.90–111.10 s. CPU peaks came from day enumeration and index reconciliation. No additional probing children were found beyond the seven per new clip. A periodic check can recover missed entries. The trace does not establish that it can safely be disabled.

**Retention.** [Supervisor._loop](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens/supervisor.py#L483-L500) schedules local retention every 600 s. 3 substantial supervisor bursts used 0.48–0.54 CPU-seconds each over 0.50–0.70 s. Samples show [inventory](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_storage/local.py#L66-L109) and [run_local_retention](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens/retention.py#L85-L130) including 26 samples of recording_order. A mid-run count found 6,314 MP4s. The oldest day was 24 days old. The volume had more than 350 GiB free against a 50 GiB reserve. Accounting is useful, but sorting all names by time cannot select an eligible deletion in this case. Cost follows archive size. The hourly maintenance path was outside the observed steady-state window.

**Reconnects.** The only two recorder starts in the application log were before sampling. No recorder PID changed. [record_loop](https://github.com/akea-dev/akealens/blob/95412e3aac34035c98f6c6fc96bae04c7de48c88/source/akealens_recorder.py#L51-L77) was not forced into failure, so no reconnect cost is inferred. No capture outage was induced.

## Reading the data

A quick way to reproduce the peak from the compressed samples is to use Python 3 in this directory.

```python
import csv, gzip

with gzip.open("samples.csv.gz", "rt") as stream:
    rows = list(csv.DictReader(stream))

def percent(row):
    return float(row["cpu_us"]) / (10 * float(row["dt_ms"]))

top = max(rows, key=percent)
print(len(rows), top["end_s"], round(percent(top), 1))
print(round(sum(int(row["cpu_us"]) for row in rows) / 1_000_000, 2))
```

The expected result is 18,000 intervals, a maximum at +548.7 s of 328.7%, and 600.77 CPU-seconds. For a particular peak, intersect the period with child start/end times in processes.csv. Check phase.csv for each camera. Use the per-thread columns when no external process was active. A blank segment flag precedes file observation.

## Measurement and limits

- A separate host collector sampled cgroup v2 cpu.stat, cgroup.threads, per-thread schedstat, per-core /proc/stat, block-device statistics and io.stat at absolute monotonic deadlines. Intervals ranged from 96.63 to 103.39 ms. Median collection span was 1.21 ms. The collector used 1.97% of one core outside the container. Additional tracing, SSH and storage observation also affect host scheduling.
- Linux TASKSTATS exit messages gave elapsed and user + system CPU for each child task, including workers shorter than a polling interval. Commands were classified by role. Thread IDs were mapped to process groups when visible, with exit timing and process lifetime used for very short workers. All observed application child exits were matched. Starts are estimated from exit receipt minus task elapsed time. Peak process rates use scheduler deltas, with sampling skew and exit-bin undercount. Short windows can yield values just above 100% for a single busy thread. Summed child CPU plus sampled persistent threads differ from the independent cgroup total by 6.34 s (1.06%). The container total governs.
- Nonblocking CPython GIL stack sampling ran from approximately +218.5 s through +1795.9 s. The last counter recorded 157,500 attempts, 949 read errors and 42.43 observer CPU-seconds. Up to eight application frames per sample were retained. Stack counts locate code. They cannot measure exact per-function CPU. Names, detection receipt timestamps, lifecycle logs and inotify events were joined on the Pi clock.
- Mean host I/O wait was 0.19%, maximum 28.6% at +256.4 s. Physical storage read/write totals were 67.0/1348.0 MiB. The container was charged 7.1/1187.1 MiB. Writeback can lag the producing thread. Host counters include other services. Per-core percentages are tick-quantized and exclude idle and I/O wait. An individual core reached 100% on each of the four cores at some point.
- File observers began after the CPU trace. Directory-open monitoring started at +506.4 s. Its own file-count polls and nearby opens within 40 ms were suppressed. Quiet scan comparisons also exclude child work, finishing, nearby notifications and segment moves within one second. File opens can coalesce. Rates describe the observed work.
- [100 ms sample table](samples.csv.gz) is gzip-compressed CSV. CPU columns ending in _us are interval microseconds. Divide by 10 × dt_ms for percent of one core. Recorder subgroups and per-camera controller values are included in their parent groups. [Thread totals](threads.csv), [Python frames](stacks.csv) and [filtered comparisons](states.csv) are available separately. All times are elapsed, camera identifiers are ordinal and no footage, host addresses, credentials or raw logs are included.
- [Background intervals](background.csv) group thread bins at or above 20 ms for system health and supervisor, 10 ms for assembly, 30 ms for controllers and 4 ms for the index. Consecutive qualifying bins may be up to three sample indices apart, or 17 for paced index work. The leading group in the [peak register](peaks.csv) is the largest sampled contribution over the whole period. Groups at peak contributed at least 10 ms in the highest bin. Coincidence alone cannot establish causation.

## Separate tests on the same Pi

These tests ran **after** the 30-minute baseline. Production recording continued. They contribute no samples to the charts or peak register.

**Health check decomposition.** Six alternating-order trials per case on the same interpreter yielded median child CPU of **0.071 s** for an empty command, **0.975 s** for the existing imports and **1.064 s** for the complete command with a local HTTP request. All 18 children exited successfully. This attributes most of the cost to interpreter and import work. Differences between separate trials are not a direct measurement of network or server latency. [Control runs](controls.csv).

**Simultaneous triggers in event mode.** No two physical ONVIF windows overlapped. The closest observed handover was about 2.2 seconds apart. To exercise both controllers together without interrupting continuous recording, a separate process used the installed, unchanged controller, assembly and archive functions with private temporary directories in RAM. It mirrored closed Tapo segments from each real camera and supplied the same two synthetic ONVIF properties to each controller. There was one simultaneous start, five seconds of motion, then simultaneous stop. Production settings and event queues were untouched.

Both controllers applied 10 s pre-roll and 45 s post-roll. The pending transitions came 45.26–45.46 s after the off signal. Each recording used seven segments. The selected footage began 10.31 and 12.31 s before motion because selection occurs at segment boundaries. Assembly through the last index completion took 7.94 s across both cameras, consuming **13.95 child CPU-seconds**. The approximate peak for concurrent children was 217% of one core from 100 ms scheduler polling. Both test recordings reached indexed and temporary files were removed. [Test phases](motion-test.csv).

The test measures the event controller and finalizers with real media, synthetic timing and RAM storage. It excludes camera delivery, production audit writes, new RTSP sessions and real disk persistence. The harness CPU includes copying, polling and setup. Hardware-level simultaneous motion, forced reconnects and longer unattended behavior remain outside what this run can establish.

## Priorities

| Order | Opportunity | Evidence and scope |
|---:|---|---|
| 1 | Health-check startup | 66.84 CPU-s for the client. A regular one-core burst can coincide with both cameras. |
| 2 | Carry forward the validated identity | 28.67 CPU-s in second passes. Avoid three launches per unchanged clip if proof survives all checks. |
| 3 | Repeated buffer discovery | 23.63 CPU-s for both controllers, including necessary work. Repeated directory walks increase with the open clip. |
| 4 | Integrity evidence reuse within one pass | A 1.10 CPU-s worker burst and multiple opens of the same sidecar in later checks. The repeat-only cost is unknown. |
| 5 | Retention ordering when nothing is eligible | Roughly half a CPU-second per inspection including essential inventory. Sorting is a small subset. |

Several operations overlap in time. They are measured costs before any functional change. This report makes no claim about post-change savings. The ranking excludes concat because the trace shows no redundant concat operation.
