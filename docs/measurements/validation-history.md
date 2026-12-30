# Historical validation notes

[Validation guide](../VALIDATION.md) · [Snapshot before the documentation reorganization](https://github.com/akea-dev/akealens/blob/776a72e7ff15c1d4d4aa7b4c4006733e711a8540/docs/VALIDATION.md)

The observations below were collected on the named platforms and revisions. Some IDs and issue numbers predate the source import, so they can refer to a different repository history. “Main”, “branch” and “current” mean the comparison at the time of the run. Where no revision was recorded, the result remains unversioned. These are historical observations, not acceptance for a later build.

| Evidence | Scope |
| --- | --- |
| [SQLite contention and playback](#stabilization-checks-on-linux-amd64) | Linux fixtures, browser and notification transport |
| [Daily export](#historical-daily-export-benchmark) | Short repeated synthetic clips and warm index |
| [Integrity and publication](#independent-integrity-checks) | Local FFmpeg fixtures, process counters and archive timing |
| [Browser layouts](#storage-and-progress-indicators) | Historical synthetic UI examples |
| [Episode and range tests](#episode-and-range-validation) | File fixtures, playback, CPU and remux measurements |
| [Shutdown and interruption](#controlled-stop-and-recorder-changes) | Simulated producer, persisted segments and restart |
| [WSL observations](#stream-observations-in-recording-integrity) | Stream samples, episode reporting and browser fixtures |
| [Early beta checklists](#beta-14-checks) | Historical test plans, including earlier install targets |

Use the [current test instructions](../VALIDATION.md#automated-tests) to exercise the checked-out revision. The commands in the old checklists record how those cases were exercised.

## Stabilization checks on Linux AMD64

The pre-change monitor at `1ce8af3` discarded accepted notifications on the first SQLite lock failure. A point audit gap means an observation could not be confirmed. It does not prove lost video. The separate observed video gap and the cause of the reported 5G failure remain unexplained.

- The health worker retains the FIFO head, up to 32 notifications within 128 total, each with at most 256 items. The existing 25 ms SQLite timeout remains. Retry delays are 50, 100, 200, 400, 800, 1000 and 1000 ms. After seven retries or a failed attempt at age five seconds, no further retry is scheduled. Scheduling can be delayed by other health work. SQLite BUSY and LOCKED including extended codes qualify only before BEGIN succeeds or after confirmed rollback. Uncertain commits are never replayed.
- The ingress gate is released during writes and backoff. Health degrades at 96 queued/in-flight notifications or a retry lasting at least one second. Overflow and permanent failures retain per-camera gap ranges for reconciliation. Disabling drains before an epoch change. Camera cutoff and close use the shared stop deadline, with three short retries for final markers. A hard kill can lose volatile state. No journal-mode change, new schema or coverage tolerance change.
- File-backed tests exercise BEGIN, shared-cache table contention (test only), rollback after a rejected second INSERT, COMMIT under a reader, two-camera ordering, exhaustion, failed gap writes, cutoff, epoch changes and unclean deadlines. The planned-interruption fixture retains Partial and Missing before recovery.
- Three alternating runs of `python tests/measure_integrity.py` against main and this branch used 72 notifications for 12 archived clips across two cameras. Median repeated-motion results follow. Python peak measures traced allocations during this phase. Logical writes exclude physical flash activity. Both versions covered all 12 episodes, stored 72 notifications, and issued no disabled-monitor writes.

| Measure | Main | Branch |
| --- | ---: | ---: |
| CPU, ms | 29.574 | 30.239 |
| Elapsed, ms | 29.591 | 30.236 |
| Peak traced KiB | 52.1 | 52.3 |
| Submit p95, µs | 68.6 | 68.9 |
| Logical bytes written | 1,056,920 | 1,056,920 |
| Transactions / write statements | 14 / 267 | 14 / 267 |

A separate single loopback burst submitted 64 synthetic ONVIF HTTP notifications to two camera contexts. An independent writer held BEGIN IMMEDIATE for 250 ms. Drain started after two receipts and resumed after release. Main saved 62 with two audit gaps. The branch saved 64 with no gaps. Peak pending counts at release were 62 and 64. HTTP p95 was 1.61 and 1.89 ms. Drain finished about 5 and 6 ms after release. These are illustrative timings under concurrent fixture load, not Pi capacity estimates.

Chromium 149 played 120 frames through two joins with no post-start waiting and sought to 3.5 seconds. The old player ended early at 1× when a successor appeared late. At 8× the decoder could stall before the exact end. The revised `python tests/episode_browser.py` resumed at both rates. At an open tail allow 12 seconds for a timeline refresh, or up to 30 minutes plus 30 seconds while activity confirms the episode. No provisional video is served. Concurrent camera, assembly and index tests used independent fixtures. A three-file authenticated export selected seconds 3–15 and returned 2–16 with all 280 expected decoded frames in order.

The HTTP cache test seeds legacy HTML and JavaScript, reloads normally and advances a long-lived tab through a simulated deployment. Chromium mocks cover direct/relay switches, foreground return, late answers, failed probes, 486 and HLS recovery. Test real mobile and mTLS paths as described in the [TURN guide](../../TURN-SETUP.md). Physical Pi 4, Tapo, flash wear, actual mobile handoffs, extended power-cut and sustained combined workloads still require field acceptance.

## Historical daily export benchmark

Measurements on Linux x86-64 (AMD EPYC VM, FFmpeg 7.1.6, temporary local filesystem), with 320 independent 6-second H.264/AAC files at 320×180. These are repeated synthetic clips totaling about 80 MB. Preparation ends when the final FFmpeg remux starts. The warm run used a fresh export manager with the same persistent index.

| Preparation path | Preparation | Full export | ffprobe starts | FFmpeg starts |
| --- | ---: | ---: | ---: | ---: |
| Previous code at `fddd87d`, uncached | 84.04 s | 85.04 s | 640 | 641 |
| Current code, empty index | 62.79 s | 63.54 s | 320 | 641 |
| Current code, populated index after reopening | 0.074 s | 0.83 s | 0 | 1 |

In three separate remuxes each, median time was about 0.73 s with `+faststart` and 0.65 s without. Both produced the same output size. The default keeps the MP4 index at the start for progressive playback. Pi 4, slow external disks and real camera archives can have different timings. Measure the FFmpeg phase there before deciding whether the extra file pass matters.

## Independent integrity checks

The fault tests send ONVIF notifications through the authenticated callback and inject recorder-only faults. The verifier finds missing video when the recorder rejects both C210 motion sources, loses an individual event, selects the wrong recording eligibility or motion source, crashes, or returns clip success without producing media. Separate tests use actual fragmented video to exercise missing pre-roll and post-roll, internal gaps, the wrong camera, corruption, offline storage, late indexing and intentional removal. The audit ledger survives a verifier transaction failure, then reconciles after recovery. Overflow, malformed notifications and unavailable audit storage surface as audit gaps. Live toggling preserves three playable episodes across enabled and disabled periods and resumes with a clean observation state. Migration tests preserve the earlier ledger and verdicts. Browser tests exercise the switch location at mobile and desktop widths, both themes and all eight languages. Request tests verify administrator permissions and CSRF.

Measure the audit path on a Linux development machine with FFmpeg and FFprobe installed:

```sh
python tests/measure_integrity.py
```

Example x86-64 Linux fixture run with Python 3.12, SQLite 3.53.1 and FFmpeg 7.1.6. Idle simulates ten one-minute reconciliation intervals. The repeated-motion workload delivers 72 notifications from two cameras in six batches and checks 12 clips already published by the recorder. Time and Python allocation peaks include measurement instrumentation. The same 12 validated clips remained byte-for-byte intact in both runs.

| Workload | Monitoring | CPU time | Peak temporary Python allocations | Integrity write transactions | Write syscall bytes | Media checks | Ingress p95 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Idle | Enabled | 2.5 ms | 7.0 KiB | 2 | 33,848 | 0 | — |
| Idle | Disabled | 0.03 ms | 0.1 KiB | 0 | 0 | 0 | — |
| Repeated motion | Enabled | 48.4 ms | 52.0 KiB | 14 | 1,056,920 | 12 | 112 µs |
| Repeated motion | Disabled | 0.24 ms | 2.8 KiB | 0 | 0 | 0 | 0.9 µs |

The fixture reports Linux process write syscall bytes, including SQLite page and journal writes. The filesystem reported zero process writeback bytes in this run. These measurements do not estimate SD-card writes or total service memory. The idle transactions are sparse observation checkpoints and retention bookkeeping. Measure CPU, resident memory and storage writes during actual recording on a Pi with the intended disk or SD card before estimating field savings. The monitor shares the local transport, receipt clock, storage and validated timeline evidence. A common failure can limit both the recording and the available verification evidence. A stale monitor heartbeat can only delimit unexpected downtime approximately.

## Recording publication latency

The lifecycle regression checks two concurrent cameras with real fragmented MP4 inputs, including RAM staging and disk fallback. It verifies that archive publication waits for durable journal acknowledgement, catches a wake-up that arrives during publication, and retries after archive lock contention. Timeline tests cover delayed indexing, unchanged archive revisions, per-camera permissions, and replacement of provisional markers while the live stream continues. Recorded timings are for synthetic fixtures, with Raspberry Pi storage and physical cameras still to verify.

In a local x86-64 comparison, two recorder controllers used generated 1080p fragmented MP4. One used RAM staging and the other fell back to disk. Each had 300 indexed clips in its archive. The test completed the clips just after the workers' initial scan and polled the Timeline API every 10 seconds. The previous 60-second scheduler took 56–58 s from durable journal acknowledgement to archive publication and 66–67 s to a playable API response. The new scheduler took 1.1 s and 7.0–7.2 s respectively. An additional initial API check saw both provisional events after about 1.2 s. The API timings exclude browser rendering.

In that run, combined process and child CPU time was 9.77 s before and 7.81 s after. Peak Python RSS was about 59 MiB in both runs. Logical process I/O was about 8.6 MB read and 2.1 MB written in both runs. The test stopped making requests for each clip after it appeared. These figures include the polling work and are specific to one fixture run. Physical disk I/O and recording capacity on a Raspberry Pi were not measured.

## Storage and progress indicators

The [light](../screenshots/storage.webp) and [dark](../screenshots/storage-dark.webp) views show the
disk and camera meters in both themes. The camera percentages use the total
recording size, while the separate disk meter uses filesystem capacity.
Benchmark and export bars use native progress elements. Export can show an
indeterminate phase and respects the browser’s reduced-motion preference.
Timeline ranges, seek sliders and status badges retain their own styles.

## Desktop live layout

Chromium at 100% zoom moved the top of the player from 112 px to 62 px.
In a 1920 × 945 browser viewport, a 16:9 picture increased from approximately
941 px to 1092 px wide. In a 1920 × 1080 viewport it reached the 1100 px
available in the player column. The full timeline canvas remained visible
in both examples. Conditional status labels and long camera names were
checked in all eight languages at widths from 320 to 1920 px. Calendar
navigation, the menu and browser fullscreen were exercised with a mocked
live stream.

## Episode and range validation

The accelerated controller test simulates two hours at 25, 60, 300 and 1800 seconds, then 25 hours at 25 seconds. Its clock, segment directory, assembly worker and journal writes are synthetic. A separate real fixture compares decoded frame hashes across variable keyframe cuts and checks increasing audio timestamps. The outward range tests compare ordered audio and video packet hashes, including AAC samples straddling keyframes. An authenticated two-file fixture checks both old align values and the absent flag, a 10-second gap, a 12-second output, job ownership and deletion after export. The browser fixture presented 120 frames over two transitions in Chrome for Testing 151 on Linux x86-64, with no waiting event after startup. Seeking to 3.5 seconds succeeded.

A 60-second paced replay fed two controller and archive workers with 720p H.264/AAC segments at five-second intervals. At the 25-second setting each camera had one indexed part by the 35-second sample, two by the 60-second sample and three after draining. Each camera had a distinct episode ID and one terminal part. The run used file fixtures, without RTSP transport or physical cameras.

### Resource comparison

Three alternating local runs of the base commit 3894774 and the branch used the same 60-second 1280×720 20 fps fixture twice. Each run wrote four MP4s from 24 closed segments, validated them, then explicitly exported all four through the stream-copy core with uncached signature preparation. Values are medians. CPU sums the parent and completed children. Peak RSS is the larger per-process high-water mark. File sizes measure logical media written. The filesystem did not report usable physical write counters.

| Measurement | Base | Episode build |
| --- | ---: | ---: |
| Assembly and validation elapsed | 2.145 s | 2.199 s |
| Assembly CPU | 2.126 s | 2.191 s |
| Assembly peak RSS | 48,692 KiB | 49,224 KiB |
| Finalized media | 36,993,310 bytes | 36,994,190 bytes |
| Export preparation | 0.350 s | 0.398 s |
| Export core elapsed, including preparation | 0.741 s | 0.734 s |

These measurements exclude camera ingest, web job overhead, optional cuts and final download validation. No episode-wide output is built during recording. The export still limits a job to 3000 inputs and bounds keyframe searches to 1000 packets per edge and 32 cuts per job. Group mutations fail closed above 10,000 parts or with unresolved internal holes. The timeline uses the existing calendar-day cache. Long days with many small files can still be expensive on a cache miss.

### Outward export measurements

On Linux AMD64, three local runs per revision used 240 hardlinks to a 30-second 160×120 H.264/AAC fixture with cached signatures and a two-hour total. Median stream-copy core elapsed was 2.73 s before and 2.78 s after, process plus child CPU 2.91 and 3.19 s, maximum per-process RSS 56,840 and 56,868 KiB. Both produced 335,034,117 bytes. This measures the unchanged full-file path under variable host load. It excludes index queries, optional cuts and download validation. Physical I/O counters returned zero and are unusable.

A matched segment suffix and prefix permit an internal join only at the exact shared boundary. Unresolved overlap is flagged. Cameras supply whole-second anchors. Subsecond presentation times describe the media clock. Test variable GOPs and audio on a real camera before relying on wall-clock precision. No Pi measurements were made.

### Remaining checks

- Repeat on Raspberry Pi 4 ARM64 with actual Tapo audio, variable GOPs, power loss, reconnects, RAM pressure and disk fallback. Measure physical writes and the oldest pending part under concurrent export.
- Verify Safari/iOS and real speakers. Frame counts and increasing audio timestamps do not establish sample-perfect AAC continuity. Browser fallback, an explicit seek, a format change or a real recording gap can interrupt playback.
- Segment filenames give whole-second UTC anchors. Sample timing refines duration within each segment. Independent subsecond UTC at the camera cannot be reconstructed from this input. Legacy clips may lack overlap evidence. Do not use this export as a frame-exact forensic time source.

## Controlled stop and recorder changes

Local Linux x86-64 observations with simulated input:

- An idle worker stopped in about 1 ms. Two workers receiving six paced H.264/AAC segments each under sustained motion stopped together in 30.77 seconds. Both archived outputs decoded with FFmpeg using `-xerror`. Six idle Waitress launches received two SIGTERMs 2 ms apart. Each exited successfully with a closed observation epoch in 34–66 ms.
- Three alternating runs before and after the stop changes assembled and published two synthetic 30-second 1280×720 clips alongside a 60-second stream-copy export. Median elapsed time was 0.835 and 0.787 seconds, combined process and child CPU time 1.855 and 1.769 seconds, and the larger parent or child peak RSS 49,088 and 49,076 KiB. Media output totalled 37,138,066 bytes in each run. The source files were hard-linked and cached. These small differences do not establish a speed improvement. Physical disk counters were unavailable.

Additional process fault checks used disposable local directories, two persisted H.264/AAC segments and a simulated producer. With the RAM path both enabled and disabled, SIGKILL after durable staging during motion, immediately before publication and just after atomic publication produced one decodable archive file per restart with the same episode ID in all six runs. This tests process death with the filesystem intact. Unsynced data and the host page cache behave differently on power loss.

## Stream observations in Recording Integrity

WSL example, one run per mode, not a resource budget. Normal capture
without/with diagnostics used 0.141/0.167 Python CPU seconds, 48,244/48,456
KiB peak RSS and 1,984/1,984 output blocks. End-of-motion to publication
was 8.214/9.013 s with 11/12 segments. These counters exclude child CPU
and include the test harness. Different wall-clock alignment and segment
counts preclude attributing the latency difference to diagnostics.

In two concurrent isolated workers with indexing, an induced outage had
an 11.8 s gap, a restart and late segment, 348 selected and assembled
video samples. Rotation produced three parts with 90/90 samples for
the final part. Chromium decoded 120 frames across two transitions and
resumed growing playback at 1× and 8×. The browser used its own fixture.
Still validate a shared application under sustained CPU/storage pressure,
physical cameras, source-selection omissions and Pi 4 resource limits.

## Episode reporting

WSL SQLite example with 500 episodes, 30,000 receipts and five incidents
returned the first problem page in 104 ms. This is a synthetic sample.
See the [planned interruption](../screenshots/integrity-after-planned.png),
[healthy](../screenshots/integrity-after-healthy.png),
[unexplained](../screenshots/integrity-after-unexpected.png) and
[technical](../screenshots/integrity-after-advanced.png) examples.

## Navigation and playback checks

Users occupy separate rows. Language menus keep the native names in fixed order
(Deutsch, English, Español, Français, Italiano, Русский, ไทย, 简体中文).
Settings show limits with explanations behind help. Disabling range exports
leaves authorized individual downloads available. Capacity estimates are
workload-dependent and should be repeated after adding cameras.

Wheel over the timeline or pinch to zoom to one minute. Drag to pan.
A preset recenters on the cursor. The live clock extrapolates from the existing
server poll using monotonic time and stops showing time when playback stalls
or the sample expires. Archive time still follows playback.
Compare [users](../screenshots/users-mobile.png), [settings](../screenshots/settings-desktop.png),
[capacity](../screenshots/capacity-mobile.png) and [timeline](../screenshots/timeline-desktop.png).
These are synthetic fixtures. Check physical iOS and Android gestures separately.

## Early beta regression plans

### Beta 14 checks

- On two sites, verify [pairing and network routes](../FEDERATION.md), delayed discovery, restricted users, concurrent playback, microphone permissions, archive range requests, revocation and recovery from an unreachable site. Verify local recording continues with the peer offline.
- Run `GO2RTC=/path/to/go2rtc bash tests/federation/run.sh` on a Linux host with user and network namespaces, FFmpeg, iproute2, Python dependencies and Playwright Chromium. The isolated test sends synthetic video and silent PCMA and checks shared producers and teardown.
- Exercise both [configuration backup](../BACKUPS.md) formats, SMB failures, retention, invalid imports and recovery on isolated working copies. Always retain the stopped snapshot. Check access and clip continuity after review.
- Follow the [Home Assistant test report](../HA-VALIDATION.md) and repeat the measurements with local hardware. Include alert transitions, a disconnected HA host, two simultaneous viewers and loss of permissions during use.

### Beta 13 checks

- Refresh an unchanged timeline, then change its access scope. Check independent File View tabs, expiry and resource limits.
- Open two different live cameras at once. Revoke a session while an offer is in flight. Confirm unchanged inherited local and Tapo credentials preserve live sessions and changed defaults revoke affected peers.
- Exercise export preflight at the file-count and free-space limits. Revalidate restored entries and check each recording appears once in the export.
- Check the login page, disabled camera retries, section links, recording mode and inherited values on desktop and mobile. Recheck the Beta 12 cases below.

### Beta 12 checks

- Exercise a quiet continuous recording across forward and backward recorder clock corrections. Use injected clocks and verify output on both sides. Test graceful shutdown and recovery separately.
- Restore a stopped copy to new inodes, start with restricted access, rebuild the index and check direct playback, previews, export and timeline visibility with a regular test account. Verify an administrator can explicitly reconcile a restored clip.
- Reapply inherited local credentials without changing them. Verify enabled cameras remain active. A real credential change still requires a fresh test.
- Compare the timeline and recording action time ranges for receive, RTP and estimated clocks.

Run the regression and RTSP jobs with Python 3.15. The native image tests also compare decoded video frames and archive metadata using the FFmpeg executable shipped on each platform. Keep both CSV end-time conventions covered. Test a dropped frame on a stable grid separately from timing jitter with a short sample at a join. The one-second loss alarm threshold stays unchanged.

The temporary CA certificates for the TLS tests must have critical key usage for certificate and CRL signing. Keep strict client verification enabled.

### Beta 11 checks

- Use two signed-in devices to test single-session and other-session revocation, logout, password change and expiry. Check live media and talkback as well as open archive and export responses. Confirm that another account cannot revoke the viewer. Verify a fresh connection from a permitted account and continuous recording during the gateway restart.
- Test fragmented ONVIF responses without Content-Length. The complete reply including headers must fit in 2 MiB. The socket timeout covers the whole exchange. Check that malformed declarations, an oversized reply and a delayed final read fail cleanly.
- Simulate a stalled FFmpeg startup with old segments present, a subsequent stall, low disk space and an interrupted retry. Check both HD and SD profiles, audio and emergency HLS after the gateway update.
- Run native fresh installs and upgrades from Betas 7 through 10. Check the component report and both platform inventories before promotion. Keep physical camera, NAS and mobile field results separate from synthetic checks.
