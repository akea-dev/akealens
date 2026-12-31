# Validation and field acceptance

[All guides](README.md) · [Test environment](../CONTRIBUTING.md#run-tests) · [Upgrade rehearsal](../UPDATE.md#independent-restore-check) · [Distribution review](DISTRIBUTION.md)

Run checks from the repository root on an isolated Linux system. Use disposable accounts, keys, archives and camera fixtures. A live installation must never share its data mount with a test process. Record the exact commit, configuration, platform and limitations of each run. This document is a test plan. Results belong to the revision actually measured.

| Question | Procedure |
| --- | --- |
| Does the change pass regression and UI checks? | [Automated tests](#automated-tests) · [Settings and browser paths](#settings-edits) |
| Can an existing installation restart safely? | [Image lifecycle and upgrades](#image-lifecycle-and-browser-transport) · [Independent restore](../UPDATE.md#independent-restore-check) |
| Did the right video arrive? | [RTSP lab](RECORDING-LABS.md#opt-in-rtsp-recording-lab) · [Variable frame rate](../tests/rtsp/VFR.md) · [Episode and range validation](RECORDING-LABS.md#episode-and-range-validation) |
| Can the recorder keep up? | [Recorder backlog](RECORDING-LABS.md#recorder-backlog) · [Capacity](RECORDING-LABS.md#adaptive-camera-capacity) · [Buffer checks](RECORDING-LABS.md#dynamic-recording-buffer-checks) |
| Are deployment and access safe? | [Pi and camera checks](#physical-raspberry-pi-and-camera-acceptance) · [Permissions](#camera-permissions-and-credentials) · [Two sites](#two-site-acceptance) · [Remote access](#remote-acceptance-when-enabled) |
| Which evidence can I cite? | [Measurement index](#reading-the-evidence) · [Field record](#field-validation-record) |

For the user-facing comparison of real feeds, simulated load and the first failing stage, see [what has been measured](CHOOSING.md#what-has-been-measured). Review the [version differences](CHOOSING.md#which-version-am-i-using) before testing a screen against a published image.

## Reading the evidence

Keep lab results, emulated browsers and physical observations separate. Synthetic load on a real Pi measures the host under those inputs. It cannot establish how many physical cameras will be reliable on a different installation.

| Subject | Evidence and scope |
| --- | --- |
| C200 and C210 | [Compatibility by firmware](../COMPATIBILITY.md#project-tests) · [Directional movement and holds](measurements/ptz-171.md) · [Physical and simulated Tapo checks](TAPO-DEVICE.md#physical-verification) |
| Development builds | [Versioned 1.1.0 upgrade, playback and memory trials](measurements/1.1.0-milestone-evidence.md) · [Camera editor](measurements/camera-editor.md) · [Recording mode and recovery](measurements/recording-mode-evidence.md) |
| Federation and automation | [Two-process recording tests](measurements/federation-recordings.md) · [Home Assistant lab](HA-VALIDATION.md) |
| Pi 4 resource measurements | [Beta 13 profiles](measurements/pi4-beta13/README.md) · [CPU comparison](measurements/pi4-cpu-optimized/README.md) · [Audio formats](measurements/native-audio.md) · [Archive worker](measurements/archive-worker.md) |
| Browser and diagnostics | [Live paths](LIVE-STREAMING.md#reproduction-and-evidence) · [HLS](HLS-VALIDATION.md) · [Diagnostic logs](DIAGNOSTICS-VALIDATION.md) · [Overview query cost](recording-overview-performance.md) |
| <a name="stabilization-checks-on-linux-amd64"></a><a name="historical-daily-export-benchmark"></a><a name="recording-publication-latency"></a><a name="storage-and-progress-indicators"></a><a name="desktop-live-layout"></a><a name="resource-comparison"></a><a name="outward-export-measurements"></a><a name="remaining-checks"></a><a name="navigation-and-playback-checks"></a>Earlier fixtures and test plans | [December 16 reliability audit](AUDIT-2026-12-16.md) · [Linux, WSL, playback and export measurements](measurements/validation-history.md) · <a name="beta-11-checks"></a><a name="beta-12-checks"></a><a name="beta-13-checks"></a><a name="beta-14-checks"></a>[Beta checklists](measurements/validation-history.md#beta-14-checks) |

Older commit IDs, branch names and issue numbers can refer to work before the source import. An issue number in those reports need not describe the same work as the current repository's issue with that number.

## Automated tests

Start with [the Linux environment and full discovery](../CONTRIBUTING.md#run-tests). The [image workflow](../.github/workflows/image-smoke.yml) uses Python 3.15 for regression. Run these additional checks with the same environment active.

```sh
PYTHONPATH=source:tests python tests/measure_integrity.py
TEST_LANG=th TEST_ROLE=user TEST_MOBILE=1 python tests/test_browser_mock.py
TEST_TURN=1 TEST_LANG=en TEST_ROLE=user TEST_MOBILE=1 python tests/test_browser_mock.py
python tests/ui_matrix.py
```

Playwright uses its installed Chromium by default. To use a working system Chromium instead, set `CHROMIUM_EXECUTABLE=/path/to/chromium`. UI strings live in `source/akealens/locales/`. Keep all eight catalogs and their format placeholders in sync.

The regression suite covers archive lifecycle, invalid media and crash recovery,
unattended publication/index recovery and deletion races, role/CSRF protection,
login sessions, recording, persistent export validation and subprocess counts, camera local
API (Legacy/TPAP/KLAP), proxy HTTPS/TURN, eight locale catalogs and responsive
browser behavior. Browser mocks do not send actual camera or TURN packets.

For focused checks select the affected modules. For example, this group covers permission compatibility, paired sites, camera credentials, PTZ, storage and backup. Inspect any skipped tests before reporting coverage.

```sh
PYTHONPATH=source:tests python -m unittest \
  test_permission_groups test_ptz_checkboxes test_ptz_controls test_ptz_editor \
  test_federation_modes test_federation_sites test_federation_recordings \
  test_managed_pairing_browser test_managed_cameras test_managed_defaults \
  test_home_assistant test_camera_profiles test_tapo_controls test_backup test_nas
```

For timed playback use [the episode tests](RECORDING-LABS.md#episode-and-range-validation). For an isolated two-site media test use `GO2RTC=/path/to/go2rtc bash tests/federation/run.sh` on a Linux host with user and network namespaces, iproute2, FFmpeg and Playwright Chromium. The fixture sends synthetic video and silent PCMA. Check [storage](SMB.md#checks) and [Home Assistant](HOME-ASSISTANT.md#integration-verification) procedures separately.

Use `TZ=UTC python tests/measure_native_seek.py` to compare native MOV playback directly and through Federation in Chromium. The fixture assembles a synthetic recording and masks the two global segment indexes in a control run. Compare server requests, first picture, seeks and the frame interval at the automatic file change. New native recordings get the indexes during final assembly. Existing archives remain unchanged. On target hardware also measure the cost of FFmpeg's extra pass over the local staging file during capture.

## Settings edits

The camera editor allows switching panels while a save is in flight. Inputs across the same editor remain unavailable until the next page loads. Cancellation and failure restore the previous enabled controls and keep any draft in the page. Run `test_camera_save_race` for delayed responses on desktop and touch with the real update handler.

The General, Advanced and Diagnostic settings forms only change submitted fields. The browser sends an explicit zero when switching a checkbox off. Closing an open section keeps edits in scope. Disabled or hidden options keep their stored values. A reset applies to the selected tab, including inactive options. Unchanged values retain their original source, including explicit overrides equal to an installation default. Existing clients can send partial save requests. Resets require exactly one current revision, including the editor's ordered field list. A missing or stale revision returns the administrator to the current form without changing settings or starting an impact review. To check an upgrade with a surviving browser session, extract `git archive 50f6548 source` into a temporary directory and run `python tests/settings_upgrade.py /path/to/extracted/source`. Reload old browser tabs to pick up the revision check and explicit checkbox handling. Changes that affect storage or interrupt recording still require a fresh impact review.

For regression checks use `test_scoped_settings_updates` and `test_diagnostic_partial_edit` in `tests/test_admin_overview.py`. Test both the original tab and a second administrator's stale tab. Verify an independent reload from disk, disabled fields, deliberate off and zero values, invalid segment lengths, cancellation and changed storage risk. The settings file and the SQLite integrity epoch are separate stores. If the epoch update fails, the handler restores the saved settings file before reconfiguring diagnostics. A hard shutdown between the two writes can still require checking both settings.

## Frontend layout and diagnostics

The administration browser checks exercise the authenticated pages at 320, 390, 768, 1024 and 1280 px in all eight locales and both themes. They cover keyboard navigation, selected cameras and users, camera credential submission and its existing redirect, settings validation, and warning and disabled states. Diagnostic checks cover episode result categories and capacity estimates, including stale, stopped and cancelled tests.

The [historical screenshot gallery](screenshots/ux-82/README.md) shows Chromium sessions with synthetic cameras, accounts and diagnostic states. Camera connectivity, physical recording performance and hardware behaviour require an installation with cameras.

## Image lifecycle and browser transport

The [image workflow](../.github/workflows/image-smoke.yml) runs on pull requests and manual dispatch. It builds the independent image for
native AMD64 and ARM64, tests fresh and upgraded fixtures, authenticated
HTTP/media, bounded tmpfs recording with an isolated RTSP publisher, restart/SIGTERM,
dependency versions and coturn/private relay. The [shared action](../.github/actions/check-upgrades/action.yml) runs on both native candidates and again on the [public images](../.github/workflows/publish.yml) after promotion. Each upgrade seeds an isolated volume with historical application sources inside the image under test. The candidate starts on that data, verifies the fixture, restarts and verifies it again. This exercises data compatibility with the candidate's dependencies. A full deployment rehearsal with the original image and a stopped snapshot remains a separate test.

Use clean checkouts of [RC1](https://github.com/akea-dev/akealens/commit/143db58feea967b683251cbc0bf97a0688081c1a) and [1.0.0](https://github.com/akea-dev/akealens/commit/25c3136217dc1283f822d94709b885669778e048) for local cross-version tests. Both use schema 27, but motion journal handling differs. Add the previous stable release when distinct.

Run on a disposable Linux Docker host with the same packages as the
regression workflow, including Chromium. Reserve the isolated
172.29.253.0/29 test subnet. No production archive, network credentials,
camera or published port is needed. Run from a clean checkout with a
separate, trusted previous checkout for the upgrade case.

```sh
docker build --pull --no-cache -t akealens:smoke -f Dockerfile ./source
bash tests/image/lan_setup.sh
bash tests/image/traefik_setup.sh
bash tests/image/smoke.sh
bash tests/image/smoke.sh /path/to/v1.0.0-rc.1/source
bash tests/image/smoke.sh /path/to/v1.0.0/source
bash tests/image/active.sh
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

### Optional browser and TURN exercise

```sh
WEBRTC_SMOKE=1 bash tests/image/turn_smoke.sh
```

The fresh and upgrade smoke runs verify health, sign-in, media and restart with
fresh and pre-upgrade data. The active case starts the actual app with
synthetic FFmpeg input and a motion event, waits for the active journal,
then sends SIGTERM under the 60 s container budget. After restart require
exit status zero from the stopped instance and one decodable interrupted
event with the expected shutdown marker. Image CI runs these on AMD64 and
ARM64. Default TURN smoke covers the pinned UDP listener, permissions,
credentials and quotas. The optional browser case needs Linux host access to the
private Docker bridge, the app's Python dependencies, Playwright Chromium,
FFmpeg and the [GStreamer prerequisites](RECORDING-LABS.md#opt-in-rtsp-recording-lab). Use an isolated test host.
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

## Recording labs

The [recorder lab guide](RECORDING-LABS.md) contains the procedures and safety limits for the following checks.

| Exercise | Follow the procedure |
| --- | --- |
| <a name="opt-in-rtsp-recording-lab"></a><a name="file-view-and-paired-diagnostics"></a>Capture and recovery | [RTSP](RECORDING-LABS.md#opt-in-rtsp-recording-lab) · [Paired diagnostics](RECORDING-LABS.md#file-view-and-paired-diagnostics) |
| <a name="episode-and-range-validation"></a><a name="export-admission-during-recording"></a>Playback and export | [Episode and range](RECORDING-LABS.md#episode-and-range-validation) · [Admission during recording](RECORDING-LABS.md#export-admission-during-recording) |
| <a name="controlled-stop-and-recorder-changes"></a><a name="controlled-stop-and-recorder-changes-89"></a><a name="recorder-backlog"></a>Pending work | [Shutdown and changes](RECORDING-LABS.md#controlled-stop-and-recorder-changes) · [Backlog](RECORDING-LABS.md#recorder-backlog) |
| <a name="adaptive-camera-capacity"></a><a name="dynamic-recording-buffer-checks"></a>Capacity | [Adaptive workload](RECORDING-LABS.md#adaptive-camera-capacity) · [Recording buffer](RECORDING-LABS.md#dynamic-recording-buffer-checks) |
| <a name="continuous-diagnostics"></a><a name="stream-observations-in-recording-integrity"></a><a name="episode-reporting"></a><a name="independent-integrity-checks"></a>Verification | [Continuous diagnostics](RECORDING-LABS.md#continuous-diagnostics) · [Independent integrity](RECORDING-LABS.md#independent-integrity-checks) |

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

### PTZ and native settings

Record the hardware revision, firmware, original view, image rotation, tracking state and automation settings. On a new supported camera verify the stationary Home at first activation, the inactivity return and return after a real reconnect. Check that ordinary subscription renewal leaves it stationary. Test unconfirmed positions separately and verify that upgrading preserves an existing setup. Test a tap and a hold at both speeds in all four directions locally and via the same camera's owning site. Observe actual image motion separately from coordinates and command times. Verify cancellation and loss of access. A position readback cannot establish optical return after the firmware tracks a moving subject. For that check observe several real tracking cycles before and after manual movement, compare the vendor app, isolate Akealens automatic return and report any unavailable condition.

For authorized [device changes](TAPO-DEVICE.md), read back before and after each change, restore the verified starting values and inspect a fresh recording. Use simulated responses for unsupported capabilities, ambiguous replies and disruptive operations unless an isolated hardware check is specifically planned.

## Camera permissions and credentials

- With two cameras and a regular user, remove access to one camera while it is playing. Check the camera list and profile, then reuse the timeline, preview, archive, export, live, PTZ and talkback links. A download in progress stops serving when access is lost. Bytes already delivered or buffered by the HTTP transport remain in the client or transport buffer.
- Check deactivation with active browser sessions. Akealens uses gateway-wide WebRTC revocation for HTTP SDP peers. Akealens restarts the gateway when an affected viewer has negotiated a session. Other WebRTC viewers may need to reconnect. HLS playlists and segments recheck access with each request.
- Verify that the built-in User role gets PTZ Control for new cameras where allowed and a new custom role gets no implicit camera rights. Preserve older restrictions and check the warning for accounts losing their last local camera before removing a disposable fixture.
- Test credential defaults with both inherited and independent local/Tapo credentials. Rotate each default and check that only inheriting cameras receive the effective credentials. Camera IP, archive paths and IDs should remain the same. Check Tapo API and talkback separately from the RTSP/ONVIF connection.
- Tapo API calls happen on demand. Explicit login failures (including `-40411`, `-1501` and `1111`) stop the operation. Device lockout responses such as `-40404` use `sec_left` when provided. Akealens uses a 15-minute hold when the camera reports a lockout without a duration, and a 30-second hold after an explicit authentication failure. These are application intervals. The device can stay locked longer. Check its state before choosing to test again. Legacy, TPAP and KLAP differ across firmware. The TPAP compatibility path can use alternate encodings of the same supplied password, and KLAP version detection compares challenge responses before sending proof for the configured credentials. Akealens does not try other cameras' passwords.
- The retry state applies to the resolved camera IPv4 address and survives an application restart. A device-wide lockout blocks both authentication methods for that address. Shared TP-Link account lockouts spanning independent camera IPs remain firmware-dependent and have not been verified. Use the recorded fixture responses to test lockout handling and avoid deliberately locking a physical camera.

## Two-site acceptance

1. Pair two isolated installations in [each supported mode](FEDERATION.md#choose-a-pairing-mode). Check an empty managed site, the first camera, a later camera and two equal numeric IDs at different sites. Verify that limited shares cannot administer cameras or remove recordings.
2. With a regular account, test Live, Archive and both PTZ levels on each side. Verify the effective intersection, including a narrower or older share. Change rights mid-session, repeat a copied URL and confirm that a viewer can no longer act after revocation. Exercise deletion column headers on eligible and ineligible cameras and check that the Administrator role still requires individual remote grants. Test hiding and deletion only on disposable media.
3. Compare named credentials at the camera site with a deliberately copied individual login. Verify that changing the source profile does not change a confirmed copy. Verify that explicit recording exceptions survive a defaults change and global continuous mode. Compare a current event with the next one. Test impact review before reducing retention. Check that local storage, credentials and networking stay local.
4. Interrupt only the private site link. Confirm local capture, automation and playback at B. Restore the link, inspect any [pending result](FEDERATION.md#managing-cameras-on-another-site) and verify there was no duplicate operation. Check saved grants and pairing after restart. Rehearse revocation on both sites and restore the authorized starting configuration.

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

### TURN recovery

Run the [mobile TURN scenario](#automated-tests). It accelerates timers and simulates HTTP failure, unfinished gathering, completed gathering without a relay, explicit 486 and eventual video. Check that HLS is destroyed only once, after recovery, and that superseded peers close. Run `bash tests/image/turn_smoke.sh` with the smoke image to check the eight-allocation bandwidth ceiling on an isolated bridge, then use a disposable 500,000 bytes/s per-session fixture with changing REST expiry prefixes, two users at quota and a third refused globally.

For field acceptance, use 5G with Wi-Fi off and confirm the TURN indicator. Test HD, SD, audio and explicit microphone start/stop. Interrupt only UDP on an isolated test path, keep HTTPS available and restore UDP. Check HLS continuity, relay counts and release times, then repeat with two tabs, a second device, backgrounding and a LAN/WAN transition. Check CPU, RSS and FFmpeg process counts. Do not collect raw SDP, addresses or credentials. A mock cannot measure physical packet loss, stale allocation lifetime or go2rtc cleanup.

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
