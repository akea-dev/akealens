# Troubleshooting by symptom

[1.1.0 development guides](README.md) · [First recording](QUICKSTART.md) · [Recorder diagnostics](RECORDER-DIAGNOSTICS.md) · [Backup and restore](BACKUPS.md)

Write down the camera name, recording site and local time before changing anything. Open **Diagnostics → System Health**. A healthy container confirms HTTP and database access. A live picture confirms the viewing path. To check the recorder, play a recent clip from the archive.

- **Nothing saved after a walk past the camera?** [Trace one motion event](#follow-a-missing-event).
- **Unsure whether a known event was saved?** [Read the Recording Integrity result](#recording-integrity).
- **Video works but a camera shows packet loss?** [Interpret ping history](#camera-ping-history).

## First checks

| Symptom | Where to start |
| --- | --- |
| Compose reports a missing bind address or network | Check `x-lan-ip` for the single-file LAN setup. For a proxy deployment, check the host address, external network name and any environment files. Run `docker compose config --quiet` from the deployment directory. |
| The container is healthy but the archive is empty | Check that recording is enabled on **Cameras**. Verify RTSP, ONVIF, camera detection, the callback route to TCP 8081 and local free space in **Diagnostics → System Health**. For a motion camera, verify **All motion** on a test camera before narrowing the policy. |
| The live player falls back to HLS | Check the selected transport, `GO2RTC_LAN_IP` and TCP/UDP 8555 on the LAN. For remote access review [TURN troubleshooting](../TURN-SETUP.md#troubleshooting). Talkback requires WebRTC. |
| A recording is missing or seems short | Compare the event time, archive time zone, camera permissions and deleted filter. Check pending work and [Recording Integrity](#recording-integrity) if it was active for the event. Monitoring cannot reconstruct observations from before it was enabled. |
| The NAS is unavailable | Check staging space, queue and credentials in **Storage**. Keep the local catalog and key. Follow [SMB recovery](SMB.md#recovery-and-limitations). |
| A diagnostic tab is missing | Sign in as administrator. Enable the relevant monitor in **Diagnostics → Diagnostic settings** and save. |
| The camera moves in an unexpected direction | On a development build, check [mounting, image rotation and model identification](PTZ.md#moving-and-inspecting-the-view) on the camera site. Check for active native tracking before moving it again. |
| Camera controls are missing or read-only | Check the camera's state, current [role](INSTALLATION.md#camera-permissions-and-default-credentials), source-site share and a recent capability check. PTZ Management alone does not allow changing native settings. |
| A remote site disappears or an operation times out | Check [Federation status and recovery](FEDERATION.md#operations-and-recovery). For a [managed write](FEDERATION.md#managing-cameras-on-another-site), refresh its pending result before considering another change. |
| A download or export is unavailable | Check playback, permissions, free space and [export limits](ARCHIVE.md#format-and-resource-limits). For a remote camera, check both sites’ grants and the source settings. The job may have expired or lost authorization. |
| Video works but audio is missing | Check browser permission and mute state, then compare the [actual recording format](RECORDING.md#verify-the-actual-format) with a recent file. Test talkback separately. |
| An update lost camera credentials | Stop and verify the data mount and original keys. Do not regenerate keys or downgrade in place. See [recovery and rollback](../UPDATE.md#rollback). |

For a new installation, run these read-only checks from the active Compose directory. Keep log output private.

```sh
docker compose config --quiet
docker compose ps
docker compose logs --tail 30 akealens
```

## Follow a missing event

For a camera set to 24/7, check the timeline even if there is no marker. The video stream can be recorded without a motion notification. For event recording, follow the steps in order.

1. **Trigger.** Check motion detection on the camera. For People only, verify that motion and a qualifying person transition both arrived. Use [All motion](RECORDING.md#motion-recording) for an initial test when appropriate.
2. **Delivery.** A successful RTSP or ONVIF test cannot prove that the camera can send an event back. Check [the callback route to TCP 8081](INSTALLATION.md#camera-connectivity), then look for a fresh event.
3. **Capture.** Look for recent frames and closed segments. Check disk reserve, queue age and recorder restarts. Wait for post-roll, segment closure, publication and indexing. Preserve [pending work or quarantine](RECORDING.md#recovery-after-damage) before attempting repairs.
4. **Playback.** Verify the site, camera, day, time zone and access. Look in [File View](ARCHIVE.md#file-view) for unindexed files. Compare the actual recording with the timeline.
5. **Evidence.** Check the [integrity verdict](#recording-integrity) if the monitor was running. To investigate a recurring incident, set up [bounded recorder diagnostics](RECORDER-DIAGNOSTICS.md#observe-for-48-hours).

**System Health** shows whether services and cameras are running and highlights anything that needs attention. Expand the service and storage sections for the underlying evidence. An enabled camera may be online before its first ONVIF notification. Expand a camera for actual observations and separately dated manual tests. Run camera or remote tests after a relevant configuration change or when stored test evidence is stale. Optional CPU/SoC or Linux/cgroup readings appear only where supported. The current view refreshes every 30 seconds and keeps recent state transitions for 30 days.

## Camera diagnostics and recording recovery

**Upgrading from 1.0.0?** In Stable, a successful test can change the saved password. Leave the password field blank or unchanged to reuse the saved login. If you enter a password and the test succeeds, Akealens stores it as the individual credential for this camera. The camera stops inheriting the Tapo default or named profile.

In **1.1.0 development**, **Test API authentication** tests a typed password once. This temporary test preserves the stored login, profile assignment and previous verification. To change the login, enter the password and choose **Test and use for this camera**. Review the camera and current source, then confirm. Only a successful check stores an encrypted individual password for API access and talkback. Future profile changes will no longer apply to this camera. Other cameras keep their assignments.

Choose the authentication method supported by the firmware. The diagnostics show RTSP and ONVIF separately from Tapo authentication. API authentication does not verify talkback. Camera settings show verified controls with live readback. Capabilities depend on model and firmware. Numeric motion sensitivity levels 1–10 map to 10–100 in the Tapo API. Baby cry detection uses presets. Test a readback after changing values.

If live or recorded video stops, start with the camera's network status, RTSP write progress, archive status, port access and free disk space. Invalid pending recordings stay available for diagnosis. Optional `QUARANTINE_KEEP_DAYS` and `QUARANTINE_QUOTA_GB` apply to completed quarantined events only.

The index samples both ends of each clip and checks metadata and timing. Damage in the middle of a clip may be detectable only during playback. Files without reliable timing are listed separately from timeline events. See [validation](VALIDATION.md) for sample coverage and physical checks.

If a Tapo login fails, respect the displayed wait before retrying. Do not guess alternate passwords. The local account used for RTSP and ONVIF can keep recording while the optional camera API is unavailable. Check [native settings and limits](TAPO-DEVICE.md) before changing anything.

## Recording Integrity

**Enable monitoring before an incident.** As an administrator, open **Diagnostics → Diagnostic settings**, enable **Recording integrity monitoring** and save. Walk in view of a camera, wait for the clip to finish, then select the date and camera under **Diagnostics → Recording Integrity**. Compare the result with [playback](ARCHIVE.md). The monitor starts off on new installations. [See the screen with simulated results](screenshots/guide/recorder-light.webp).

Akealens checks the events it received. A camera that overlooks a visitor or fails to send an alert can leave no event to check. Even complete event coverage cannot establish uninterrupted 24/7 recording.

| Result | How to interpret it |
| --- | --- |
| Covered | The verifier found evidence for the expected event window under its timing rules. |
| Pending | Check again after archiving and indexing. |
| Partial or Missing | Inspect confirmed gaps and compare the playable clip with received events. Look for coincident shutdowns or camera and storage faults. |
| Unknown or unverified | Some evidence was unavailable. Check timing, storage access and monitoring history. |

**Diagnostics → Recording Integrity** independently looks for valid saved video when a camera reports movement. Use the date and camera filters to see how many expected recordings were verified, were missing or incomplete, remain unverified, or are still being checked. The total includes unverified and pending results. Use **Recording anomalies** to focus on problems and **All notifications** to include acknowledged entries. Open an incident for receipt times and evidence. **Advanced diagnostics** shows monitor operation and stream observations. Acknowledgement applies to all administrators and retains the history. [How alerts work](RECORDER-DIAGNOSTICS.md#recording-integrity-alerts). An empty selection has insufficient evidence for a coverage result.

An existing explicit choice in the database survives an upgrade. Turning it off takes effect without restarting or interrupting recording, viewing, indexing or export. The monitor stops collecting data and checking archives. The page retains earlier results and lists the unmonitored time. Turning it back on starts a fresh observation period. Work still awaiting verification at the cutover is marked unverified, and a pre-roll that crosses the start of the new period cannot establish full-episode coverage. History follows the 30-day retention policy while monitoring is active. Older results keep their original verdicts and are labelled as using the earlier verification model, which could miss recorder decision failures.

### What the verifier can establish

The verifier saves detection facts using local receipt time before deriving its own obligations. A valid positive signal from either recognized motion source can establish a detection obligation. Parallel confirmations share an episode. Persistent disagreements can leave the full interval unverified while individual receipt times can still be checked. In People only mode, an associated person transition can qualify a motion episode. On receipt, it can be within one second before motion, during motion, or up to one second after it stops while the episode remains open. Person detections alone never start or extend an episode.

Checks run about once per minute and allow a bounded time for archiving and indexing. They compare actual video from the same camera with expected pre-roll, motion and post-roll. Timing comes from closed video segments and validated playback duration. A loss alert requires missing footage or a continuous gap of at least one second. Separate shorter gaps are never summed. See [timeline timing and coverage](TIMELINE-CLOCK.md) for the handling of older files and uncertain joins. If the archive is inaccessible or audit input is incomplete, results are marked unverified. The recorder and monitor share the notification transport, local clock, media index, host and storage. Physical movement or a transport failure that produces no receivable notification may go undetected.

New recorder segments use fragmented MP4 by default or fragmented MOV with original camera audio. During clip assembly, Akealens reads the video track’s sample timing from segment metadata and skips the media payload. It preserves discontinuities present in the segment clocks and uses the existing archive validation and index. A Healthy monitor can still show Unknown coverage if a clip lacks reliable source timing. An older archive or recovered partial assembly may remain Unknown even when the video is playable. An update keeps existing recordings and audit history and requires no reindexing.

## Camera ping history

A camera can ignore pings while recording normally. Compare the time of missed replies with the last recorded frames, storage activity and any restarts. Recording Integrity can mention repeated misses in an overlapping window if the camera has also answered pings. These observations cannot establish the cause of a gap, change its verdict or trigger recovery.

Camera ping monitoring defaults to on. Use **Diagnostics → Diagnostic settings → Camera ping monitoring** to change it live. Saved choices override `PING_HISTORY`. An explicit `PING_HISTORY=0` remains off because an old sample value is indistinguishable from a deliberate opt-out. On upgrade remove an inherited stock line or enable it in Diagnostic settings. **Diagnostics → System Health → Cameras → Ping** retains the previous 24 hours. A background task uses Linux ICMP datagram sockets and each active camera worker’s validated address. No ping binary, raw socket or extra container capability is needed. If the runtime denies ICMP, the panel reports that monitoring is unavailable.

The task staggers probes about five seconds apart per camera. Each completed two-minute window shows local start time, average latency of successful replies, replies over attempts and the percentage unanswered. Skipped probes do not count. The separate `ping-history.sqlite3` file keeps 24 hours of summaries while monitoring runs. Busy storage can leave blank windows. The main database is unchanged.

## Reporting a problem

When [reporting a problem](../CONTRIBUTING.md#report-a-problem-or-suggest-a-feature), include the footer version and build, the commit for development builds, camera model and firmware, transport and approximate time with time zone. Review [diagnostic exports](RECORDER-DIAGNOSTICS.md) before sharing. Omit private names, addresses, credentials and camera footage.

For suspected unauthorized access or exposure, follow the [private reporting instructions](../SECURITY.md).
