# Akealens changelog

[Published releases](https://github.com/akea-dev/akealens/releases) · [Update and rollback](UPDATE.md) · [Camera compatibility](COMPATIBILITY.md)

## Akealens 1.1.0-rc.1 - Build 26Q4.2-rc.1

[Test the candidate](https://github.com/akea-dev/akealens/blob/v1.1.0-rc.1/docs/QUICKSTART.md) on separate data or [rehearse an upgrade](UPDATE.md#independent-restore-check) from `v1.0.0-rc.1` or `v1.0.0`. The Compose templates in this tag pin `v1.1.0-rc.1`. [1.0.0 remains Stable](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md). Test results below apply to the named revisions.

- **Camera control.** [PTZ controls](docs/PTZ.md) add fine and large steps, holds, Home, named views, patrols and event rules. The recording site resolves camera orientation and can save a verified fixed Home at first activation. Existing PTZ choices survive an upgrade. [Tapo settings](docs/TAPO-DEVICE.md) expose supported sound, alarm, detection and maintenance options with device readback.
- **Access and remote sites.** [Roles](docs/INSTALLATION.md#camera-permissions-and-default-credentials) group PTZ Control, PTZ Management and Archive while preserving earlier restrictions. [Federation](docs/FEDERATION.md) adds two limited sharing modes and confirmed Managed Site administration. Administrators can explicitly copy selected camera credentials from the manager to one camera on a managed site. User and custom roles can set deletion methods for eligible local and remote cameras by column. The Administrator role still requires an explicit choice for each remote camera.
- **Recording and storage.** [Recording options](docs/RECORDING.md) show effective values and individual exceptions. [Automatic RAM allocation](docs/RECORDING.md#recording-buffer-and-recovery), [staggered continuous rotation](docs/RECORDER-LIFECYCLE.md#continuous-clip-timing) and [SMB recovery checks](docs/SMB.md#recovery-checks-in-11) affect operation and capacity testing.
- **Review and automation.** [Activity](docs/ARCHIVE.md#recordings-and-detections-in-activity) groups person and motion detections by type. [Home Assistant](docs/HOME-ASSISTANT.md) gains explicit recording policies and preset recall. [Live playback](docs/LIVE-STREAMING.md#playback-and-recovery) handles stale connections and shared fallbacks.
- **Recording recovery.** The recorder accounts for damaged MP4 segments before releasing sources, preserves gaps and keeps later jobs moving. It uses receive times for pre-roll when available, limits concurrent ONVIF notifications and keeps cleanup and retries on schedule across clock changes.
- **Archive playback.** Newly assembled native MOV recordings include a seek index. Existing files are unchanged. [Federation measurements on new camera recordings](https://github.com/akea-dev/akealens/issues/238) and [extended field tests](https://github.com/akea-dev/akealens/issues/52) remain open.
- **Verification.** See [prior upgrade, media and buffer trials](docs/measurements/1.1.0-milestone-evidence.md) and the [measurement index](docs/VALIDATION.md#reading-the-evidence). Hardware and simulated results are listed separately.

Earlier entries describe the behavior of the named build. For a matching guide, browse the corresponding tag.

## Akealens 1.0.0 - Build 26Q4.1

- [Upgrade from RC1](UPDATE.md) using a stopped snapshot. Schema 27 stays in place. Keep the previous image, keys and snapshot together for rollback.
- Preserve separate motion episodes whose overlapping pre-roll crosses the same recording format change, including delayed publication and recovery.
- Retry interrupted SMB retention after an index lock. Before removing a shorter-lived backup, verify that the required local original is intact. Check any previously inconsistent archive before discarding backups.
- Review requested and included export times before download. Confirm extra footage and start a new export after changing the selection.
- Distinguish recording quality, the preferred format and the actual audio path. The camera settings explain when recording resumes after verification.
- Check [Tapo camera compatibility](COMPATIBILITY.md) by hardware revision and tested feature.

## Akealens 1.0.0 - Build 26Q4.1-rc.1

- [Upgrade from Beta 15](UPDATE.md) with a stopped snapshot. RC1 establishes schema 27 and the new support baseline. Use the fixed image tag for reproducible installations or follow the separate `rc` channel.
- Control ordinary Delete (hide) and permanent deletion separately for each local role and camera. Archive access is required. Check existing roles after upgrade. Remote shares cannot grant deletion.
- Deactivate a camera while keeping the archive. Test and reactivate it explicitly. Manage shared credential profiles centrally, retain individual overrides and review affected cameras.
- Use five camera tabs to review the overview, connection, recording, camera features and advanced settings. Find the personal advanced live diagnostic option under Diagnostic settings.
- [Limit concurrent clip finalization](docs/RECORDER-RC1.md) and measure pending work and publication delay during the capacity test. Repeat existing tests to obtain a current recommendation.
- Update the camera helper to PyCryptodome 4.8.1 for the [CFFI shutdown fix](https://www.pycryptodome.org/src/changelog). Reject invalid local login records and keep private camera error replies out of diagnostics.
- Cancel stalled network archive reads on disconnect or access revocation. Reject a range export if a selected recording is missing or corrupt.

## Akealens 1.0.0 - Build 26Q4.1-beta.15

- Manage live video and sound, talkback, camera control, archives and exports under **Security → Users / Roles**. Use bulk selection for roles and site shares. Existing restrictions migrate to individual roles where needed. A remote site's share always sets the ceiling.
- Choose a default [recording audio format](docs/INSTALLATION.md#recording-audio) in Advanced settings. Override individual cameras, including under 24/7 recording. Compatible MP4/AAC remains the default. Supported H.264 and mono 8 kHz G.711 A-law sources can retain original audio in MOV. Check the effective format and fallback reason in System health. Play mixed archives and export compatible MP4.
- Test camera capacity with a mix of recording policies, actual audio paths, rotating clips, playback and export. Review the recommended total, headroom, limiting factors and assumptions. Results are estimates and can become stale.
- Confirm each manual [backup download](docs/BACKUPS.md) with the signed-in administrator's password. Choose file encryption separately. Scheduled backups remain unattended.
- Open the recording policy help to see a compact daily storage estimate and approximate time remaining when available. Personal [advanced diagnostics](docs/LIVE-STREAMING.md) keep the five-minute live report and tab history off by default.
- Group motion bursts during continuous recording through 35 seconds of quiet without merging person detections or bridging missing footage.
- Retry direct WebRTC after a change of network during TURN authorization. Preserve authorization failures and HLS recovery.
- [Reduce repeated integrity reads and unnecessary retention sorting](docs/measurements/archive-worker.md). Defer premature integrity verdicts while matching clips await publication.
- [Back up the stopped installation](UPDATE.md) before upgrading to SQLite schema 25. Rollback requires the matching earlier snapshot.

## Akealens 1.0.0 - Build 26Q4.1-beta.14

- [Federation](docs/FEDERATION.md) connects independent sites over private HTTPS. Pair with a short-lived code, verify identity, then grant cameras and actions. Browse the remote timeline without mirroring archives. Live viewers share a gateway stream. The site link uses UDP 8555 for WebRTC and needs no inter-site TURN service.
- [Backup and restore](docs/BACKUPS.md) packages application configuration, keys and the SQLite snapshot. Download on demand or schedule an SMB copy with retention. An empty password requires explicit confirmation. Restore validates first, restarts into review and waits for administrator approval. Keep video, external certificates and deployment files separately.
- [Home Assistant](docs/HOME-ASSISTANT.md) adds a local custom integration with optional media, PTZ and recording controls. Trigger labelled events, monitor the recorder, watch the recorder feed with native WebRTC and play archived clips. The Home Assistant player is receive-only. Akealens still supports talkback.
- Reduce Pi overhead with a bounded loopback health check, watched recording inventories and reuse of validated media across a local rename. Preserve fallback scans and checks for pending files.
- Keep database schema 21. Exercise native upgrades from Beta 7 through Beta 13. After a restore, reauthorize external integrations and re-enter any scheduled backup password.

## Akealens 1.0.0 - Build 26Q4.1-beta.13

- Reuse unchanged timeline revisions within the same access scope. Limit File View resource use across tabs and expire idle snapshots.
- Allow two independent cameras to establish live sessions concurrently. Recheck access after negotiation. Revoke affected sessions when inherited credentials change and keep sessions on equivalent saves.
- Check export size, file count and staging space before scheduling. Export restored files once after revalidation. Show local headroom for NAS transfers.
- Pause live retries for disabled cameras. Link camera settings sections and show the effective recording mode, its source and pending changes. Reduce translation data on the login page.
- Keep schema 21, recording defaults, role permissions and diagnostics polling unchanged. Add native upgrade checks from Beta 12.

## Akealens 1.0.0 - Build 26Q4.1-beta.12

- Protect continuous recordings across recorder clock corrections. Isolate conflicting archive files and retry unavailable volumes. Roll back failed standalone database writes.
- Preserve recording visibility after file-level restores. Revalidate the selected episode before an action and flag estimated times consistently. Use the matching stopped snapshot for rollback.
- Require a matching connection check before activation. Keep active cameras running when inherited credentials are unchanged. Explain sharing before activation.
- Reduce timeline contention, show a storage estimate for continuous recording and invalidate obsolete capacity estimates when recording workloads change.
- Retire pre-public daily recording and local-time buffer formats. Preserve supported databases, camera settings and recordings from Beta 7 onwards.

- Record continuously on selected cameras or enforce 24/7 recording for all enabled cameras. Save ONVIF motion and person markers with the video and jump to filtered detections on the timeline.
- Select system defaults independently for camera pre-roll and post-roll. Keep per-camera settings while global 24/7 recording is active.
- Keep live connection numbers inside the diagnostics card and open log help from the question mark in its heading.
- Move the Docker and CI Python runtime to 3.15. Update disposable TLS certificates and find package notices through the active interpreter.
- Recognize a missing frame at a stable segment boundary with both FFmpeg CSV end-time conventions. Compare the joined clip with all decoded input frames in each native image test.
- Release temporary SQLite databases after the last file view request and close connections in test fixtures and the administrator command.
- Add the upgrade check from Beta 11. Existing installations keep schema 21 and their keys.

## Akealens 1.0.0 - Build 26Q4.1-beta.11

- Stop WebRTC access when a session expires or is revoked. Logout and password changes also disconnect affected peers. Other viewers may briefly reconnect through the shared gateway. See [live streaming](docs/LIVE-STREAMING.md#ending-a-session).
- Update go2rtc to 1.11.0, HLS.js to 1.7.5, python-kasa to 0.13.0 and pip to 26.3.1. Refresh the Python base image and package pins. Check for updates weekly on GitHub without installing software on the recorder.
- Limit ONVIF replies to 2 MiB and enforce a total socket timeout. Reject XML document type and entity declarations.
- Restart FFmpeg after 60 seconds without an initial write. Keep the 90-second threshold for later stalls.
- Keep schema 21, keys, settings and the recording format. Follow the [upgrade guide](UPDATE.md).

## Akealens 1.0.0 - Build 26Q4.1-beta.10

- Clean up FFmpeg even if live registration fails or a pipe reader cannot start. Preserve the original thread startup error.
- Keep recording when optional incident reporting fails. Separate process management, write and video monitoring, and reconnect decisions. See [Recorder diagnostics](docs/RECORDER-DIAGNOSTICS.md#recorder-lifecycle).
- Cover simultaneous storage and connection faults, interrupted retries, timestamp fallback, and local segment completion during NAS failure.
- Keep schema 21, existing settings, keys and the recording format. Follow the [upgrade guide](UPDATE.md).

## Akealens 1.0.0 - Build 26Q4.1-beta.9

- Connect to an [existing Traefik network](docs/TRAEFIK.md) using a dedicated Compose file and HTTPS route without publishing the backend HTTP port.
- Add a [single-file LAN installation](https://github.com/akea-dev/akealens/blob/v1.0.0-beta.9/docs/IMAGES.md#single-file-lan-setup-beta-9) with a default admin name, persistent generated keys and host timezone detection. Keep external keys on existing installations.
- Use one LAN address for ONVIF and WebRTC by default. Trust only a configured individual proxy IP with one hop by default. Omit the address or use `0` to ignore forwarded headers.

## Akealens 1.0.0 · Build 26Q4.1-beta.8

- Administrators can override pre-roll, post-roll and recording policy independently for each camera (#3). Empty durations inherit the effective system values. Explicit zero stays fixed. Changes wait for the end of the current episode, including post-roll. People only requires both motion and person notifications.
- The public compatibility baseline starts at beta.7. PR #5 removed obsolete initialization paths and unused code, preserved schema 20 baseline repair and introduced atomic versioned migrations. Schema 21 adds independent camera overrides. Existing cameras inherit all three defaults.
- Published native AMD64 and ARM64 images, a GHCR Compose file, SBOMs, license notices and release checks. The local source build remains supported.

[Beta 8 release and upgrade instructions](docs/RELEASE-beta.8.md)

## Akealens 1.0.0 · Build 26Q4.1-beta.7 (first public beta)

- Fix `create-admin` returning status 1 after creating an administrator. Success now prints to stdout and exits with status 0.

## Akealens 1.0.0 · Build 26Q4.1-beta.6

Issue numbers in Beta 6 and earlier entries belong to the previous repository. The current project reuses some of those numbers for unrelated changes.

- Include GPLv3 and third-party notices in the source release and web interface.
- Use 192.168.1.10 as the example address for new cameras.
- Refresh the screenshot gallery and document tested C200 and C210 models, first recording, file management and diagnostic defaults.

## Akealens 1.0.0 · Build 26Q4.1-beta.5

- Display product version and build separately in the footer and live reports (#226).
- Improve Live Console and log exports with camera and event details (#223).
- Retry direct LAN playback independently of WAN TURN limits (#203).

- Resolve repeated archive segments once in playback and sequence exports. Original files and motion decisions remain separate (#212).
- Keep the managed TURN global allocation limit at 64 and document migration (#207).
- Continue with a usable relay when a single TURN URL is still gathering (#210).
- Distinguish unchanged frame counters from stale observations in Recorder Diagnostics (#173).
- Bound talk negotiation and extend opt-in live diagnostics (#203, #210, #211).
- Publish encoded video and audio directly to private go2rtc over RTSP, removing the live FFmpeg bridge (#213).
- Share recorder video with WebRTC and normal HLS. Emergency HLS reads the opposite camera profile (#204, #205, #208).
- Video sound starts enabled by default. Each user can change this in Profile. If autoplay is blocked, use Enable sound. The microphone remains off.

## Akealens Beta · 26Q4.1-beta.4

- Monitor live media progression, retry transient failures and export a five-minute administrator report (#203).
- Reuse private go2rtc camera sources for WebRTC and HLS. Keep recording independent (#204).
- Support shared HD and SD simultaneously and direct emergency SD. Talk requires WebRTC on LAN and WAN (#205). See [paths, validation and limitations](docs/LIVE-STREAMING.md).

## Akealens Beta · 26Q4.1-beta.3

- Group adjacent archive recordings within 150 ms on the timeline (#199).
- Start buffered playback inside a sequence and prefetch subsequent parts (#200).
- Export a closed sequence from any member, including separate motion events (#201).

## Akealens Beta · 26Q4.1-beta.2

- SMB 2.0.2 through 3.1.1 negotiation and per-target encryption policy (#197).
- Shared factory defaults, reset baselines and a version footer on every page (#196). See [upgrade notes](UPDATE.md).

## Akealens Beta · 26Q4.1-beta.1

- **Network storage (#70, #191–#193)** adds optional encrypted SMB 3, verified transfers, overflow, age-based retention, authenticated range playback and export staging. Local storage remains the default. Read the [upgrade and recovery notes](docs/SMB.md) before enabling it.
- **Versioning (#194)** introduces quarterly release identifiers and shows the beta version in the menu.

- **Diagnostics (#176)** separates monitoring settings, incident reports and searchable application logs. The recorder switch stops incident collection without a recorder restart. Extended reports include optional archive measurements. Older routine observations can be summarized in ten-second buckets.
- **Application logs** keep 5,000 allowlisted events by default. Administrators can change severity and capacity, download all matching rows or delete history. Controlled shutdown now attempts a one-time transfer by default. Set LOG_KEEP=0 before first launch to opt out. See [privacy and limits](docs/RECORDER-DIAGNOSTICS.md).

- **Recording Integrity (#95, #89)** retries short SQLite lock conflicts before reporting lost observations. Recording and coverage rules are unchanged.
- **Browser updates and live recovery (#94, #86)** version frontend assets by content, offer a reload when an update is available and reconnect after a confirmed access change without reloading the page.
- **Growing episodes (#84)** allow time for the next published part when playback reaches the current end.

- **Recording shutdown and settings (#89)** gives active recordings up to 30 seconds to finish under one 55-second budget. Compose allows 60 seconds. Schema 18 adds interruption context to independent coverage checks. See the [upgrade instructions](UPDATE.md) for existing installations.

- **Remote live view (#86)** backs off after failures, keeps HLS available while testing recovery and increases the generated per-user TURN limit to 12. See the TURN guide for existing installations.

- **Range export (#88)** automatically extends boundary cuts to preserve selected footage. The result reports requested and included times, playback duration, missing time and uncertain overlaps.

- **Recording clip rotation interval (#87)** clarifies how pre-roll, segment boundaries and post-roll affect file duration. Existing settings and recordings are unchanged.

- **Frontend consistency and diagnostics (#82)** applies the compact Live View header across the application, moves camera selection and credential defaults into Cameras, simplifies user administration and brings recording verification and additional camera capacity to the top of their diagnostic views. Detailed evidence remains expandable.

- **CPU recovery in capacity benchmarks (#80)** stops the synthetic stage after sustained CPU saturation, checks recovery and can test intermediate camera counts. Brief spikes can pass the protection check. The result records the reason, duration and recovery outcome, and recommends capacity only from fully passed stages in a safely completed run.

- **Independent Recording Integrity (#78)** saves received detections before recorder decisions and verifies motion receipt times and expected recording episodes independently. Diagnostics separates monitor operation, audit gaps and footage coverage. Administrators can pause verification without stopping recording. Schema 17 adds monitoring periods and preserves earlier audit history.

- **Adaptive capacity benchmark (#74)** starts with four simulated streams after baseline and adjusts the workload using measured headroom. Recoverable limits can trigger intermediate stages after recording health recovers. Performance shows additional recommended cameras using a 10% camera-count margin and distinguishes the test outcome from the current headroom estimate.

- **Live-view layout (#68)** combines navigation, camera selection and recording status above the player. Desktop video can use up to 65% of the viewport height, and the toolbar wraps on smaller screens.

- **Storage and progress indicators (#67)** share a theme-aware design. Camera meters show each camera’s share of total recorded data, alongside the separate disk usage meter. Export and benchmark status retain their existing meanings.

- **Motion recording policy (#69)** separates ONVIF motion from person classification and uses the same rules in Recording Integrity. A bounded synchronization request can recover missing motion updates before the existing timeout. Saved motion-only and combined event selections map to All motion. Saved person-only selections map to People only. Database schema 16 adds per-camera audit state.

- **Camera event receipt time (#75)** restores recording when a camera repeats or reverses its event timestamps. ONVIF motion, Recording Integrity and the timeline use the local receipt. Existing recordings and historical audit rows are preserved.

- **Timeline recording activity (#65)** displays provisional recordings during live and archive viewing. A durable journal acknowledgement wakes archive publication immediately. Playable recordings replace provisional markers after validation and indexing.

- **Fragmented recording integrity (#63)** reads video fragment timing from closed recorder segments without extra FFmpeg or FFprobe processes. Diagnostics separates monitor health from missing coverage evidence. Older recordings without segment timing remain eligible for playback.

- **Recording integrity (#60)** audits received ONVIF notifications and reconciles expected windows with validated archived video, including pre-roll, post-roll and internal gaps. Database schema 15. Existing archives and indexes remain in place.

- **Diagnostics (#59)** groups passive system health, recording checks and benchmarks in one admin area. Adds 30-day service transition history and capability-aware optional telemetry. Database schema 14.

- **Adaptive recording RAM (#61)** uses the mounted tmpfs capacity and preserves memory reserves for Linux and finite cgroup limits during benchmarks. The production default remains 100 MiB shared across cameras.

- **Capacity benchmark (#57)** staggers motion, rotates live/playback/export activity, and adds a short Full Benchmark burst. Full can refine soft CPU limits after recovery. Reports are kept per resolution, with a 20% recommendation reserve and diagnostics for CPU load, quota throttling and simulation overhead.

- **Recording buffer (#50)** defaults to a shared 100 MiB logical RAM ceiling, with safe disk spill and recovery of durably staged motion segments. The recording tmpfs is optional on older deployments.
- **Capacity benchmark (#48)** replaces the static camera limit with an opt-in Quick Test and Full Benchmark with isolated RTSP workload, persistent reports and a cancellation action.
- **Setup Check (#49)** adds a compact camera and performance overview, per-camera disclosures and remote diagnostics at the bottom.

- **Archive playback (#46):** authorize each HTTP media request at the start. Active responses use an in-memory cancellation signal and the session deadline. Timeline snapshots are reusable when indexed invalid clips are already known.

- **User and camera management (#38, #39):** compact master-detail views, reauthenticated camera access changes, and per-user exclusions enforced across live viewing, archive media and exports. Affected WebRTC peers are disconnected when the gateway restarts after revocation.
- **Camera credentials (#40, #41):** encrypted local and TP-Link defaults with independent camera overrides, explicit verification, and persistent Tapo API lockout/backoff. Existing cameras keep their saved credentials. Database schema 13.

- **Setup Check (#30, #33, #34):** persist local TURN results and manual external checks separately, with timestamps and configuration invalidation. Camera diagnostics show a single Tapo API status, a method selector and a fixed saved-password mask.
- **Daily export (#37):** display FFmpeg merge progress when the combined clip duration is available. The download is enabled after the MP4 is ready.
- **Daily export (#31):** reuse complete validation and stream signatures from the recording index. Preparation checks the linked file identity, and final creation remains stream-copy MP4.
- **Remote setup (#32, #35):** add opt-in generation for a single Traefik with dedicated LAN/WAN entrypoints and for a shared HTTPS/TURN DNS name. Existing deployment modes remain supported.
- **Documentation (#29):** English installation and validation guides for building the unreleased source.

- **Automatic recording index (#26):** persist validated durations at archive publication, using the exact final file identity. A bounded background worker reconciles missing entries after failures/restarts, including when nobody opens the timeline. Existing valid cache entries remain usable; recording and retention do not depend on index availability.
- **Compact archive actions (#27):** one trash icon beside playback speed; ordinary users confirm deletion, while administrators can hide, restore or explicitly confirm permanent deletion. All eight languages and responsive layouts are supported.
- **Archive recovery (#21):** validate finalized clips with bounded media sampling and wall-clock metadata; rebuild older duration cache entries, clip the timeline to server time, recover valid interrupted assemblies and retain invalid source files. Skip detected invalid recordings in playback and daily exports.
- **Recording deletion (#22):** global soft-delete for users; admin-only restore and permanent deletion of exact finalized clips and sidecars. SQLite schema 10, role-specific timeline revisions, protected media/preview links, invalidated daily exports, translated controls in all eight languages. Automatic retention remains unchanged.
- **Shared HTTPS host (#23):** opt-in split DNS with independent local/remote authorization and isolated TLS contexts; retain separate-host default. Same session URL rechecks direct/relay media mode after switching networks.
- **Proxy IP (#24):** document reserved Docker proxy IP, safe IPAM changes and post-reboot checks. External Traefik remains separately managed.
- Harden optional remote WebRTC/TURN (#19): correct coturn capabilities/STUN defaults, require trusted HTTPS, bounded local diagnostics and localized fallback status.
- Simplify unified player (#17) and replace legacy UI kit/Bootstrap/jQuery/Popper with native browser APIs and local CSS (#15). Organize the main drawer and setup checklist (#10).
- Independent Python 3.12/Debian trixie image, FFmpeg and go2rtc 1.10.0; native AMD64/ARM64 image smoke and browser regression workflow (#5).
- Harden local Tapo client (#3), remove unused upstream helpers, reject redirects and report sanitized errors for Legacy/TPAP/KLAP. On-demand camera settings, isolated worker and verified readback. Detection sensitivity levels 1–10 (API 10–100), with nonstandard values preserved. Schema 9 stores camera checks.
- Improve daily export progress/retention, separate microphone and native audio controls, recorder and archive status. Preserve UTC ring-buffer names, unique epoch-suffixed event names, bounded indexing work and failed-event quarantine. Schema 8 tracks pending camera deletion.
- See [validation](docs/VALIDATION.md) for automated tests and remaining physical deployment checks. Built-in backup/restore (#7) remains backlog.

## Akealens 2026.12.06.3

Proxy/HTTPS maintenance release based on 2026.12.06.2.

- Waitress validates an explicit immediate proxy IP (`TRUSTED_PROXY_IP`) and processes only the configured X-Forwarded headers; Flask no longer applies ProxyFix. Without the IP, forwarded headers are discarded. No wildcard/subnet trust. Reserve the proxy IP and keep its forwarded-header handling secure.
- The remembered-login checkbox stays visible but disabled when HTTPS/Secure-cookie requirements are not met; explanatory text in all eight languages.
- No schema migration, no change to token lifetimes, no recording/streaming changes. A production ENV change is required for reverse-proxied deployments.

---

## Akealens 2026.12.06.2

Feature release based on 2026.12.06.1.

- Optional HTTPS-only remembered login: server-side SHA-256 token hashes, random 256-bit cookie secrets, 30-day absolute expiry; normal non-persistent login expires after 24 hours. Session IDs are independent from the secret tokens. No automatic token rotation; a new token is issued at login/password change. Last activity writes throttled to five minutes.
- Profile: list active sessions (browser/OS hint), revoke individual/other sessions; administrators can revoke all sessions for a user. Password changes, deactivation, and role changes invalidate previous sessions. Account management requires the administrator's current password with rate limiting. Existing pre-v7 cookies are invalidated on first use; no password reset needed. Revocation denies new requests; already-established media/download connections may remain active temporarily. The regular timeline poll closes the player when authentication expires.
- Schema v7: additive login_sessions table/indexes and ptz_inverted column; existing cameras default to normal controls. No archive migration.
- Camera orientation: independent setting for 180-degree PTZ inversion, both axes reversed; no change to RTSP video, archived video, camera passwords or recording status.
- WebRTC: after connection loss, wait 3 seconds and retry WebRTC; initial connection plus up to 3 retries before HLS. Automatic HLS fallback probes WebRTC every 60 seconds, keeps HLS while probing, skips while talkback is active or page hidden. Manual HLS remains HLS. No automatic microphone reactivation after connection loss.
- All 8 language catalogs updated. No Compose or ENV changes needed with existing HTTPS/ProxyFix configuration.
- Tests: SQLite session expiry, hash storage, revocation, migration and PTZ axes; browser mocks; real HTTP tests included but require Flask/Werkzeug, unavailable in the development environment. Physical camera and ARM64 deployment not tested.

---

## Akealens 2026.12.06.1

Maintenance release based on akealens-clean (2026-12-06). Date-based version assigned for this release.

- Motion: resume the original continuous-motion deadline when an ON event arrives during post-roll. Events after the deadline remain separate. The existing continuous-motion splitting limit is retained.
- Segment selection: avoid repeated pre-roll and already-selected segment starts at intentional continuous-motion boundaries. If a short continuation has no new segment, retain the crossing segment to prioritise coverage. Independent events may still overlap due to pre/post-roll and segment granularity. No existing recordings are changed.
- Journal: optional continuation markers use a separate top-level field; the existing start/end entries remain readable by the previous controller.
- Daily export: identical formats retain the original stream-copy path. When only H.264 extradata hashes differ and all other signature fields match, use FFmpeg concat auto-conversion and an MP4 avc3 video sample entry for in-band SPS/PPS. No audio or video re-encoding. Incompatible resolution, codec, timebase or audio still fails safely. Not a general format normalizer.
- Regression tests: simulated ONVIF stop/resume, distinct events, cap and segment boundaries; real FFmpeg exports with changed H.264 parameter sets, frame-by-frame decoded checksums, audio-format and resolution rejection, disk reserve and unchanged original files.

Validation: FFmpeg 7.1.5 on the test host, synthetic clips. Physical camera, actual archive and ARM64 Docker build not tested. avc3 playback support varies by player. No database migration or Compose change.
