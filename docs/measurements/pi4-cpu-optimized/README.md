# Raspberry Pi 4 recording CPU comparison

**Container CPU work fell by 124.47 CPU-seconds (20.72%) in 30 minutes.** On the same four-core Raspberry Pi 4 with the same two Tapo cameras, the average share of host capacity fell from 8.34% to 6.62%. The largest reduction came from the health check. All twelve recording jobs needed just four external programs each. The peak fell to 65.78%, still above the 50% target.

![CPU share during the two recording runs](comparison.svg)

The darker trace shows the median in each two-second group. The lighter trace retains the highest 100 ms interval in each group. The time origin is independent for each recording run. See the [unchanged reference](../pi4-beta13/README.md), [optimized samples](samples.csv.gz) and [reproduction script](compare.py).

## Equal-duration comparison

All CPU percentages here refer to the container's share of the four cores. The original sample and process tables express rates relative to one core. Both runs cover 18,000 intervals under continuous recording without active interface use.

| Measure | Beta 13 | Optimized | Change |
|---|---:|---:|---:|
| Container CPU-seconds | 600.768 | 476.294 | −124.474 (−20.72%) |
| Mean share of Pi | 8.34% | 6.62% | −1.73 percentage points |
| Median | 5.12% | 4.65% | −0.46 pp |
| P95 | 29.86% | 24.42% | −5.44 pp |
| P99 | 57.15% | 32.44% | −24.70 pp |
| Maximum over 100 ms | 82.17% | 65.78% | −16.40 pp |
| [Elevated periods](peaks.csv) | 138 | 112 | −18.8% |
| Combined duration of those periods | 159.39 s | 97.00 s | −39.1% |
| Longest period | 13.90 s | 9.80 s | −4.10 s |
| Time at or above half the Pi | 51.1 s | 8.4 s | −83.6% |
| Health checks | 58 | 60 | +2 |
| CPU-seconds per Docker check | 1.1523 | 0.0781 | −93.2% |
| CPU-seconds for all checks | 66.836 | 4.684 | −62.152 |
| CPU-seconds for both controllers | 23.63 | 9.88 | −58.2% |
| Distinct local notification receipts | 413 | 380 | −33 |
| Recorder reconnects | 0 | 0 | 0 |

**The boundary matters.** Both cameras started six finalizations each. Eleven jobs finished inside the optimized window. Camera 2's last job started at +1,797.48 s and reached indexed at +1,806.46 s. The 30-minute result includes its first 2.52 s. The [short follow-up](tail.csv) records another 7.594 CPU-seconds across the entire container through +1,806.55 s. Even charging that extra work to the optimized run gives 483.89 CPU-seconds, 19.46% below the original total. This sensitivity check compares unequal durations.

### Twelve complete jobs in each run

The [per-clip costs](clips.csv), [child lifetimes](processes.csv) and [phase times](phase.csv) include the final job through completion. The 30-minute sample table, peaks and thread totals end at +1,800 s. There were 45 media program starts inside the window and three more in the follow-up. With Docker checks included, the full cohorts used 84 + 58 = 142 programs before and 48 + 120 = 168 after. The two small check programs cost far less CPU, even with the higher overall start count.

| Measure | Beta 13 | Optimized | Change |
|---|---:|---:|---:|
| Media program starts per recording | 7 | 4 | −42.9% |
| Total finishing child CPU s | 134.484 | 99.772 | −25.8% |
| Mean child CPU s per recording | 11.207 | 8.314 | −2.893 |
| FFmpeg concat CPU s | 76.536 | 72.616 | −3.920 |
| First validation CPU s | 29.276 | 27.156 | −2.120 |
| Repeat validation CPU s | 28.672 | 0 | −28.672 |
| Median assembling to indexed | 12.010 s | 8.836 s | −26.4% |
| Range | 10.335–13.675 s | 7.971–10.068 s | |
| Median archive validation phase | 2.228 s | 0.001 s | −2.227 s |
| Finalized media | 556.74 MiB | 562.32 MiB | +1.0% |

All twelve observed part-to-final renames matched on device, inode, size and mtime. Each optimized job ran one concat, one FFprobe and two FFmpeg frame checks. The remaining FFprobe, first-frame and near-end work used 6.00, 7.18 and 13.98 CPU-seconds respectively. The original second pass disappeared. Concat and the first validation still do the same work on different footage. Their measured differences cannot be attributed to the patch.

### Where the CPU went

| [Sampled group](threads.csv), CPU s | Beta 13 | Optimized |
|---|---:|---:|
| Camera 1 recorder | 114.19 | 110.11 |
| Camera 2 recorder | 187.85 | 187.55 |
| AAC inside both recorder totals | 184.41 | 184.14 |
| go2rtc | 26.62 | 25.71 |
| Both recording controllers | 23.63 | 9.88 |
| Python assembly and archive workers | 2.12 | 1.90 |
| System health and integrity | 10.96 | 9.42 |
| Timeline recovery | 10.95 | 11.26 |
| Supervisor | 1.62 | 1.59 |
| Named ONVIF threads | 0.86 | 0.80 |
| Mixed request workers | 7.05 | 6.91 |

The clearest savings are 62.15 CPU-seconds from checks and the removal of 28.67 CPU-seconds of repeat verification measured in the reference. The controllers used 13.75 fewer CPU-seconds. In quiet intervals with fewer than ten files per camera on average their combined cost fell from 4.31 to 1.58 ms/s. With 20–39 files it fell from 11.48 to 2.72 ms/s. The [quiet samples](buffer.csv) include observer effects. Memory monitoring enumerated the buffers once per second in the new run. Use the controlled scan counts below for direct evidence.

These estimates use different boundaries and sampling methods. They do not sum exactly to the container delta. AAC alone now represents about 39% of recorded work. The remaining large per-clip cost is reading and remuxing compressed packets. No change to encoding or integrity policy was needed to meet the mean CPU target.

### Why the peak remains above 50%

The baseline maximum involved two concats and a health check. The new maximum at +274.50 s was 263.11% of one core. At that instant FFprobe and a first-frame decode each used about 96% of one core alongside both recorders and controller activity. The surrounding period lasted 9.80 s. Two concurrent CPU-bound children can already use half the Pi without the recorders. Removing duplicate work shortens the high-load interval. It cannot guarantee a ceiling.

The two cameras spent 57.3 s finishing concurrently in the reference and 9.0 s in this run. Their rotations drifted apart naturally. This is an important confounder for the P99 and peak reductions. The implementation does not deliberately offset camera schedules. See the controlled pair experiment below.

## Memory, storage and playback

| Resource | Beta 13 | Optimized |
|---|---:|---:|
| Physical device reads / writes | 66.97 / 1,347.99 MiB | 4.72 / 1,321.79 MiB |
| Container reads / writes | 7.05 / 1,187.08 MiB | 1.05 / 1,149.91 MiB |
| Host I/O wait, mean / peak | 0.19% / 28.57% | 0.18% / 22.86% |
| Anonymous memory, median / peak | 104.78 / 157.52 MiB | 92.16 / 169.52 MiB |
| Working set, median / peak | 179.52 / 231.55 MiB | 108.70 / 185.39 MiB |
| Recording tmpfs, median / peak | 1.25 / 2.84 MiB | 1.09 / 3.31 MiB |
| Buffer and pending files, median / peak | 43.62 / 150.53 MiB | 58.30 / 197.01 MiB |

The original 30-minute study did not record RAM. The last four rows compare a separate [190 s pre-switch control](beforemem.csv) including both camera rotations with the [optimized run](memory.csv). Memory was sampled at 100 ms, file totals at one second. Working set is memory.current less inactive_file. Median cgroup usage including file cache was 1,502.63 versus 414.60 MiB. The original container had a warm cache and the replacement had just started. These data cannot establish a RAM saving. Overlapping assemblies can hold two partial MP4s alongside their inputs. The larger observed temporary peak merits headroom, especially with many cameras. The configured tmpfs budget and disk reserve were unchanged.

### Recording checks

Both recorder PIDs persisted, with 360 [observed segment moves](segments.csv), no FFmpeg restart, no detected audit gap, no health transition and no warning or error in the application logs during the measurement. All twelve archives were indexed, with matching successive requested boundaries, no interrupted flag and no recorded skipped segments. Camera 1 stayed at 1920×1080 and camera 2 at 2304×1296. Both kept H.264 and 16 kHz mono AAC.

Post-run checks used read-only media, counted 76,000 video and 57,005 audio packets and decoded video at both ends and audio/video in the middle of every file. In the [initial check](playback.csv), the default FFmpeg null output reported repeated DTS values on two camera 2 samples. [Checking original timestamps](packets.csv) showed strictly increasing DTS in each track of every archive. Repeating the middle decodes with the demuxer time base and passthrough frame timing returned zero errors. The diagnostic was specific to output time-base conversion. The checks sampled decoding and cannot prove every frame survived delivery from the cameras.

**Zero user-facing loss alerts.** The [83 raw motion windows](windows.csv) settled to 68 covered, 14 with uncertain join timing and one partial. No window was missing. The partial window crossed the boundary between camera 2's third and fourth files. Its estimated coverage ends at +864.1205 s and resumes at +864.1231 s. These receive-clock estimates differ by 2.612 ms. The adjacent segment sequence numbers are consecutive. The nominal frame interval there is about 40 ms. The interval alone is insufficient evidence of a lost frame. The [sidecar comparison](integrity.csv) also shows seven small within-file gap annotations for camera 2, up to 53.62 ms, versus twelve up to 18.37 ms before. Nine of ten cross-file sequence transitions could be checked directly. One lacked an edge clock. No clip boundary was omitted, but precise capture continuity at every join remains uncertain.

The two thresholds serve separate purposes.

- **Diagnostic evidence.** The [measured-clock tolerance](../../../source/coverage_map.py) is 1 ms. The [verifier](../../../source/akealens/integrity.py) records the 2.612 ms difference as `partial / video_gap` and retains the original ranges. A raw database query exposed this value during analysis.
- **Recording Integrity.** The [alert policy](../../../source/akealens/integrity_alerts.py) merges touching or overlapping absences within the same camera, epoch and episode. A partial loss requires at least 1.0 continuous second. Disjoint short absences are never added. Missing recordings and genuine verification failures remain reportable.
- **Web interface.** Both [history and anomalies](../../../source/akealens/camera_info.py) apply that policy. With the 83 windows and associated receipts copied read-only into an in-memory database, the installed report logic and [German-language template](../../../source/akealens/templates/recording_integrity.html) showed 83 covered episodes, no anomalies and no confirmed loss. The focused history detail retained the raw 0.0026 s measurement with a below-threshold explanation. The anomaly list did not contain it. The stored verdict was unchanged. These results apply only to the study windows. No tolerance or UI change was needed.

**Deployment interruption outside the trace.** The original image was retained locally and the Compose files, settings and five SQLite databases were backed up before the switch. SQLite quick checks passed. A deployment check initially requested a Docker process list without a PID column, triggering an automatic rollback after startup. The corrected check was tested before the second switch. Three stop/start boundaries have roughly 16, 12 and 16 seconds between requested recording windows on each camera. These maintenance interruptions precede the measurement and are separate from the zero reconnects in steady state. The video archive stayed in place. No full duplicate archive was created.

### Isolated motion test after the trace

The [two-camera replay](motion-test.csv) used closed real segments in private RAM directories, simultaneous synthetic motion-on, five seconds of motion and simultaneous off, with 10 s pre-roll and 45 s post-roll. Both controllers selected seven segments. Their selected start was 18.89 s before motion because selection uses whole segments. Pending followed off by 45.05 and 45.65 s. Both files reached indexed and temporary data was removed.

| Pair measurement | [Reference](../pi4-beta13/motion-test.csv) | Optimized |
|---|---:|---:|
| Child CPU-seconds | 13.95 | 7.84 |
| First assembly to last index | 7.94 s | 4.82 s |
| Approximate child peak, one core | 217% | 209% |

Child CPU decreased by about 44%. The test exercises the controller, finalizer and archive path using different live inputs in each run. It excludes physical event delivery, production audit writes and persistent disk costs.

## What changed

### [#53](https://github.com/akea-dev/akealens/issues/53) · HTTP readiness

All four [Compose variants](../../../compose.yaml) use Bash's loopback TCP support and the existing coreutils `timeout`. The probe sends an HTTP GET to `/healthz`, checks the status line for HTTP/1.0 or HTTP/1.1 200 and requires the end of the headers. The handler still executes `SELECT 1` and returns 503 on database failure. This checks HTTP and SQLite readiness. Recorder state is verified separately. The container supplies the numeric port (default 8080). The client has a three-second deadline, with the existing 30 s interval, 5 s Docker timeout, three retries and 45 s startup grace. A redirect or incomplete header fails closed.

The deployed image already contains both executables. The [alternating controls](controls.csv) used six runs per case against the same live endpoint. Median child CPU was 1.0456 s for urllib, 0.04196 s for a minimal interpreter/socket prototype and 0.00918 s for the selected probe. The prototype was a startup-cost control with a single receive. The production check handles a split response. Installing another HTTP client or maintaining a compiled binary was unnecessary. The old client launched one program. Each new check starts two small programs. Controls run inside an existing container process and omit Docker exec setup. Field totals include the execution cost charged to the exiting tasks, so the two figures differ.

An existing Compose installation must adopt the new healthcheck stanza. Updating only its image leaves the old Python command in place.

### [#54](https://github.com/akea-dev/akealens/issues/54) · One validation across publication

[Validation](../../../source/recording_validation.py) still checks the streams, plausible duration and decodability at both ends before durable publication. A successful local assembly can pass its media result to the archive worker once. The handoff requires a regular, single-link file, unchanged device, inode, size and nanosecond modification time, matching parsed metadata, a stream signature and a fresh result. An inode watch must see exactly the rename during validation and publication. This matters because the rename itself can change ctime. The archive side rechecks the post-rename ctime and link count as well as the original identity, metadata and duration bounds. Export hard links remain possible during independent background indexing.

The in-memory handoff holds at most 32 entries with a 30 s acceptance window. A restart drops all entries. Failed or partial probes, timeouts, a missing watch, extra events, expiry, replacement and a different inode cannot confer the handoff. A miss follows the normal media verification path. The optional archive index still requires matching media identity and metadata. A cross-filesystem archive copy cannot inherit the source's identity. File sync, directory sync, journal acknowledgement and recovery order remain in place.

### [#55](https://github.com/akea-dev/akealens/issues/55) · Buffer discovery

The [spool](../../../source/recording_buffer.py) reuses a disk inventory while the [Linux watch](../../../source/recorder/changes.py) is quiet and the directory identity and timestamps match. The watch starts before enumeration. A changed directory, an unexpected batch, overflow, a watch failure or an expired snapshot triggers fresh discovery. A full rescan at least every ten seconds of use bounds drift. Without a watch there is no cross-tick reuse. Each spool caches at most 4,096 disk entries and the process caches up to 4,096 parsed UTC names. Larger inventories still receive complete scans. The cached inventory contains paths, times and stat identities, never video bytes. Changed durable candidates require a fresh sync.

The RAM map is read on every call. The existing receiver still exposes only closed uploads. Discovery does not advance a high-water mark, so a late segment with an older timestamp is eligible immediately. Selection, predecessor protection, post-roll, rotation, tail readiness, pruning and the one-second controller tick retain their existing rules. Controller and assembly scans share a lock separate from the upload writer. The optimization targets local Linux filesystems with reliable change notification. Remote modification on filesystems with incomplete notifications is a reason to retain periodic reconciliation.

In a [controlled test](discovery.csv) each case started with a populated, persisted inventory. Forty quiet calls and 120 repeated selection calls with a changing event end ran without new files. The old implementation enumerated once per call. The new one required zero further scans in these short batches. The audit hook counted `os.scandir` calls. Process CPU includes selection and protection, excluding setup. See [the harness](scans.py).

| Closed segments | Quiet ms/call before → after | Repeated notifications ms/call before → after |
|---:|---:|---:|
| 5 | 0.679 → 0.133 | 0.618 → 0.110 |
| 32 | 3.718 → 0.211 | 3.122 → 0.213 |
| 300 | 27.108 → 1.689 | 27.106 → 1.661 |

The repeated calls model controller work after notification delivery. They exclude HTTP, ONVIF parsing and journal writes.

## Coordination experiment

A separate network-isolated container on the Pi read closed inputs through read-only mounts. For each camera the same ten real segments were repeated three times to exercise a roughly five-minute concat. Outputs stayed in a private tmpfs. Two passes reversed strategy order. All strategies produced identical per-camera MP4 hashes and metadata. CPU is summed child work, peak is approximate child scheduler usage in 100 ms polls, and availability is elapsed time until both archives completed. [Individual trials](coordination.csv)

| Strategy | Mean child CPU s per pair | Highest sampled child peak, one core | Mean last completion s |
|---|---:|---:|---:|
| Both immediately | 19.44 | 222.2% | 10.48 |
| Delay the second by 3 s | 18.34 | 216.5% | 12.83 |
| Serialize entire jobs | 17.84 | 111.9% | 17.50 |
| Both immediately, forced proof miss (one control) | 23.20 | 220.6% | 12.24 |

There were eight children per pair with reuse and fourteen in the fallback control. The first parallel trial overlapped other isolated testing. CPU ranges changed with trial order and host contention. Two repeats cannot establish a repeatable saving from coordination. Serialization moves the work and nearly halves the sampled peak, but adds about seven seconds to the last completion on average. A fixed delay still allowed simultaneous expensive phases. Limiting workers globally would make waiting depend on camera count and clip frequency, with more journaled input retained under load. A core-count heuristic would not measure disk throughput or arrival rate. The existing per-camera worker remains independent of the live writer. No global queue, CPU cap, stagger or new FFmpeg flags were shipped. The concat already copies streams, and dropping packet processing, timestamp directives or frame checks would require separate correctness evidence.

## Regression checks

- All 535 tests passed on Linux with Python 3.12 and the project's pinned python-kasa 0.13.0 sources. The first run found regressions for a missing legacy buffer and concurrent hard links during export. Both were fixed and the suite rerun. An older test dependency caused a separate handshake assertion. No camera authentication code changed.
- All 16 media validation and spool tests passed inside the final local ARM64 image. The Compose probe passed an isolated nondefault-port test on the Pi. Tests include a refused connection, 503, malformed and incomplete responses, a stalled endpoint, invalid ports and database unavailability.
- The suite covers concurrent cameras, late segments, interrupted uploads, changed files, symlinks, metadata, copy fallback, timeouts, recovery after process death, continuous clock changes, staging limits, VFR, shutdown, archive publication, deletion and export. A separate [equivalence check](equivalence.py) used the same seven synthetic H.264/AAC segments in both checkouts, delivering segment 4 last. All four combinations of event/continuous clips and RAM/disk buffering yielded identical MP4 hashes and parsed sidecars including coverage.
- GitHub [native image tests](https://github.com/akea-dev/akealens/actions/runs/52162858473) passed on AMD64 and ARM64. The [variable-frame-rate lab](https://github.com/akea-dev/akealens/actions/runs/52162858490) passed. No version, schema, codec, stream configuration, release tag or public image changed.

## Reproduction and limits

1. Compare [Beta 13](../pi4-beta13/README.md) with [the tested source](https://github.com/akea-dev/akealens/commit/678b205862395a44569d060592f203dc0ef893fc). The local ARM64 build used the installed Beta 13 base and replaced only the four changed runtime files. This kept Python 3.15, FFmpeg and dependencies constant. The optimized Compose check was installed separately. The release version remains Beta 13.
2. Use two physical Tapo cameras in continuous mode, 10 s target segments, 300 s target rotation, unchanged video copy, AAC mono 16 kHz, local packet copy, 400 MiB RAM buffer, existing monitoring and local storage. Keep the interface idle. Start after the recorders deliver new segments. Exclude startup and shutdown.
3. On the host, sample cgroup v2 `cpu.stat`, process and thread membership, scheduler counters, host CPU ticks, disk sectors and cgroup I/O at absolute monotonic 100 ms deadlines. Use the first 18,001 snapshots for 18,000 intervals. Divide each CPU delta in microseconds by ten times elapsed milliseconds for percent of one core and by another four for host capacity. Use nearest-rank P95 and P99. The median averages the two central values.
4. Match TASKSTATS exits to process groups using observed thread IDs, parent IDs and overlapping lifetimes. Match short probes by the container shim → timeout → Bash parent chain. In [processes.csv](processes.csv) one health row represents both tasks. Process CPU includes user and system time. Exit counters have tick granularity. Sampled threads miss work at exits and can briefly exceed one core due to skew. Use the independent cgroup total for overall comparisons.
5. Join recorder phases and filesystem events on the host clock. Match parts to renamed files by device, inode, size and nanosecond modification time. A peak period begins at 75% of one core (18.75% of the Pi) and bridges one intervening low interval. The highest 100 ms sample is distinct from the duration of the whole period. [States](states.csv) overlap. For [quiet buffer observations](buffer.csv), omit child jobs, nearby segment moves and notifications. Suppress opens within 40 ms of the observer's own count.
6. Run `python3 compare.py` in this directory to regenerate the chart and key figures from the two published traces. For the synthetic equivalence check, set `PYTHONPATH=source:tests` at each repository root and run the same `equivalence.py` with a shared, initially empty fixture directory as its only argument. Compare the two outputs. Run `scans.py` in each application image with the same interpreter settings.

The [100 ms sample table](samples.csv.gz) uses interval microseconds for columns ending in _us. Clock and duration columns are in seconds unless specified otherwise. The [receipt pairs](receipts.csv), [motion intervals](motion.csv), [background bursts](background.csv) and [segment moves](segments.csv) are relative to the first sample. The [memory table](memory.csv) uses its own nearest observation times. The [follow-up](tail.csv) joins the original trace to an overlapping collector using the same cumulative cgroup counter.

Only relative timing, ordinal camera identifiers and technical aggregates are published. Host I/O includes other services and deferred writes. Motion, audio complexity, filesystem cache, recording alignment and background work vary between separate real-world runs. The after run omitted intrusive stack sampling and added memory observation. It cannot isolate every source of CPU variation. No outage, forced reconnect or physical simultaneous motion was induced in production. Longer unattended operation, other camera counts, slow storage and other hardware remain separate validation work. Native audio, integrity evidence reuse and retention ordering remain deferred in [#51](https://github.com/akea-dev/akealens/issues/51), [#56](https://github.com/akea-dev/akealens/issues/56) and [#57](https://github.com/akea-dev/akealens/issues/57).
