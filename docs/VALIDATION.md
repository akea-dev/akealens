# Validation and field acceptance

See the [December 16, 2026 reliability audit](AUDIT-2026-12-16.md) for the WSL recording experiments, reproduction evidence and stabilization backlog.

[Installation](INSTALLATION.md) · [Remote access and security tests](../TURN-SETUP.md) · [Update/rollback](../UPDATE.md)

## Beta 14 checks

- On two sites, verify [pairing and network routes](FEDERATION.md), delayed discovery, restricted users, concurrent playback, microphone permissions, archive range requests, revocation and recovery from an unreachable site. Verify local recording continues with the peer offline.
- Run `GO2RTC=/path/to/go2rtc bash tests/federation/run.sh` on a Linux host with user and network namespaces, FFmpeg, iproute2, Python dependencies and Playwright Chromium. The isolated test sends synthetic video and silent PCMA and checks shared producers and teardown.
- Exercise both [configuration backup](BACKUPS.md) formats, SMB failures, retention, invalid imports and recovery on isolated working copies. Always retain the stopped snapshot. Check access and clip continuity after review.
- Follow the [Home Assistant test report](HA-VALIDATION.md) and repeat the measurements with local hardware. Include alert transitions, a disconnected HA host, two simultaneous viewers and loss of permissions during use.

## Beta 13 checks

- Refresh an unchanged timeline, then change its access scope. Check independent File View tabs, expiry and resource limits.
- Open two different live cameras at once. Revoke a session while an offer is in flight. Confirm unchanged inherited local and Tapo credentials preserve live sessions and changed defaults revoke affected peers.
- Exercise export preflight at the file-count and free-space limits. Revalidate restored entries and check each recording appears once in the export.
- Check the login page, disabled camera retries, section links, recording mode and inherited values on desktop and mobile. Recheck the Beta 12 cases below.

## Beta 12 checks

- Exercise a quiet continuous recording across forward and backward recorder clock corrections. Use injected clocks and verify output on both sides. Test graceful shutdown and recovery separately.
- Restore a stopped copy to new inodes, start with restricted access, rebuild the index and check direct playback, previews, export and timeline visibility with a regular test account. Verify an administrator can explicitly reconcile a restored clip.
- Reapply inherited local credentials without changing them. Verify enabled cameras remain active. A real credential change still requires a fresh test.
- Compare the timeline and recording action time ranges for receive, RTP and estimated clocks.

Run the regression and RTSP jobs with Python 3.15. The native image tests also compare decoded video frames and archive metadata using the FFmpeg executable shipped on each platform. Keep both CSV end-time conventions covered. Test a dropped frame on a stable grid separately from timing jitter with a short sample at a join. The one-second loss alarm threshold stays unchanged.

The temporary CA certificates for the TLS tests must have critical key usage for certificate and CRL signing. Keep strict client verification enabled.

## Beta 11 checks

- Use two signed-in devices to test single-session and other-session revocation, logout, password change and expiry. Check live media and talkback as well as open archive and export responses. Confirm that another account cannot revoke the viewer. Verify a fresh connection from a permitted account and continuous recording during the gateway restart.
- Test fragmented ONVIF responses without Content-Length. The complete reply including headers must fit in 2 MiB. The socket timeout covers the whole exchange. Check that malformed declarations, an oversized reply and a delayed final read fail cleanly.
- Simulate a stalled FFmpeg startup with old segments present, a subsequent stall, low disk space and an interrupted retry. Check both HD and SD profiles, audio and emergency HLS after the gateway update.
- Run native fresh installs and upgrades from Betas 7 through 10. Check the component report and both platform inventories before promotion. Keep physical camera, NAS and mobile field results separate from synthetic checks.

## Reading the evidence

The installation guides describe the shipped defaults. Measurements in this document describe the stated test setup and revision. Earlier issue numbers, branch names and short commit IDs refer to development before the source-only import. Keep comparisons tied to their original hardware, workload and build.

- [Live video and recovery](LIVE-STREAMING.md) · [HLS measurements](HLS-VALIDATION.md)
- [Timeline clocks](TIMELINE-CLOCK.md) · [Variable frame rate lab](../tests/rtsp/VFR.md)
- [Diagnostics measurements](DIAGNOSTICS-VALIDATION.md) · [Recording Integrity overview benchmark](recording-overview-performance.md)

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

The HTTP cache test seeds legacy HTML and JavaScript, reloads normally and advances a long-lived tab through a simulated deployment. Chromium mocks cover direct/relay switches, foreground return, late answers, failed probes, 486 and HLS recovery. Test real mobile and mTLS paths as described in the [TURN guide](../TURN-SETUP.md). Physical Pi 4, Tapo, flash wear, actual mobile handoffs, extended power-cut and sustained combined workloads still require field acceptance.

## Settings edits

The camera editor allows switching panels while a save is in flight. Inputs across the same editor remain unavailable until the next page loads. Cancellation and failure restore the previous enabled controls and keep any draft in the page. Run `test_camera_save_race` for delayed responses on desktop and touch with the real update handler.

The General, Advanced and Diagnostic settings forms only change submitted fields. The browser sends an explicit zero when switching a checkbox off. Closing an open section keeps edits in scope. Disabled or hidden options keep their stored values. A reset applies to the selected tab, including inactive options. Unchanged values retain their original source, including explicit overrides equal to an installation default. Existing clients can send partial save requests. Resets require exactly one current revision, including the editor's ordered field list. A missing or stale revision returns the administrator to the current form without changing settings or starting an impact review. To check an upgrade with a surviving browser session, extract `git archive 50f6548 source` into a temporary directory and run `python tests/settings_upgrade.py /path/to/extracted/source`. Reload old browser tabs to pick up the revision check and explicit checkbox handling. Changes that affect storage or interrupt recording still require a fresh impact review.

For regression checks use `test_scoped_settings_updates` and `test_diagnostic_partial_edit` in `tests/test_admin_overview.py`. Test both the original tab and a second administrator's stale tab. Verify an independent reload from disk, disabled fields, deliberate off and zero values, invalid segment lengths, cancellation and changed storage risk. The settings file and the SQLite integrity epoch are separate stores. If the epoch update fails, the handler restores the saved settings file before reconfiguring diagnostics. A hard shutdown between the two writes can still require checking both settings.

## Automated tests

Use Python 3.15, FFmpeg/ffprobe, and Chromium/Playwright:

```sh
python -m pip install -c source/constraints.txt -r source/requirements.txt -r source/requirements-camera.txt playwright
python -m playwright install --with-deps chromium
python -m unittest discover -s tests
python tests/camera_wording.py
TEST_LANG=th TEST_ROLE=user TEST_MOBILE=1 python tests/test_browser_mock.py
TEST_TURN=1 TEST_LANG=en TEST_ROLE=user TEST_MOBILE=1 python tests/test_browser_mock.py
```

Playwright uses its installed Chromium by default. To use a working system Chromium instead, set `CHROMIUM_EXECUTABLE=/path/to/chromium`. UI strings live in `source/akealens/locales/`. Keep all eight catalogs and their format placeholders in sync.

The regression suite covers archive lifecycle, invalid media and crash recovery,
unattended publication/index recovery and deletion races, role/CSRF protection,
login sessions, recording, persistent export validation and subprocess counts, camera local
API (Legacy/TPAP/KLAP), proxy HTTPS/TURN, eight locale catalogs and responsive
browser behavior. Browser mocks do not send actual camera or TURN packets.

The [image workflow](../.github/workflows/image-smoke.yml) runs on pull requests and manual dispatch. It builds the independent image for
native AMD64 and ARM64, tests fresh and upgraded fixtures, authenticated
HTTP/media, bounded tmpfs recording with an isolated RTSP publisher, restart/SIGTERM,
dependency versions and coturn/private relay. The [shared action](../.github/actions/check-upgrades/action.yml) runs on both native candidates and again on the [public images](../.github/workflows/publish.yml) after promotion. Each upgrade seeds an isolated volume with historical application sources inside the image under test. The candidate starts on that data, verifies the fixture, restarts and verifies it again. This exercises data compatibility with the candidate's dependencies. A full deployment rehearsal with the original image and a stopped snapshot remains a separate test.

Use clean checkouts of [RC1](https://github.com/akea-dev/akealens/commit/143db58feea967b683251cbc0bf97a0688081c1a) and [1.0.0](https://github.com/akea-dev/akealens/commit/25c3136217dc1283f822d94709b885669778e048) for local cross-version tests. Both use schema 27, but motion journal handling differs. Add the previous stable release when distinct.
Run container checks locally on an isolated Docker host:

```sh
docker build --pull --no-cache -t akealens:smoke -f Dockerfile ./source
bash tests/image/smoke.sh
bash tests/image/smoke.sh /path/to/v1.0.0-rc.1/source
bash tests/image/smoke.sh /path/to/v1.0.0/source
bash tests/image/turn_smoke.sh
bash tests/image/shared_proxy_smoke.sh
python tests/image/single_proxy_smoke.py  # Linux, Docker, OpenSSL and HTTP/2-enabled curl
sh tests/image/media.sh
```

The single-proxy test uses Traefik 3.8.3 with disposable certificates and loopback listeners. It checks TLS 1.2/1.3, HTTP/1.1 and HTTP/2, certificate rejection, SNI/Host mismatches, both marker headers, app login, remote-only credentials, TLS-option conflicts, missing options and the UDP port conflict with HTTP/3. You can run it without Docker using `--traefik-binary /path/to/traefik`.

No check needs production data or public ports. Review the PR's actual CI
results; presence of a test is not proof that it ran successfully. Image builds
install HLS.js 1.7.5 with integrity checking, go2rtc 1.11.0 from the pinned
stage and the separate local camera client environment (requests, PyCryptodome,
python-kasa; no pytapo distribution). Keep constraints and both native platform
checks together when updating dependencies. See
[third-party notices](../THIRD_PARTY_NOTICES.md) for the release inventory.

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

Run `test_export_index`, `test_recording_deletion` and
`test_assembly_capacity`. Check the HTTP export and hide paths while an
assembly owns a slot. No preparation should occur for an invalidated job.
Compare export time as well as publication time under the same motion waves
in the [Pi 4 comparison](PI4-CAPACITY.md).

## Historical daily export benchmark

Measurements on Linux x86-64 (AMD EPYC VM, FFmpeg 7.1.6, temporary local filesystem), with 320 independent 6-second H.264/AAC files at 320×180. These are repeated synthetic clips totaling about 80 MB. Preparation ends when the final FFmpeg remux starts. The warm run used a fresh export manager with the same persistent index.

| Preparation path | Preparation | Full export | ffprobe starts | FFmpeg starts |
| --- | ---: | ---: | ---: | ---: |
| Previous code at `fddd87d`, uncached | 84.04 s | 85.04 s | 640 | 641 |
| Current code, empty index | 62.79 s | 63.54 s | 320 | 641 |
| Current code, populated index after reopening | 0.074 s | 0.83 s | 0 | 1 |

In three separate remuxes each, median time was about 0.73 s with `+faststart` and 0.65 s without. Both produced the same output size. The default keeps the MP4 index at the start for progressive playback. Pi 4, slow external disks and real camera archives can have different timings. Measure the FFmpeg phase there before deciding whether the extra file pass matters.

## Physical Raspberry Pi and camera acceptance

The project has been field-tested with **Tapo C200** and **Tapo C210** cameras. The Raspberry Pi 4 with 64-bit Linux is a tested host. Results depend on hardware revision, firmware, camera configuration and network conditions.

See [camera compatibility](../COMPATIBILITY.md) for results by model, hardware revision and feature. [Share a result](../COMPATIBILITY.md#community-reports) from any part of this checklist.

| Model | What to check on your installation |
| --- | --- |
| C200 | Read back changes to motion sensitivity. Some firmware returned 80 after requests for 90 or 100. |
| C210 | Trigger two separate events. Check the timeline and the end of each clip, especially when a person detection remains active after motion ends. |

The [motion policy checks](#motion-policy-on-tapo-c200-and-c210) describe the physical test procedure. The automated [C210 event replay](../tests/test_settings_motion.py) and [recording regression](../tests/test_recording_integrity.py) use controlled input. They cover stale person state and repeated or reversed camera timestamps. They cannot establish support for every firmware, detection type or talkback configuration.

Use the checklist below for each deployment or upgrade. Enable Recording Integrity before any check that relies on it. Record unsupported features separately.

Use an isolated 64-bit Pi with a test camera, or follow the update guide on
a protected installation. Record commit, architecture, camera/firmware,
browser and pass/fail; do not include credentials or unredacted logs.

- [ ] Existing login, encryption keys, settings, camera IDs, archive and pending clips survive upgrade/restart.
- [ ] RTSP video+audio, separate motion/person events, pre/post-roll, long and midnight events; RTSP stall/reconnect, archive errors, sustained CPU/memory and disk reserve.
- [ ] Leave the UI closed while recording several clips. Confirm the first archive visit shows new recordings without bulk revalidation, and repeat after a restart; monitor CPU and disk activity.
- [ ] Corrupt/truncated clips do not block healthy playback/export or paint the future; admin can remove a test corrupt clip without affecting neighbours. Check the compact trash dialog at desktop/mobile widths, global hide, restart, restore, explicit permanent-deletion confirmation and stale link rejection with disposable clips and both roles.
- [ ] Compare Python CPU on the Pi during playback and seeking, then while polling a historical day with a populated index. Include a day with a known invalid clip. Check that an unchanged timeline response reuses its revision, and revoke camera or session access during a slow download to confirm that the response stops after buffered bytes.
- [ ] Export a populated day with several minutes of real clips. Confirm the preparation count, changing FFmpeg merge percentage and that the download becomes available after finalization.
- [ ] HD/SD WebRTC, HLS fallback/recovery, PTZ/inversion, independent camera audio and talkback including Safari; verify audible talkback and release of the camera backchannel.
- [ ] Run Diagnostics and verified read/write of supported camera controls. Test motion/person levels 5, 8, 9, 10 (API 50, 80, 90, 100), then restore original values. Previous C200 firmware observations normalized 90/100 to 80; report actual readback rather than assuming a universal mapping. Do not deliberately trigger lockout or guess passwords. Repeat on other available models.
- [ ] Verify ONVIF webhook, volume permissions and recording after graceful restart.
- [ ] On an affected C210, trigger two separate motion episodes after update. Confirm both are playable on the timeline, align with Akealens receipt time, and are marked Covered after complete footage is archived. Repeat in People only mode with a person detection during motion.
- [ ] Compare idle storage writes using the same two cameras with the RAM buffer on and off. Trigger simultaneous motion and a longer event. Check that pre-roll, motion and post-roll can be replayed and that persistence starts before motion ends.
- [ ] On disposable media, interrupt the test container during an event. Restart it and check for one playable recovered clip with interruption metadata. Repeat the restart. A process/container test cannot verify power-cut durability on the physical storage device.
- [ ] On a Pi 4 with two enabled cameras, run Quick and Full at 1080p and 1440p with the deployed recording windows and RAM buffer. Record the passed stages, CPU mean/p95, quota throttling, temperature, available memory, I/O latency, buffer fallbacks, backlog and archived clips for every stage. Compare with disk buffering when appropriate.
- [ ] Trigger ordinary motion on each enabled camera during the test. Check that the real clips contain pre-roll, motion and post-roll. Verify that a skipped count is tested only after the synthetic load has stopped and production clips keep advancing. Use disposable media for cancel, restart or interrupted-test scenarios. Afterward confirm workspace cleanup and that both resolutions retain their own result.

## Remote acceptance (when enabled)

Follow the [remote setup checklist](../TURN-SETUP.md#validation-checklist)
for the exact topology. On Android/Chrome, iOS/Safari and desktop, test
HTTPS server certificate, missing/untrusted/valid client certificates,
application login, selected UDP relay, inbound audio/video, remote microphone,
blocked UDP fallback/recovery and reconnect. Check simultaneous sessions and
LAN playback. If shared hostname is configured, switch between private Wi-Fi
and mobile data with the same URL and check direct vs relay-only media, local
credential refusal, spoofed ingress headers, same-host TLS isolation and
firewall/IPv6 rules. Recreate proxies and check the reserved IP.

The earlier field setup demonstrated mobile mTLS, login and WebRTC. The single-DNS-name TURN variant still needs validation on a real external network with a physical camera. Confirm only the browser media functions actually tested in Diagnostics.

## Camera permissions and credentials

- With two cameras and a regular user, remove access to one camera while it is playing. Check the camera list and profile, then reuse the timeline, preview, archive, export, live, PTZ and talkback links. A download in progress stops serving when access is lost. Bytes already delivered or buffered by the HTTP transport remain in the client or transport buffer.
- Check deactivation with active browser sessions. Akealens uses gateway-wide WebRTC revocation for HTTP SDP peers. Akealens restarts the gateway when an affected viewer has negotiated a session. Other WebRTC viewers may need to reconnect. HLS playlists and segments recheck access with each request.
- Check that new cameras appear for restricted users, and that camera deletion warns if a user would lose their last accessible camera. Promotion clears exclusions. The browser and database prevent manual exclusion of the last available camera.
- Test credential defaults with both inherited and independent local/Tapo credentials. Rotate each default and check that only inheriting cameras receive the effective credentials. Camera IP, archive paths and IDs should remain the same. Check Tapo API and talkback separately from the RTSP/ONVIF connection.
- Tapo API calls happen on demand. Explicit login failures (including `-40411`, `-1501` and `1111`) stop the operation. Device lockout responses such as `-40404` use `sec_left` when provided. Akealens uses a 15-minute hold when the camera reports a lockout without a duration, and a 30-second hold after an explicit authentication failure. These are application intervals. The device can stay locked longer. Check its state before choosing to test again. Legacy, TPAP and KLAP differ across firmware. The TPAP compatibility path can use alternate encodings of the same supplied password, and KLAP version detection compares challenge responses before sending proof for the configured credentials. Akealens does not try other cameras' passwords.
- The retry state applies to the resolved camera IPv4 address and survives an application restart. A device-wide lockout blocks both authentication methods for that address. Shared TP-Link account lockouts spanning independent camera IPs remain firmware-dependent and have not been verified. Use the recorded fixture responses to test lockout handling and avoid deliberately locking a physical camera.

### Continuous diagnostics

Automated coverage exercises Linux and cgroup memory admission, anonymous overflow, unavailable optional telemetry, passive camera health and persistent transitions. Recording integrity uses actual FFmpeg-generated video to check internal gaps, unrelated-camera footage, and recovery after late footage. Browser fixtures exercise mobile and desktop layouts and the supported translations. Check each camera and firmware combination, external WAN talkback, SD-card performance and host sensor permissions on the target installation.

Fragmented MP4 coverage tests exercise the recorder’s production stream-copy and muxer settings with deterministic file input. They compare video timing with FFprobe, exercise truncated fragments, and trace RAM and disk segments through archive validation and index reconciliation. For deployment verification, trigger motion on each camera and wait for archiving and integrity reconciliation. Confirm the new clip has segment timing and that an episode with complete footage is marked Covered. Existing clips without source timing can remain Unknown.

Akealens timestamps an ONVIF notification once on receipt. The recorder and audit consume observations in receipt order, even when they share the same time. Local wall time places recordings alongside the buffered segments, and a local monotonic clock drives timeouts. Camera event timestamps are ignored. The automated C210 regression replays repeated and reversed timestamps on both motion topics, then verifies that two distinct clips are archived, playable from the timeline and Covered in Recording Integrity. Legacy camera timestamps remain in historical database rows and are excluded from the current report.

### Independent integrity checks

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

### Recording publication latency

The lifecycle regression checks two concurrent cameras with real fragmented MP4 inputs, including RAM staging and disk fallback. It verifies that archive publication waits for durable journal acknowledgement, catches a wake-up that arrives during publication, and retries after archive lock contention. Timeline tests cover delayed indexing, unchanged archive revisions, per-camera permissions, and replacement of provisional markers while the live stream continues. Recorded timings are for synthetic fixtures, with Raspberry Pi storage and physical cameras still to verify.

In a local x86-64 comparison, two recorder controllers used generated 1080p fragmented MP4. One used RAM staging and the other fell back to disk. Each had 300 indexed clips in its archive. The test completed the clips just after the workers' initial scan and polled the Timeline API every 10 seconds. The previous 60-second scheduler took 56–58 s from durable journal acknowledgement to archive publication and 66–67 s to a playable API response. The new scheduler took 1.1 s and 7.0–7.2 s respectively. An additional initial API check saw both provisional events after about 1.2 s. The API timings exclude browser rendering.

In that run, combined process and child CPU time was 9.77 s before and 7.81 s after. Peak Python RSS was about 59 MiB in both runs. Logical process I/O was about 8.6 MB read and 2.1 MB written in both runs. The test stopped making requests for each clip after it appeared. These figures include the polling work and are specific to one fixture run. Physical disk I/O and recording capacity on a Raspberry Pi were not measured.

### Motion policy on Tapo C200 and C210

Verify both cameras with the same pre-roll, 25-second post-roll and segment
size. Walk into and out of view and check that the archived clip ends after
motion ends plus the configured post-roll, allowing for segment boundaries.
On the C210, compare the IsMotion and MotionAlarm events and check that a
person state which remains active after motion ends does not prolong the clip.
In People only, first trigger motion without a person, then trigger motion
and enter the scene later. Check that the first episode is ignored and the
second contains the footage from before the person appeared. Check Recording
Integrity after indexing. Confirm that an idle camera and one that routinely
confirms active motion do not receive extra synchronization requests.
On an isolated test camera with a shorter motion timeout, compare SOAP
acceptance, initialized notifications and the eventual recording result.

### Storage and progress indicators

The [light](screenshots/storage.webp) and [dark](screenshots/storage-dark.webp) views show the
disk and camera meters in both themes. The camera percentages use the total
recording size, while the separate disk meter uses filesystem capacity.
Benchmark and export bars use native progress elements. Export can show an
indeterminate phase and respects the browser’s reduced-motion preference.
Timeline ranges, seek sliders and status badges retain their own styles.

### Desktop live layout

Chromium at 100% zoom moved the top of the player from 112 px to 62 px.
In a 1920 × 945 browser viewport, a 16:9 picture increased from approximately
941 px to 1092 px wide. In a 1920 × 1080 viewport it reached the 1100 px
available in the player column. The full timeline canvas remained visible
in both examples. Conditional status labels and long camera names were
checked in all eight languages at widths from 320 to 1920 px. Calendar
navigation, the menu and browser fullscreen were exercised with a mocked
live stream.


### Adaptive camera capacity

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
two slots and 0.15 second spacing for four starts. Workload version 11 marks
earlier recommendations stale. No CPU or backlog threshold changes.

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

## Frontend layout and diagnostics

The administration browser checks exercise the authenticated pages at 320, 390, 768, 1024 and 1280 px in all eight locales and both themes. They cover keyboard navigation, selected cameras and users, camera credential submission and its existing redirect, settings validation, and warning and disabled states. Diagnostic checks cover episode result categories and capacity estimates, including stale, stopped and cancelled tests.

The [screenshot gallery](screenshots/ux-82/README.md) shows Chromium sessions with synthetic cameras, accounts and diagnostic states. Camera connectivity, physical recording performance and hardware behaviour require an installation with cameras.


## Episode and range validation

Run these from the repository root with the regression dependencies and FFmpeg installed. The real playback check needs Chromium with H.264/AAC decoding. Set `CHROMIUM_EXECUTABLE` to the browser executable if needed.

```sh
python -m unittest discover -s tests
python tests/camera_wording.py
python tests/episode_browser.py
TEST_LANG=th TEST_ROLE=user TEST_MOBILE=1 python tests/test_browser_mock.py
TEST_TURN=1 TEST_LANG=en TEST_ROLE=user TEST_MOBILE=1 python tests/test_browser_mock.py
```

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

### TURN recovery

Run the mobile TURN scenario above. It accelerates timers and simulates HTTP failure, unfinished gathering, completed gathering without a relay, explicit 486 and eventual video. Check that HLS is destroyed only once, after recovery, and that superseded peers close. Run `bash tests/image/turn_smoke.sh` with the smoke image to check the eight-allocation bandwidth ceiling on an isolated bridge, then use a disposable 500,000 bytes/s per-session fixture with changing REST expiry prefixes, two users at quota and a third refused globally.

For field acceptance, use 5G with Wi-Fi off and confirm the TURN indicator. Test HD, SD, audio and explicit microphone start/stop. Interrupt only UDP on an isolated test path, keep HTTPS available and restore UDP. Check HLS continuity, relay counts and release times, then repeat with two tabs, a second device, backgrounding and a LAN/WAN transition. Check CPU, RSS and FFmpeg process counts. Do not collect raw SDP, addresses or credentials. A mock cannot measure physical packet loss, stale allocation lifetime or go2rtc cleanup.

## Controlled stop and recorder changes (#89)

Run `python -m unittest discover -s tests -p 'test_controlled_stop.py'` and the corresponding `test_recording_integrity.py` suite. These use accelerated deadlines, real worker threads, an injected producer, temporary storage, generated fragmented video and independent detection fixtures. Test both the migration from the previous database and a fresh database. The production Compose grace period is 60 seconds.

Local Linux x86-64 observations with simulated input:

- An idle worker stopped in about 1 ms. Two workers receiving six paced H.264/AAC segments each under sustained motion stopped together in 30.77 seconds. Both archived outputs decoded with FFmpeg using `-xerror`. Six idle Waitress launches received two SIGTERMs 2 ms apart. Each exited successfully with a closed observation epoch in 34–66 ms.
- Three alternating runs before and after the stop changes assembled and published two synthetic 30-second 1280×720 clips alongside a 60-second stream-copy export. Median elapsed time was 0.835 and 0.787 seconds, combined process and child CPU time 1.855 and 1.769 seconds, and the larger parent or child peak RSS 49,088 and 49,076 KiB. Media output totalled 37,138,066 bytes in each run. The source files were hard-linked and cached. These small differences do not establish a speed improvement. Physical disk counters were unavailable.

On a disposable Pi installation, repeat with real Tapo motion, long GOPs and audio. Save multiple segment and policy changes during motion, post-roll and rotation. Check unaffected cameras, confirmed active notifications after resubscription, pending and delayed indicators, a single replacement and no duplicate parts. Exercise simultaneous live view, playback and range export. Compare cgroup CPU, peak memory and device I/O with identical input. Check for orphan FFmpeg processes after repeated SIGTERM. Use separate sacrificial data for full, slow or disconnected disks, SIGKILL during upload/assembly and power loss. Verify the journal, protected pre-roll, archive identity, index recovery, actual gaps and independent verdicts after restart. Repeat with RAM disabled, exhausted and enabled. Never run destructive checks on a working archive.

Additional process fault checks used disposable local directories, two persisted H.264/AAC segments and a simulated producer. With the RAM path both enabled and disabled, SIGKILL after durable staging during motion, immediately before publication and just after atomic publication produced one decodable archive file per restart with the same episode ID in all six runs. This tests process death with the filesystem intact. Unsynced data and the host page cache behave differently on power loss.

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

## Image lifecycle and browser transport

Run on a disposable Linux Docker host with the same packages as the
regression workflow, including Chromium. Reserve the isolated
172.29.253.0/29 test subnet. No production archive, network credentials,
camera or published port is needed. Run from a clean checkout with a
separate, trusted previous checkout for the upgrade case.

```sh
docker build -t akealens:smoke -f Dockerfile ./source
bash tests/image/smoke.sh
bash tests/image/smoke.sh /path/to/previous/source
bash tests/image/active.sh
WEBRTC_SMOKE=1 bash tests/image/turn_smoke.sh
```

The first two smoke runs verify health, sign-in, media and restart with
fresh and pre-upgrade data. The active case starts the actual app with
synthetic FFmpeg input and a motion event, waits for the active journal,
then sends SIGTERM under the 60 s container budget. After restart require
exit status zero from the stopped instance and one decodable interrupted
event with the expected shutdown marker. Image CI runs these on AMD64 and
ARM64. Default TURN smoke covers the pinned UDP listener, permissions,
credentials and quotas. The optional browser case needs Linux host access to the
private Docker bridge, the app's Python dependencies, Playwright Chromium,
FFmpeg and the GStreamer prerequisites above. Use an isolated test host.
The temporary TURN secret is passed through stdin. Never print SDP or credentials.

In one authenticated timeline, switch the simulated proxy ingress from
local to remote and back. Use real ICE statistics and require 15 decoded
frames per WebRTC connection (direct, relay, direct). On the return path
reject one offer with HTTP 503, require at least 15 presented frames from
the same HLS substream and wait for automatic WebRTC recovery. Sample the
frame counter during playback because switching back resets it. Exclude
dropped frames and never add counts across HLS source changes.
Revoke camera access through the administrator form. Require loss of the
connected peer and HTTP 404 for the playlist, segment and both start routes.
The gateway termination hook stops only the disposable Compose service.
The gateway uses a synthetic MP4 and HLS uses loopback RTSP. This checks
transport recovery, not frame continuity between these distinct inputs.
The browser network hint and proxy routing are simulated. Physical roaming,
external TLS and WAN traversal still need the field test below.

## Field validation record

Use dedicated test devices and accounts. Record the revision, UTC interval,
environment, workload, expected result, actual result, sanitized evidence
and one outcome per scenario. **Passed** requires observing all stated
conditions. **Failed** identifies the failed assertion. **Skipped** means a
deliberate exclusion with reason. **Unverified** means insufficient evidence
or a missing prerequisite. Simulated events, successful ICE negotiation or
a healthy container alone do not establish end-to-end recording reliability.

1. On an isolated test camera, verify the configured webhook is reachable
   and the subscription is online. Observe quiet time, trigger motion, then
   wait for post-roll. Correlate local receipt, motion edges, completed
   segments, integrity result and a decodable clip with pre/post-roll.
   Repeat after subscription renewal, a temporary test-network interruption
   and recovery. Require a fresh receipt, no duplicate event or stale active
   state, and visible evidence of actual gaps. Use a person event separately
   if supported. Record unsupported firmware features as unverified.
2. With authorized lab accounts verify live frames over LAN and a real
   remote relay, including TLS and client certificates where configured.
   Record selected candidate type and decoded frame increments only.
   Switch networks during playback, return from background, force the
   WebRTC route unavailable on the lab network and verify HLS playback,
   reconnect and restoration. Revoke the test account's camera access and
   confirm no new media, stale HLS URLs or downloads are served. Restore
   only the lab fixture. Run the browser mocks as a separate result.
3. Use a spare Raspberry Pi 4 with separate storage. Record board, OS,
   cooling, filesystem, free space, camera count, bitrate and configured
   limits. Compare a 24 h baseline to at least 24 h on the candidate with
   identical quiet periods, motion, rotation, concurrent playback and
   export. Include a retention cycle and restart. Sample host and container
   CPU, RSS, available memory, temperature, throttling, free bytes, disk
   write deltas, open descriptors, queued clips, gaps and restarts once a
   minute. Keep bounded summaries off the archive disk. Compare median,
   p95, peak and trends after warm-up. Check for unexplained gaps, stale
   sessions, growing backlog, leaks and duplicate or unreadable clips.
   Stop early on thermal throttling, reserve breach, OOM, unexpected data
   loss or sustained recording errors. Preserve the evidence and check
   queue drain and playback after recovery. Agree on acceptable overhead
   from the baseline before release. A production snapshot is not a soak.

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

WSL SQLite example with 500 episodes, 30,000 receipts and five incidents
returned the first problem page in 104 ms. This is a synthetic sample.
See the [planned interruption](screenshots/integrity-after-planned.png),
[healthy](screenshots/integrity-after-healthy.png),
[unexplained](screenshots/integrity-after-unexpected.png) and
[technical](screenshots/integrity-after-advanced.png) examples.

### Navigation and playback checks

Users occupy separate rows. Language menus keep the native names in fixed order
(Deutsch, English, Español, Français, Italiano, Русский, ไทย, 简体中文).
Settings show limits with explanations behind help. Disabling range exports
leaves authorized individual downloads available. Capacity estimates are
workload-dependent and should be repeated after adding cameras.

Wheel over the timeline or pinch to zoom to one minute. Drag to pan.
A preset recenters on the cursor. The live clock extrapolates from the existing
server poll using monotonic time and stops showing time when playback stalls
or the sample expires. Archive time still follows playback.
Compare [users](screenshots/users-mobile.png), [settings](screenshots/settings-desktop.png),
[capacity](screenshots/capacity-mobile.png) and [timeline](screenshots/timeline-desktop.png).
These are synthetic fixtures. Check physical iOS and Android gestures separately.

### File View and paired diagnostics

Open File View from Events to filter on the archive clock and current camera.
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
PYTHONPATH=tests python -m unittest test_file_view test_recording_deletion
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

## Dynamic recording buffer checks

Use an isolated Linux Docker host with enough free memory and disk. Build the image as described in CONTRIBUTING.md. These commands use private disposable volumes, no external network and no camera credentials.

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
