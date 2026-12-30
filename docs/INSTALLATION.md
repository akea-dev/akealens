# Install and operate Akealens

[Project overview](../README.md) · [Updates and rollback](../UPDATE.md) · [Remote access](../TURN-SETUP.md) · [Validation](VALIDATION.md)

## Optional features after initial sign-in

- Create or [restore a configuration backup](BACKUPS.md) as administrator. 1.0.0 accepts backups from [schema 25 through 27](BACKUPS.md#compatible-configuration-backups). On a replacement host create a bootstrap administrator first and keep cameras isolated until review completes.
- [Pair a remote site](FEDERATION.md) with a private HTTPS route and an explicit sharing policy. The [editable network diagram](diagrams/federation.drawio) includes the two-site test layout.
- [Install the Home Assistant component](HOME-ASSISTANT.md) on Home Assistant. Start with a single monitored camera. Test the browser route to Akealens before granting live video.

## Choose your installation

**First time?** Follow the [home setup guide](QUICKSTART.md) from download to playback.

| Deployment | Start here |
| --- | --- |
| Trusted LAN, direct HTTP | [Single Compose file](IMAGES.md#single-file-lan-setup) with a private host IP and an initial password |
| Existing Traefik network | [Traefik template and HTTPS route](TRAEFIK.md) |
| Published image with HTTPS proxy | [Docker Compose without Git](IMAGES.md#new-installation-without-git) |
| Existing installation | [Update and restore](../UPDATE.md) |
| Build from source with an HTTPS proxy | Follow the steps below |

## Test an upgrade in isolation

Keep the test host, data and archive independent. Do not connect a second recorder to cameras already in production.

For an upgrade test, follow the [restore checklist](../UPDATE.md#independent-restore-check) instead of generating new keys. Test both an interval without motion and a reported motion event. Wait for rotation and publication, play the quiet interval, and use the detection list to reach the event. Recording Integrity checks reported motion only.

## New LAN installation

The project has been tested with Tapo C200 and C210 cameras. Confirm RTSP and ONVIF support on the specific hardware and firmware, and enable camera motion detection. See the [model and hardware checks](VALIDATION.md#physical-raspberry-pi-and-camera-acceptance).

For this source build you need Git, Python 3 for the key examples, Docker Engine and Compose v2 on 64-bit Linux, an HTTPS reverse proxy and a Tapo camera with a local camera account. Have a DNS name and a valid TLS server certificate ready for the proxy. Modern browsers require HTTPS for the microphone and for Akealens' persistent login.

**Upgrading?** Work from the active deployment directory. Keep the existing ENV, keys, Compose overrides, proxy aliases and persistent paths. Follow the [update and rollback guide](../UPDATE.md) before starting the new image.

### 1. Clone and configure secrets

```sh
git clone https://github.com/akea-dev/akealens.git
cd akealens
umask 077
cp -n akealens.env.example akealens.env
chmod 600 akealens.env
```

Generate two independent keys on a trusted terminal and paste them into `akealens.env`. Keep them out of Git, logs and screenshots. Python's second expression generates a URL-safe 32-byte Fernet key with standard-library modules.

```sh
python3 -c 'import secrets; print(secrets.token_hex(32))'  # SECRET_KEY
python3 -c 'import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'  # ENCRYPTION_KEY
```

Set `PUBLIC_URL` to the LAN site such as `https://camera.example.com`, and set `TZ` to your local timezone. Preserve `ENCRYPTION_KEY` when updating or moving existing data so the camera credentials remain readable.

Create a separate `.env` next to `compose.yaml` with the Docker host’s private IPv4 address. Replace this example with the host address reachable from the cameras.

```dotenv
AKEALENS_BIND_IP=192.168.1.100
```

Compose reads `.env` to bind ports and construct the ONVIF callback URL. The service reads `akealens.env` for keys, time zone and the other application options. For direct LAN WebRTC, set `GO2RTC_LAN_IP` in `akealens.env` to the host address reachable by browsers. The camera itself uses a different address, for example `192.168.1.10`.

### Recording and system settings

Use **Settings → Effective settings** to find overrides and follow a link to the relevant editor. Select **Show where values come from** to distinguish installation defaults and saved changes. Camera exceptions appear separately. Addresses and credentials stay out of the summary. Recording policies describe the requested configuration. A current event can finish under the preceding policy. Global 24/7 temporarily takes precedence over a saved people-only rule. Changing it back reactivates that rule. **Profile** holds personal playback preferences.

Leave recording engine settings at their existing values unless a measurement suggests a change. The default six-second segment and 120-second rotation target avoid frequent file boundaries. Rotation needs at least five whole segments and at most 1800 seconds. The suggested adjustment requires an explicit choice. Keyframes and interrupted streams can change the duration on disk. Saved and ENV targets remain in place. A segment change requires a recorder restart.

**Advanced** shows the current RAM buffer usage and disk fallback count. The administrator footer shows the busiest memory scope and recorder mode while visible. Leave ONVIF state synchronization enabled for compatible devices. A camera that cannot answer still uses the event timeout. Opening settings does not request a status update or run a capacity test.

For local cleanup, network transfer and recording pause thresholds see [Storage](SMB.md#retention).

### 2. Prepare the storage and proxy network

Choose a local persistent path (the example uses `/srv/akealens`). Create it before starting Compose, restrict host access and ensure the container user can write to it. With the supplied image, use:

```sh
sudo install -d -m 0700 /srv/akealens
```

If you customize the runtime UID/GID, set ownership explicitly for that service. Attach any separate archive mount before starting and set `STORAGE_LOCAL_ROOT` to its path inside the container. The initial start must have enough space for the buffer, archive and exports.

For a new proxy network, choose an unused private subnet and reserve a proxy IP outside the dynamic pool. The example leaves `172.30.80.10` free for Traefik. Skip network creation if you have an existing proxy network. Inspect its IPAM and reserve a free address there.

```sh
docker network create --driver bridge --subnet 172.30.80.0/24 --ip-range 172.30.80.128/25 proxy
```

Point the reverse proxy at `http://akealens:8080` on this network and have it preserve the public Host and set the forwarded HTTPS scheme. Join the proxy to the external network with its reserved static IP. For a concrete Traefik example and checks after recreation, see [the reserved proxy address](../TURN-SETUP.md#reserve-the-proxy-ip-required-for-both-topologies).

If Traefik already has a server certificate for the LAN name, load a file-provider fragment like this. Add your configured `certResolver` under `tls` if using Traefik for certificate issuance.

```yaml
http:
  routers:
    akealens-lan:
      rule: "Host(`camera.example.com`)"
      entryPoints: [websecure]
      service: akealens-lan
      tls: {}
  services:
    akealens-lan:
      loadBalancer:
        passHostHeader: true
        servers:
          - url: http://akealens:8080
```

Set `TRUSTED_PROXY_IP=172.30.80.10` in `akealens.env`, substituting the actual immediate proxy IP. One proxy hop is assumed. Set `TRUSTED_PROXY_HOPS=1` explicitly for the TURN generator. Waitress ignores forwarded headers from other peers. Restrict access to the Docker network. Keep the backend TCP 8080 unpublished.

### 3. Start and record an event

Check the two addresses from step 1 before running Compose. Leaving `GO2RTC_LAN_IP` blank adds no explicit LAN candidate. Direct WebRTC can then fall back to HLS. Adjust the storage bind mount and the external network name if needed. The ports below are for private networks.

| Source → destination | Default port | Purpose |
| --- | --- | --- |
| Browser → proxy | TCP 443 | HTTPS, signalling, clips and HLS |
| Browser → Docker host | TCP/UDP 8555 | Direct WebRTC |
| Akealens → camera | TCP 554, 2020 | RTSP audio/video and ONVIF |
| Camera → Docker host | TCP 8081 | HTTP POST for ONVIF event notifications |
| Akealens → camera | TCP 443, 8800 | Optional Tapo settings API and talkback |

```sh
docker compose config --quiet
docker compose build akealens
docker compose up -d --no-build
docker compose ps
docker compose exec akealens python -m akealens create-admin
```

The interactive command prompts for the Akealens username and password. On success, `create-admin` prints `Administrator <username> created.` to standard output and exits with status 0. A duplicate username or a password shorter than eight characters produces an error on standard error and exits with status 1.

The container health check covers HTTP and SQLite. Camera reachability and recording have separate status in the UI.

For unattended provisioning, the first startup can instead create an admin from `ADMIN_USERNAME` and `ADMIN_PASSWORD` when no users exist. Skip the interactive command in this case. Remove the bootstrap variables once the account exists and recreate the container to clear them from its environment.

1. Sign in over HTTPS with the new Akealens administrator account. Choose **Cameras → Add camera**. Enter a name, the camera's address and the local camera credentials created in the Tapo app. Pick the initial recording quality. Leave Tapo access and mounting options for later if you do not need them. Review any shared defaults shown before saving. [Example form](screenshots/camera-editor/setup.png).
2. Choose **Save camera** and review [camera permissions](#camera-permissions-and-default-credentials) before activation. On **Overview**, select **Test connection and enable recording**. A check in **Diagnostics** only updates the diagnostic results. The optional Tapo account password is separate from the local account.
3. Verify that the camera is enabled and appears in **Live & Archive**. If you want independent recording checks for the first event, enable **Recording integrity monitoring** in **Diagnostics → Diagnostic settings** before triggering motion.
4. Walk through the camera's detection area, then let motion stop. Allow for post-roll, segment closure and indexing. Open the event and verify playback before and after the trigger. The ONVIF capability check alone cannot establish event delivery.
5. Review [camera permissions](#camera-permissions-and-default-credentials), retention and free space before adding other accounts or cameras.

Under **My profile**, each user can choose language, theme, preferred camera, live quality, opening sound and timeline zoom. A browser may require a click before playing sound. Microphone access requires a separate action.

## Camera connectivity

[![Camera connections and LAN ports. The camera sends events back to the Docker host on TCP 8081.](diagrams/camera-connectivity.svg)](diagrams/camera-connectivity.svg)

[Open full size](diagrams/camera-connectivity.svg) · [Editable draw.io file](diagrams/camera-connectivity.drawio) · [Streaming and recording](LIVE-STREAMING.md#streaming-and-recording)

Read the arrows as connection attempts. For example, the recorder opens RTSP to the camera, then video flows back. The three RTSP rows show possible uses of the same port. The connection test also probes RTSP with FFprobe.

**If live video works but events are missing**, check both directions. Akealens subscribes to the camera’s ONVIF service on TCP 2020. The camera then sends HTTP notifications to the private address advertised by `ONVIF_WEBHOOK_BASE_URL`. With the supplied [Compose configuration](../compose.yaml), that address is `http://<AKEALENS_BIND_IP>:8081`. Check that the camera can reach it across any VLAN or firewall. Trigger motion and verify that an event appears.

Camera settings and talkback use separate local Tapo services. Availability depends on firmware and credentials. Optional ping history measures reachability independently of recording.

## Settings and archive

Use the **?** next to a setting for its limits, examples and dependencies. The recording policy help follows the selected mode. In Advanced settings the rotation help updates the allowed range, step and number of segments as you edit the segment length. A conflicting value keeps its error and suggested correction in the form. Opening help does not submit the form. Use Escape or Close to return to the field.

**Storage** opens the overview. Select its **Settings** tab for retention, disk limits and SMB. The help for early transfer or deletion follows the current SMB mode. Confirm the consequences before saving. The personal live and diagnostic preferences available to your account remain under **My profile**.

- The Settings page saves overrides in `/data/application-settings.json`. Reset uses ENV defaults. Invalid settings files are left intact for repair. go2rtc enablement/address changes require container recreation or restart. Changing the buffer segment length restarts camera workers. Reserve and motion settings are applied without replacing healthy workers. See [Recorder diagnostics](RECORDER-DIAGNOSTICS.md).
- New cameras are available to Administrator and User accounts by default. Choose a custom role to require explicit camera access. Administrators manage accounts, cameras and storage. HTTPS sessions can be remembered for up to 30 days and revoked under **My profile**. HLS does not carry microphone talkback.
- **Settings → Integrations → Remote Access & TURN** shows whether TURN is configured and enabled. **Effective settings** distinguishes a saved preference from current service availability. TURN cannot issue new credentials if WebRTC was disabled at startup or is now switched off. When the two WebRTC values differ, review the pending restart even after resetting the preference to its default. These views only read existing observations. A last media timestamp requires an actual WebRTC consumer on the corresponding stream, its selected relay matching an offered endpoint on the configured TURN server, and a positive media byte count. Issuing credentials, gathering ICE candidates and playing a direct LAN stream do not establish use. This is evidence of transmission, not playback or uninterrupted availability.
- Akealens samples the private local gateway once three seconds after a remote video answer, at most once per five seconds or thirty seconds after a positive observation. Short sessions, slow setup and unavailable counters can leave the status unknown. The server keeps only a UTC timestamp after sampling, marks it historical after five minutes and clears it on restart or a TURN configuration change. A newer failed diagnostic is shown separately. Opening the settings does not start a probe. Run the explicit diagnostics when needed.
- **Advanced settings → Maximum concurrent HLS cameras** limits active cameras to 1–8 (default 8). The ceiling leaves headroom during camera switches and starts no idle producers. Viewers share one FFmpeg process per camera, profile and route. A camera can have two shared profiles and one direct emergency producer during a transition. At capacity, existing cameras remain accessible and a different camera waits for a slot. Lowering the limit leaves current viewers connected. Idle cameras release their slots after about 35–38 seconds.
- Start with the smallest limit you need. Each extra camera requires CPU, RAM and space in the shared 64 MiB HLS tmpfs. The app refuses a new producer below 8 MiB free. This check cannot reserve future space for bitrate spikes. Monitor recording continuity and free space, particularly with HD or video re-encoding.
- In **Advanced settings → HLS stream profile**, SD uses the camera substream (`stream2`). HD uses its main stream (`stream1`, default). This is a preference for new playback. A stalled HD player can switch to shared SD. A failed or disabled gateway permits direct emergency playback using the other camera profile (HD recording → SD playback, SD recording → HD playback). All HLS paths are receive-only. See [live paths and recovery](LIVE-STREAMING.md). The player reports the actual profile. Recording and WebRTC quality remain independent.
- HD can increase network traffic considerably. Allow the stream bitrate per viewer on the outgoing link. A main stream using a codec unsupported by the browser may not play with video copy. Start with SD and check camera connection limits before switching to HD. See [HLS test results](HLS-VALIDATION.md).
- [Camera permissions](#camera-permissions-and-default-credentials) determine whether an account can hide recordings, permanently delete them or choose between both actions. Hiding affects all regular users. Only administrators can view and restore hidden clips. Retention limits still apply to hidden clips. A hidden clip invalidates previous export links for the camera. Deleting a camera is a separate operation that removes its entire archive and working directories.
- Exports skip hidden, missing or invalid clips and require compatible video/audio formats. The index stores validated duration and full stream signatures keyed to the recording's identity and timeline metadata. The bounded background indexer handles new or missed recordings. Duration-only entries remain usable on the timeline and get full validation when selected for export. A warm export links unchanged recordings, copies the video and creates the MP4 with `+faststart`. It converts G.711 audio to AAC when needed. Preparation counts files. Merge progress uses output timestamps when durations are available. The archive must support hard links and finalized files should be treated as immutable. Replace files rather than editing an indexed MP4 in place with its original timestamp.
- An export can run for up to 30 minutes. Finished downloads stay available for up to 180 minutes by default (adjustable from 30 to 1440 minutes). Disk pressure, reaching the three-job limit, a deleted recording or a restart can remove access sooner. Clips with incompatible video or audio formats remain individually downloadable.
- Retention can permanently delete clips based on age, archive quota and free space. Setting the reserve to zero disables reserve-based eviction. Recording still needs more than 1 GiB free, or more than the configured reserve when that is higher.

## File view

In **Live & Archive**, open **Activity → Open in File View**. The current camera and day are preselected. Check the archive time zone, adjust the range and refresh. A date alone covers the whole day. With explicit times, the start is included and the end excluded. Matching clips appear in full even when only part overlaps. Use the read-only recent list for pending, unindexed or older files.

**This page** selects the visible rows. **Select all matches** includes other pages of the current result. Review the count, size, cameras and time range before confirming. The preview includes matching parts of multi-file events. Incomplete sets are skipped. Refresh after changes or if a selection expires. [Desktop](screenshots/files-1180.png) · [Mobile](screenshots/files-390.png).

The timeline and File View use the same [camera permissions](#camera-permissions-and-default-credentials). If a role allows only one deletion method, the confirmation offers just that method. Check the warning before proceeding. **Hide recording** hides footage from all regular users while retaining the files under the existing retention rules. **Delete permanently** removes the selected footage and metadata after an explicit warning. This cannot be undone.

File View offers only methods allowed for **every** camera in the selection. For example, if one camera allows only hiding and another allows only permanent deletion, select their recordings separately. A rights change can invalidate the confirmation or stop a multi-batch operation. For [remote cameras](FEDERATION.md#changing-recordings-at-the-source), File View uses the controller's time zone and the timeline uses the source's. Select a remote camera or the combined group to include shared recordings. Verify unconfirmed results at the source before taking further action.

## Controlled stops and recorder changes

The supplied Compose service gives Akealens 60 seconds to stop. Keep this value in overrides and update tools. [Existing installations](../UPDATE.md) must recreate the service to adopt it. SIGTERM starts a shared 55-second budget. Idle workers finish promptly. Active workers keep accepting motion and post-roll for up to 30 seconds in parallel. A file rotation alone does not finish an episode. The remaining time lets FFmpeg close its upload and the controller protect the journal and selected segments before optional assembly. A subsequent start resumes pending work. Hung storage, SIGKILL and power loss can still lose open or volatile media.

A settings save records the desired values immediately. Changing the buffer segment length drains and restarts the affected recorder workers. Motion policy, pre-roll, post-roll and timeout changes apply between events. Synchronization and disk reserve changes do not require a worker restart. Repeated edits use the latest valid settings without extending the wait. Rotation alone applies at the next part. Changing the RAM switch affects new writes without restarting the recorder. Account and appearance changes leave recorders running. Camera connection or credential changes, disable and deletion skip the natural wait. A writer that takes too long retains its files until it exits. Refresh Settings for the pending or delayed notice and inspect camera and storage health if it persists.

![Pending recorder change](screenshots/recorder-pending.png)

ONVIF subscriptions belong to camera workers. A replacement subscribes again and accepts a confirmed active state, including an initialization notification. Some cameras only send changes. No motion is inferred across the gap. The observation and first completed segment can resume at different times. Keep the existing archive mount in place until all pending recordings have published. There is no live storage migration.

**Recording Integrity** checks expected footage independently using receipt times, qualification and post-roll. A planned stop can still leave Partial or Missing footage. History identifies planned shutdown or recorder reconfiguration when a measured gap overlaps the interruption. This is timing evidence and cannot exclude a simultaneous stream or storage fault. Monitoring interruptions appear separately. During recovery, a recent check can show Pending while publication or indexing finishes. A stale check, unverified index after ten minutes, or outstanding staging after an hour can show Unknown and retry. An unconfirmed handoff means persistence could not be established. A confirmed checkpoint can still have missing media. Unknown remains appropriate for insufficient evidence. Disabling monitoring leaves recording enabled and stops audit collection.

![Simulated four-second gap during recorder reconfiguration](screenshots/recorder-interruption.png)

## Recording duration and export

In **Settings → Advanced → Recording Engine**, choose the buffer segment length and **Recording clip rotation interval (seconds)** together. The segment can be 2–30 seconds. The interval must span at least five nominal segments, in whole multiples up to 1800 seconds. For example, changing the segment from 5 to 7 seconds makes a 60-second interval invalid. Select **Use 63 s** or enter another multiple before saving.

The interval is a target. With 5-second segments, 5 seconds of pre-roll and a 30-second interval, the first MP4 can run for roughly 35–40 seconds. Files rotate on closed segment boundaries. Event end and post-roll determine the last part.

![Six nominal segments per recording clip](screenshots/clip-rotation.png)

The optional environment values are `BUFFER_SEGMENT_SECONDS`, `MAX_CLIP_SECONDS` and `MAX_EXPORT_HOURS`. Omit the clip override to derive the smallest valid multiple at or above 120 seconds (126 for 7-second segments). Reset restores deployment defaults. An invalid explicit pair locks edits and logs a configuration error. Repair the deployment or the preserved settings file and restart. No database conversion or historic video rewrite is needed.

Changing only the rotation interval applies at the next part or new event. Changing segment length drains and restarts the recorder. The journal retains the previous pre-roll and nominal segment length for queued media. A restart can interrupt capture. Recovered active footage is marked interrupted and fresh motion starts a separate episode. ONVIF freshness and post-roll remain independent. During long motion or post-roll the recorder waits for a closed successor and assigns each crossing segment to its preceding file. Keyframes, the first pre-roll and the last post-roll affect actual file length.

On each visible day the timeline groups adjacent finalized parts from the same camera, even across motion event IDs, when the measured gap or overlap is at most 150 ms. Interruptions, missing parts and deleted clips break continuity. This display rule never changes the recorder, files or Recording Integrity evidence. Clock overlap alone does not prove that frames are duplicates, so stream copy preserves the original samples.

Start anywhere in the sequence. **Download** prepares one MP4 for a closed multi-file sequence using the existing export limits and format checks. Wait for the export link below the timeline. During recording the button stays disabled. Single files download directly. For a sequence made up of separate events the download covers the selected day's group of files. Deletion and restore still apply to the original episode of the selected part.

The timeline shows finalized footage separately from recording or processing ranges. Use the timeline to jump to a different part. Compatible fragmented MP4 files play through a sliding browser buffer. Individual-file fallback can pause on transitions. Select the next calendar day to follow an episode past midnight. Older recordings without an episode ID remain independent. Hiding, restoring and purging a closed episode affect its retained parts. Archive retention still acts on individual files. Incomplete groups may require index recovery before these actions are available.

![Time selection in the archive timezone](screenshots/export-range.png)

Expand **Export** below the timeline. Set both local dates and times in the indicated archive timezone, then use the movie button. The end is excluded. Choose past times and avoid repeated or nonexistent times at daylight-saving changes. Only indexed, finalized recordings are eligible. Retry after processing finishes if the newest recording is absent. Empty intervals are omitted. The default elapsed limit is 24 hours even if little motion occurred. Administrators can set 1–24 hours under **Settings → General → Export & Downloads**, alongside the export switch and retention time. Switching export off keeps both limits for later. This also limits event MP4 generation. For a longer episode, export a shorter interval.

**Check the included times before sharing.** The result shows the camera, archive timezone, **Requested** interval, **Included** source interval and video duration. Each time includes its UTC offset so you can distinguish the two occurrences of a repeated hour. When the recorded timestamps cover only part of the video, the result warns you and shows only the known interval. Review the warning and tick the confirmation box to reveal the download link if the interval is incomplete or extends outside your selection.

This applies to local and federated exports. Editing either time, selecting another camera or changing the archive day clears the result and confirmation. The old job can still finish on the server. If the server is busy, wait for it to finish and submit your new selection again.

The server copies video from authorized recordings that intersect the request. It can extend a cut to surrounding keyframes. Uncertain timing, reordered frames or a small timing gap elsewhere in the same clip can require the entire clip. **An eight-second request can include two minutes of video even when zero seconds are missing.** Missing time measures unavailable footage inside the request. Gaps are omitted from playback and overlapping footage may repeat. The source interval can therefore differ from the video duration. Legacy times are estimates.

The elapsed limit applies to the request. Additional footage across the job is limited to one hour. If the export fails, try smaller ranges or individual downloads. The server ignores the legacy `align` flag. See [validation and limits](VALIDATION.md#episode-and-range-validation).

## Recording buffer and recovery

**Settings → Advanced → Recording Engine** enables RAM buffering by default. Set `RAM_BUFFER_ENABLED=0` to use disk throughout. The recorder, Quick and Full allocate on demand. There is no buffer size or test allowance to configure.

Linux usage is `1 − MemAvailable / MemTotal`. Akealens also checks usage against every visible finite cgroup memory limit, including ancestor limits and cgroup v2 `memory.high`. A write must fit in every scope. At 95% usage, or if a write would exceed 95%, the recorder switches to temporary disk storage. The same rule applies when starting on a busy host. Missing readings also cause fallback. After five monitored seconds below 90% in every scope, new segments can use RAM again. A sample at 90% or above interrupts recovery. A gap longer than two seconds restarts the observation period.

The service and capacity process share an admission lock. Live writers take priority. Each admitted chunk reaches RAM before the next sample, so existing buffers and concurrent writes are counted once. The private recording tmpfs at `/run/akealens-recording` can retain its existing size. Linux anonymous memory files extend it automatically when full or absent. No mount change or additional privilege is required. Both types of volatile storage may use swap. If memory allocation fails, the recorder copies the open segment prefix to disk and continues the same upload. It still checks the disk reserve. Expired data and safely persisted copies release their pages.

The event journal records motion and its time window. Completed pre-roll and event segments are synced and atomically handed off on the persistent filesystem, including during long events and post-roll. The archive worker separately assembles, validates and publishes clips. On restart the recorder reconciles interrupted handoffs and tries to recover unfinished events. Recoverable source segments remain available for retry, and repeated assembly failures are retained under `buffer/quarantine`. Incomplete disk writes are retained as `.incomplete` for inspection.

**Recovery after damage.** A bad journal row no longer discards independent,
qualified work. Conflicting file or episode identities, ambiguous qualification
and unreadable JSON require manual inspection. The controller pins closed disk
segments and the damaged journal under that camera’s `buffer/quarantine`
before replacing the journal. The original journal is also accessible as
`motion-journal.corrupt-*.json`. These are hard links on the same filesystem.
Keep a separate backup. The recovery limit per camera is 32 sets, 4,096 files
per set and 2 GiB of logical payload in total. If that limit, a filesystem
failure or low space prevents protection, the controller reports an error
and retries without clearing the journal or pruning its sources. Check free
space promptly. A journal larger than the 4 MiB inspection limit also stays
in place for manual review. Preserve the stopped recording tree and matching keys before
reviewing or moving evidence. Configured quarantine retention applies to
completed sets. Never place unverified files directly in the archive.

An MP4 or MOV already renamed but still awaiting journal acknowledgement
is compared with its retained input tracks on replay. A playable prefix or
different payload is isolated and the recorder retries from available
segments. Actual camera gaps can remain. A pending index or unresolved
handoff alone cannot establish missing footage. Normal new assemblies
do not perform this extra comparison.

When several cameras finish together, an archive lock can briefly delay
publication. The recorder can reuse its original validation result for up to
30 seconds while waiting for the lock. Waiting never extends that interval.
The result is consumed once, after both publication locks are held. A restart,
expired result, changed file or changed metadata requires a fresh check.

A power cut can lose footage in the open segment, footage whose event has yet to be detected and files still waiting to sync. Physical durability depends on the drive and filesystem honouring flushes. Shorter segments reduce the normal handoff interval and increase filesystem work. Keyframes, delayed notifications and slow storage affect the interval. Keep the persistent disk reserve of at least 1 GiB above expected recording and archive needs. The reserve does not apply to tmpfs.

## Diagnostics and system capacity

**System Health** shows whether services and cameras are running and highlights anything that needs attention. Expand the service and storage sections for the underlying evidence. An enabled camera may be online before its first ONVIF notification. Expand a camera for actual observations and separately dated manual tests. Run camera or remote tests after a relevant configuration change or when stored test evidence is stale. Optional CPU/SoC or Linux/cgroup readings appear only where supported. The current view refreshes every 30 seconds and keeps recent state transitions for 30 days.

Choose 1080p or 1440p (2K) in **Diagnostics → Camera capacity**. **Quick Test** gives a preliminary estimate using fewer stages. **Full Benchmark** tests more stages, adds a brief burst of overlapping motion and live viewing, and can check skipped camera counts after a capacity limit if production and system load recover. Either test can be cancelled. Short recording windows usually allow the Quick Test to finish in a few minutes. Longer pre-roll, post-roll or segment settings extend the test, up to 15 minutes for Quick and 35 minutes for Full.

Open **Simulated recording profiles** to check the assumptions. Virtual cameras repeat the enabled local cameras' effective recording profiles, interleaving motion, people-only and continuous modes and their audio paths. A small stage may cover only part of a large installation. With no enabled cameras the reference profile follows system defaults. The selected H.264 fixture runs at 20 fps with two-second keyframes and nominal video rates of 2.4 Mbit/s (1080p) or 4 Mbit/s (1440p). The test uses loopback RTSP with 8 kHz mono G.711 A-law for either AAC encoding or native MOV recording, and video alone for a camera reporting no audio. It follows the observed recorder format, including an AAC fallback, or the preferred format while detection is pending. A change in effective audio or integrity monitoring invalidates the estimate.

The test uses real buffering, assembly, local publication and indexing in isolated directories. After a quiet warm-up, groups of cameras report overlapping motion with aligned end times. People-only profiles also receive a person event. Event profiles use their own pre-roll and post-roll. Continuous profiles must publish at least two clips per stage. For this simulation only, long continuous rotations are shortened to five segments in Quick or ten in Full. The profile lists the shorter interval where applicable. More frequent file changes can add work. With integrity monitoring enabled the test performs bounded stream inspections, excluding persistent audit history and delayed checks. A short live read, paced archive read and bounded export exercise the first profile, including AAC conversion for native clips. The test verifies the recorded audio path for each virtual camera.

The recorder and simulator share finalization slots. On a four-core Pi two clips can be assembled and checked concurrently. Capture proceeds during the wait. The stage includes publication, a quiet observation period and up to 35 seconds for controlled shutdown, journal replay and publication of the last partial rotation. Each simulated camera must cover the requested windows. A second wave of motion must be accounted for even when the first clip has already arrived. Archive delay is measured from the requested end and includes waiting for closed segments. A delay above two segment lengths plus 15 seconds limits the estimate. CPU protection remains active during this work.

The estimate includes the simulator's CPU cost. Process-level samples may miss short-lived tasks. The test does not open extra sessions on physical cameras or publish simulated video to the live gateway or SMB. Network storage, source bitrate peaks, concurrent viewers and long-term reliability need separate verification. Each stage can use up to half of the free disk space above the reserve on each filesystem. The reserve is the configured minimum (at least 1 GiB) plus 0.75 GiB. Recorder and archive directories on the same filesystem share this allowance. The test counts allocated blocks once, decreases the allowance if other writers need space and frees completed test media before the next stage. A storage safety stop gives no recommendation. A partial result does not establish the upper camera limit.

**Diagnostics** shows the highest passing total with and without temporary spill. A missing observation means no simulated stage passed in that mode. Each stage lists peak synthetic buffer bytes, peak overall memory utilisation and its scope, changes of mode, reasons and temporary disk bytes. The spill total combines the bytes written by real and simulated cameras during that stage. The two counts are also shown separately. A live-only spill counts even if its segment started before the stage. Spill includes the copied prefix of a partially buffered upload. Deliberate RAM-off operation, normal persistence, archive publication, playback and export do not contribute to that byte count. A passing disk-backed stage counts fully. High memory utilisation alone cannot stop a test. Actual memory stalls, storage pressure, delayed publication and production failures still matter. The last result per resolution replaces the earlier one.

The result starts with the estimated number of additional cameras and shows how many are enabled, successfully tested and recommended in total. The recommended total is the highest fully passed total of real plus simulated cameras, multiplied by 0.90 and rounded down. Passing all attempted stages estimates capacity under the tested conditions without establishing the upper limit. Open **Advanced benchmark details** for stage evidence and limiting factors. Sustained host or container CPU load limits a stage at 70% mean or 85% p95 during regular load, with at least three elevated samples for the p95 criterion. A busy individual CPU core is reported as a warning. During synthetic load, the CPU protection stops the stage after at least six seconds of consecutive intervals averaging at least 95% host CPU or 95% container CPU. Samples normally span about two seconds and include the first elevated interval. Measured quota throttling retains its separate 12% threshold. A single burst resets the count when the load falls again. Missing or delayed measurements can end the run. Recording health, temperature, memory, storage and service protections apply throughout, including during bursts.

The enabled cameras continue recording during the test. Synthetic work uses isolated directories and reserves limited RAM and disk space. A critical condition or production recording problem stops further load. The last result for each resolution is saved independently, and selecting the resolution displays it. Results from older methods, before a relevant configuration change, or older than 30 days are marked outdated. Local RTSP does not measure camera Wi-Fi, WAN, browser WebRTC decoding or long-term storage capacity. The recommendation is advisory.

## Camera diagnostics and recording recovery

See the [camera diagnostics screenshot](screenshots/camera-diagnostics.webp) for an example of the connection and authentication results.

**Diagnostics** shows RTSP and ONVIF separately from Tapo API authentication. Choose the authentication method supported by the firmware. When a Tapo account password is saved, leave the masked field blank to reuse it. **Test API authentication** checks a typed password once. The result is temporary. It leaves the saved login, its profile link and previous verification unchanged. To change the login, enter the password and choose **Test and use for this camera**. Review the camera and current source, then confirm. Only a successful check stores an encrypted individual password for API access and talkback. Future profile changes will no longer apply to this camera. Other cameras keep their assignments. API authentication does not verify talkback. Camera settings show verified controls with live readback. Capabilities depend on model and firmware. Numeric motion sensitivity levels 1–10 map to 10–100 in the Tapo API. Baby cry detection uses presets. Test a readback after changing values.

If live or recorded video stops, start with the camera's network status, RTSP write progress, archive status, port access and free disk space. Invalid pending recordings stay available for diagnosis. Optional `QUARANTINE_KEEP_DAYS` and `QUARANTINE_QUOTA_GB` apply to completed quarantined events only.

The index samples both ends of each clip and checks metadata and timing. Damage in the middle of a clip may be detectable only during playback. Files without reliable timing are listed separately from timeline events. See [validation](VALIDATION.md) for sample coverage and physical checks.


## Troubleshooting

| Symptom | Where to start |
| --- | --- |
| Compose reports a missing bind address or network | Check the project `.env`, host IPv4 and external network name. Run `docker compose config --quiet` from the deployment directory. |
| The container is healthy but the archive is empty | Check that recording is enabled on **Cameras**. Verify RTSP, ONVIF, camera detection, the callback route to TCP 8081 and local free space in **Diagnostics → System Health**. Try **All motion** while testing event delivery. |
| The live player falls back to HLS | Check the selected transport, `GO2RTC_LAN_IP` and TCP/UDP 8555 on the LAN. For remote access review [TURN troubleshooting](../TURN-SETUP.md#troubleshooting). Talkback requires WebRTC. |
| A recording is missing or seems short | Compare the event time, archive time zone, camera permissions and deleted filter. Check pending work and [Recording Integrity](#recording-integrity) if it was active for the event. Monitoring cannot reconstruct observations from before it was enabled. |
| The NAS is unavailable | Check staging space, queue and credentials in **Storage**. Keep the local catalog and key. Follow [SMB recovery](SMB.md#recovery-and-limitations). |
| A diagnostic tab is missing | Sign in as administrator. Enable the relevant monitor in **Diagnostics → Diagnostic settings** and save. |

When reporting a problem include the footer version and build, camera model and firmware, transport and approximate time with time zone. Review [diagnostic exports](RECORDER-DIAGNOSTICS.md) before sharing. Omit private names, addresses, credentials and camera footage.

## Factory settings

The authoritative field list is [runtime_settings.py](../source/akealens/runtime_settings.py). Change the field metadata there first. Update the commented ENV examples and the acceptance table in [test_factory_defaults.py](../tests/test_factory_defaults.py) together. These tests check type validation, the complete default snapshot and the deployment example. Recording Integrity uses INTEGRITY_DEFAULT in the same module and stores its explicit choice with SQLite audit epochs. NAS policy is configured per destination.

For UI-managed fields, saved overrides take precedence over explicit environment values and then the factory baseline. Default labels show the reset baseline. ENV marks explicit deployment values. Reset removes saved overrides for the selected group. Diagnostics reset also disables Recording Integrity. Infrastructure keys and secrets remain outside UI reset. Review [upgrade behavior](../UPDATE.md) before resetting retention.

The recording baseline is all motion, 10 seconds before, 25 seconds after, 6-second segments and 120-second rotation. New installations keep 30 days, reserve 2 GiB and have no total quota. See [the complete list](../akealens.env.example) for all ENV-backed controls. TURN and TURN over TLS are off. The HLS ceiling allocates no streams until requested.

## Camera permissions and default credentials

Open **Security → Users** to create an account or change its role. Every account has one role. New accounts default to **User**. Assign a custom role before giving someone credentials if they should only see specific cameras.

| Role | Current cameras | New local and newly shared cameras |
| --- | --- | --- |
| Administrator | System administration and all available camera rights. Remote hiding and permanent deletion require individual grants. | All available rights except remote hiding and permanent deletion |
| User | Existing rights are preserved. Administrators can restrict each camera or reset the role. | Live, Talkback, PTZ Control, Archive and local hiding, within any sharing site's limits |
| Custom | A new role starts with no access | No rights until granted |

Under **Security → Roles**, select or clear all cameras, a site, a camera or one function across cameras. The **?** button explains the permissions. A dash means only part of a group is selected. Unavailable rights are disabled. Talkback and [PTZ](PTZ.md#grants) require live video and sound. **PTZ Management** includes **PTZ Control**. Clear Control to turn off both. Only the PTZ column headers grant PTZ across cameras. They skip red cells, which mark earlier combinations or site limits. Open **?** in the row to review those rights, then select a checkbox or **×** for Off and save to change them. New cameras start with PTZ Control for User.

**Archive** covers playback, file downloads and clip export for one camera. The recording site can turn off clip creation without affecting individual downloads. A **Playback only** notice identifies an older, narrower grant. Review the role, affected accounts and camera, then explicitly select **Upgrade to Archive** to add downloads and clip export. Saving the form, selecting all or copying a role keeps that restriction. Playback already delivers media bytes that a viewer can save independently of the download controls.

For each local camera, **Soft Delete** (hide recordings) and **Hard Delete** (permanently delete recordings) are independent. Both require archive access. Clearing **Archive** clears both permissions. Selecting a camera, site or all cameras leaves permanent deletion unchecked unless you have already granted it. Enable that right explicitly in its own column. A copied role also starts with permanent deletion unchecked. An upgrade from Beta 15 preserves the ability to hide recordings for existing local archive viewers and leaves permanent deletion with administrators.

For User and custom roles, each deletion column header also applies to [eligible remote cameras](FEDERATION.md#changing-recordings-at-the-source). The site, camera and **All cameras** checkboxes never grant remote deletion. The Administrator role requires a separate choice per remote camera. The source site limits the available actions and is the only site that can restore hidden recordings.

| Hide | Delete permanently | Regular user experience |
| --- | --- | --- |
| No | No | No deletion action |
| Yes | No | Delete with the usual confirmation |
| No | Yes | Delete with an irreversible deletion warning |
| Yes | Yes | Choose a method and confirm the result |

The checked boxes show each camera’s selected rights. A sharing site can withhold a camera or action. Unavailable grants remain stored and may apply again when sharing resumes. Inactive accounts do not receive access until reactivated.

Check **Affected accounts**, enter your administrator password and save. Changing an account's role signs it out. Changing a role's rights invalidates existing media grants and can interrupt active streams. Refresh an open tab to see newly available cameras. Reassign every account before deleting a custom role. The two built-in roles cannot be renamed or deleted. Keep at least one active local administrator.

The upgrade from Beta 15 keeps existing role assignments. Older installations may already have custom roles named after the account and its number. Those roles preserve previous exclusions and site restrictions. Review them before switching accounts to **User**, which also receives future cameras automatically. The [sharing site](FEDERATION.md#access-and-playback) limits all remote rights, including administrator access.

Under **Security → Credentials**, manage the local account used for RTSP and ONVIF separately from the optional Tapo password for device controls and talkback. Each type can have one default. New cameras inherit the recording site's configured defaults. For each camera choose the default, a named profile or individual values independently. Select no Tapo password to omit talkback credentials. Reassign cameras before removing a profile in use. Review the affected names before confirming a shared change. The encryption key must stay with the database.

For a [managed camera](FEDERATION.md#choosing-the-login-for-a-managed-camera), an administrator can also copy a selected profile from the managing site. Confirm each login separately. The receiving site stores an encrypted individual assignment for that camera. Later changes to either site's defaults leave this copy unchanged.

Use **Overview** to test a camera or deactivate it. Deactivation ends live sessions and recording after a controlled stop. Pending work remains protected. Existing footage stays available under the same permissions and retention rules. Select **Test and reactivate** to resume only after a successful connection check. A profile change never reactivates a manually disabled camera. After changing a local account, check the results for the previously active cameras. Correct any failed account and test again.

**Connection** controls the address, stream and assignments. **Recording** shows individual overrides and effective values. A global 24/7 policy preserves the individual settings for later use. **Camera features** covers orientation and talkback. A saved password alone does not prove the speaker works. **Advanced** contains technical details and removal. Switching tabs keeps unsaved inputs for the current camera. Save changes before switching cameras.

For a Tapo API authentication error, check the password and the camera's lockout state. Diagnostics lets you retry manually after the displayed wait. RTSP recording, ONVIF and live viewing continue when their own camera connection is working.

## Persistent paths

Keep `tapo.db`, `application-settings.json`, `capacity-result-*.json`, camera directories under `users/<namespace>/camera-<id>/` and the archive under `videos/<namespace>/camera-<id>/` or your configured archive mount. The camera ID and historical namespace remain stable. 1.0.0 uses the same database schema (27) as RC1. Upgrading from Beta 15 applies migrations 26 and 27 automatically. Back up the stopped installation before updating. Back up the entire data volume, the separate archive if present, both environment files, Compose overrides and any remote-access secrets together. Follow the [stopped snapshot procedure](../UPDATE.md#before-changing-the-running-service). Keep current and older deployment keys available for rollback.

Use [validation](VALIDATION.md) for development commands and the [third-party notices](../THIRD_PARTY_NOTICES.md) before distributing source or images.

### Recording Integrity

**Diagnostics → Recording Integrity** independently looks for valid saved video when a camera reports movement. Use the date and camera filters to see how many expected recordings were verified, were missing or incomplete, remain unverified, or are still being checked. The total includes unverified and pending results. Use **Recording anomalies** to focus on problems and **All notifications** to include acknowledged entries. Open an incident for receipt times and evidence. **Advanced diagnostics** shows monitor operation and stream observations. Acknowledgement applies to all administrators and retains the history. [How alerts work](RECORDER-DIAGNOSTICS.md#recording-integrity-alerts). An empty selection has insufficient evidence for a coverage result.

An administrator can change **Recording integrity monitoring** under **Diagnostics → Diagnostic settings**. It is off on a new installation. An existing explicit choice in the database survives an upgrade. Enable it and save to make the Recording Integrity tab available. Turning it off takes effect without restarting or interrupting recording, viewing, indexing or export. The monitor stops collecting data and checking archives. The page retains earlier results and lists the unmonitored time. Turning it back on starts a fresh observation period. Work still awaiting verification at the cutover is marked unverified, and a pre-roll that crosses the start of the new period cannot establish full-episode coverage. History follows the 30-day retention policy while monitoring is active. Older results keep their original verdicts and are labelled as using the earlier verification model, which could miss recorder decision failures.

The verifier saves detection facts using local receipt time before deriving its own obligations. A valid positive signal from either recognized motion source can establish a detection obligation. Parallel confirmations share an episode. Persistent disagreements can leave the full interval unverified while individual receipt times can still be checked. In People only mode, an associated person transition can qualify a motion episode. On receipt, it can be within one second before motion, during motion, or up to one second after it stops while the episode remains open. Person detections alone never start or extend an episode.

Checks run about once per minute and allow a bounded time for archiving and indexing. They compare actual video from the same camera with expected pre-roll, motion and post-roll. Timing comes from closed video segments and validated playback duration. A loss alert requires missing footage or a continuous gap of at least one second. Separate shorter gaps are never summed. See [timeline timing and coverage](TIMELINE-CLOCK.md) for the handling of older files and uncertain joins. If the archive is inaccessible or audit input is incomplete, results are marked unverified. The recorder and monitor share the notification transport, local clock, media index, host and storage. Physical movement or a transport failure that produces no receivable notification may go undetected.

New recorder segments use fragmented MP4 by default or fragmented MOV with original camera audio. During clip assembly, Akealens reads the video track’s sample timing from segment metadata and skips the media payload. It preserves discontinuities present in the segment clocks and uses the existing archive validation and index. A Healthy monitor can still show Unknown coverage if a clip lacks reliable source timing. An older archive or recovered partial assembly may remain Unknown even when the video is playable. An update keeps existing recordings and audit history and requires no reindexing.

### Camera edits and estimates

[Overview and recording examples](measurements/camera-editor.md) show synthetic camera data and the checks behind these changes.

Switching camera sections keeps edits in the open page. **Unsaved changes** marks the affected sections. Save the intended form before switching cameras or leaving. A confirmation offers to discard other edits. Akealens never stores a draft password in browser storage. If someone changed the camera or a credential profile, check the current values in another tab before reloading.

**Overview** shows the current recording rule, configured format and observed recording audio separately. Expand **Diagnostics & tests** for the last manual stream, ONVIF service and API checks. A camera may provide readable video without delivering events. A quiet event recorder can have no recent notifications. The segment and archive indicators describe workers. Check playback and recording integrity to investigate missing footage. Local permission counts reflect active accounts, including administrators. Disabled cameras retain grants for later use. Federation sharing is configured separately.

**Advanced** shows cached device information and any measured stream dimensions from the explicit connection check. A recent active recorder can satisfy the video check without a new probe or new measurements. The ONVIF PTZ check reads capabilities and media profiles only. A complete response without a PTZ service or configured PTZ profile hides inversion until a new check or expiry. Failed or inconsistent replies leave it available. A profile confirms advertised support only. No movement is requested. Retest after firmware changes.

For 1.1.0 see [camera controls](PTZ.md) for the Live View controls, home behaviour, permissions and presets. To find **Motion tracking** on a previously verified Tapo, choose **Read live values** under Camera features after upgrading.

**Connection** assigns the local account and optional Tapo password independently. **Camera features** separates local PTZ direction preferences from changes sent to the physical camera. Device writes can also affect the Tapo app and other clients. Check the returned value when firmware adjusts a request. Read current settings again after changes from other clients. Detector conflicts use the last verified API read and the effective event policy. They do not change the camera automatically. Checks older than 30 days or invalidated by credentials are marked stale.

**Recording** estimates continuous growth in GiB per day. The combined figure includes the selected camera and other enabled continuous cameras. A recent archive sample may span earlier settings. Changing the proposed stream uses a 3 Mbit/s assumption until saved. Missing samples use the same assumption. These estimates do not predict how long NAS or local storage will retain footage and never change storage policy.

## Recording audio

In camera setup and **Cameras → Recording**, **Recording quality** selects the stream for buffering and future recordings. Existing clips keep their original quality. Home Assistant uses the recording feed. The separate HD/SD selector belongs to the Akealens WebRTC player. Emergency HLS uses the other profile. When you change the stream on an active camera, confirm the pause for automatic verification. Recording resumes on success. If the check fails, review the connection settings and repeat the connection test. Recording stays paused until the test succeeds.

Save quality, format, mode and event timing together under **Recording**. The server validates them before committing the change. Review a disruptive change once, even if you change both quality and format. The previous event keeps its timing until the event boundary. Unchanged effective settings do not restart a recorder. Select **System default** on each value you want to inherit. An explicit zero or a value equal to today’s default stays independent. **Use default mode and timing** leaves quality and format alone. Hiding timing by selecting 24/7 keeps the previously saved timing. When global 24/7 is active, Recording shows the saved rule and the pre-roll and post-roll values that apply when event recording resumes.

As an administrator, open **Settings → Advanced → Recording format**. The default is **Compatible** (MP4 with AAC). Choose **Prefer original audio** to prefer direct copy where supported. The optional deployment default is `NATIVE_AUDIO=0`. Review the change before applying it. Recorders whose effective preference changes drain and restart, which can briefly interrupt coverage. Check the first finalized recording after a change.

Under **Cameras → select a camera → Recording**, save the camera's audio format together with quality, mode and timing. New cameras and cameras without a stored preference inherit the system setting. Choose an explicit format to keep that camera independent. Upgrades retain existing original-audio selections. The 24/7 switch leaves all audio choices intact. Live audio and talkback keep their own settings.

For original audio, a short probe on startup and reconnect checks for one H.264 video track, one mono 8 kHz G.711 A-law track and actual audio packets. It closes before the recorder connects. Unconfirmed or incompatible sources use the MP4 path for this connection. Akealens checks a closed segment at startup and periodically samples media headers for timed audio data. It does not decode every recording or measure audibility. Missing audio does not restart video. If the container rejects the codec or two sampled native segments have inconsistent audio, that recorder switches once to AAC. The saved preference remains in place and is retried when the camera worker starts again.

Open **Diagnostics → System health** and expand a camera to see the sampled format, missing samples or a fallback reason. File View shows each file's extension. A format change may split an episode across files. Existing recordings remain in place.

Use **MOV** to keep the original file. The MP4 download converts audio only. The browser tries direct HTTP playback when it can verify decoded audio. Otherwise it requests a compatible MP4. A player may pause at a file boundary or wait while audio is converted, especially on long clips or network storage. Akealens processes one conversion at a time at reduced priority. The temporary playback cache holds at most three files totalling 2 GiB and expires idle entries after five minutes on the next sweep. The playback conversion requires an input below 2 GiB, sufficient free space and completion within 180 seconds. Use the original download or a smaller range if a limit is reached. Archive permissions still apply.

Compare [Pi audio measurements](measurements/native-audio.md) before changing retention estimates. Native audio can take more space, especially on low bitrate streams. WebRTC remains the live transport. Archive playback uses seekable HTTP responses.

## Continuous recording

Available from Beta 12. Under **Settings → Recording → Recording policy**, select **Continuous recording (24/7)** to record every enabled camera. Open the question mark beside the policy to see the estimated daily size and, when available, approximate local storage time. The deployment default is configurable with `MOTION_EVENTS=Continuous`. The factory setting remains **All motion**.

- The preview uses indexed local clips from the last seven days, up to 24 entries per camera with at least 60 seconds of usable samples. Otherwise it assumes 3 Mbit/s. Day and night rates may differ. The estimate uses current free space after reserve, capped by the shared archive limit and age policy. It excludes motion-only cameras, existing quota consumption, temporary writes and export space. Work and archive space can refer to the same disk. Network retention is unknown. The preview never triggers cleanup.
- A global 24/7 policy temporarily takes precedence over event mode and timing. The retained rule is shown. Quality and format remain editable. Returning to a global motion policy restores the individual settings. To mix policies, use a motion policy globally and choose 24/7 under **Cameras → select a camera → Recording** for each continuous camera.
- Pre-roll and post-roll are inactive during 24/7 recording. In motion modes each duration follows **System default** independently until you clear its checkbox. Changes apply between motion episodes, after any post-roll.
- The recorder saves the same stream without waiting for ONVIF notifications. The clip duration and closed video segment boundaries determine file rotation. The default target is two minutes. Finalized files use normal retention and SMB rules. Check available storage before enabling this mode. A 3 Mbit/s stream produces about 32.4 GB of video per day, plus audio, temporary working space and container overhead.
- The timeline shows continuous footage in blue, motion in orange and people in red. A person takes visual priority when detections overlap. Markers appear after the file is archived and indexed. They are stored in the existing timeline sidecar and follow the recording through retention.

### Recordings and detections in Activity

Activity uses each clip's historical recording mode. A day can include several modes, even on one camera. Changing the current rule leaves all previous recordings as they were.

| Recording mode when captured | Entries when available |
| --- | --- |
| Continuous (24/7) | Recording, motion and person detections |
| All motion | Recording and person detections. The recording itself represents motion. |
| People only | Recording. Each recording already represents a qualifying event. |
| Older event recording with unknown mode | Recording. Earlier event clips lack the mode and person intervals needed for additional markers. |

- Expand **Activity** for the selected camera and day. The newest items come first, 50 per page. Choose a recording to start at its beginning. Choose a person or motion entry to jump directly to that moment. The **Detections** shortcut above the timeline opens this list with only detections visible.
- On days with detections, switch between **All**, **Recordings** and **Detections**. Motion and person checkboxes also control the timeline markers. The browser remembers your choices separately for each signed-in account when local storage is available. Other devices keep their own preferences.
- The badge counts entries in the current view. The recording total counts playable groups separately. Overlapping intervals count only once towards recorded time. Detections, pending items and deleted footage add no recorded time. An in-progress recording can be playable before all its parts are ready. Entries waiting for their first playable part show their status without a play button.
- The timeline and Activity group detections separately for each camera and each type. A person detection joins the preceding person group if it begins within 30 seconds of the latest actual stop, including exactly 30 seconds. Motion follows the same rule independently. A group spans the first start through the last actual stop, including any pauses between detections. No extra time is added at the end. For example, person detections at 02:26:42, 02:26:44 and 02:26:49 with a final stop at 02:27:11 appear as one 29-second entry.
- Groups can cross consecutive files within the visible day while the video supports that kind of marker. A gap in playable footage splits a group. Hidden recordings do not contribute detections. The filters, counts and timeline use the same groups on existing and new footage. Grouping leaves original notifications, recording triggers, clip boundaries and integrity checks unchanged.
- In **All motion**, a new person notification can add a marker to recorded footage, including pre-roll. The initial state at subscription cannot start a marker. A person classification alone cannot start or extend the recording.
- After a sudden power loss, the latest person markers may be missing or shorter. Extra updates are saved at five-second intervals. The recorder keeps up to 1,024 intervals per part and gives coverage and pending recordings priority at the 64 KiB metadata and 4 MiB journal limits. See [recording evidence and recovery](measurements/recording-mode-evidence.md).
- An ONVIF interruption can leave footage without markers. A stream outage, shutdown or storage shortage can leave gaps. Existing reconnect and restart recovery resume recording when possible. The optional Recording Integrity monitor checks reported motion windows and does not certify uninterrupted coverage of an entire day.

## Motion recording

**All motion** keeps every motion episode. **People only** captures the same
motion and pre-roll while the camera classifies it. An associated person
notification keeps the whole episode, including earlier clips and pre-roll.
People only requires the camera to send both motion and person notifications.
Existing `MOTION_EVENTS=IsMotion` and `MOTION_EVENTS=IsMotion,IsPeople` values
and equivalent saved settings map to All motion. `MOTION_EVENTS=IsPeople`
and equivalent saved settings map to People only.

Akealens uses the camera's `CellMotionDetector/Motion` `IsMotion` or
`VideoSource/MotionAlarm` `State` notifications. It starts with the first
observed motion source. It can prefer IsMotion upon observing it while the
alternate source is inactive or reporting the same state in the same burst.
The selected source stays in use across idle periods and is rediscovered
after disconnect. Motion controls the start, post-roll and continuation.
Repeated confirmations refresh motion. A person transition within one second
before motion or up to one second into post-roll can qualify an episode.
An initialized or repeatedly active person state cannot qualify a new episode.
A camera that omits person-off notifications can consequently miss subsequent
classifications until it reports an inactive person state or reconnects.

Unqualified clips share the existing buffer and disk reserve. Per camera,
the rolling staging window is limited to 30 minutes or 512 MiB, with room
for the current segment and ring buffer. If the limit is exceeded, Akealens
reports the condition and older unqualified footage can age out. A late
qualification retains the footage still available, and Recording Integrity
checks the full expected episode for gaps. Qualified footage survives a
recorder restart through the existing motion journal. An interrupted episode
with no recorded qualification is discarded. Recorded policy snapshots and
the results of previous audit windows are preserved.

**Motion state timeout** defaults to 300 seconds. ONVIF subscription renewal
remains independent at about 255 seconds. If synchronization is enabled and
motion is active without a confirmation, Akealens requests a snapshot after
half the configured motion timeout, capped at 30 seconds. This leaves half
the shortest supported timeout (15 seconds) for the response, and avoids
waiting minutes with the default timeout. Only one request is made for that
silence interval. Subscription and renewal can satisfy a nearby request.
A successful SOAP response acknowledges the request. Actual initialized
motion notifications are logged separately when observed, and a valid active
or inactive notification updates recording state. If the camera does not
respond, the configured motion timeout still applies.


## Estimate how many cameras you can add

Open **Diagnostics → Camera capacity** and select the resolution closest to the
cameras you plan to add. The result gives an estimated number of additional
cameras for the current installation. It shows the highest validated total,
the recommended total and the number of enabled cameras separately. A limit
at a higher test stage does not indicate a problem with the current cameras.

Quick Test uses a shorter workload and a smaller range. Full Benchmark first
measures the enabled cameras, then tries four additional streams. With plenty
of headroom it can double the synthetic load. Near a limit it adds four, two
or one stream depending on steady CPU use, memory stalls, storage
responsiveness and temperature. High or rising temperature, tight storage
space and high I/O wait can reduce the step. The existing equipment
and recording safety thresholds apply. A CPU-only protection stop removes the
synthetic load and requires both quiet system measurements and confirmation
that production recording is healthy before testing a lower untested count.
Recovery is required even if the last failed and passed counts are adjacent.
A critical condition, failed recovery or cancellation leaves only preliminary
evidence. If there is time to finish safely after recovery but insufficient
time to test the middle count, the report marks the untested range. When all
attempted loads pass, the highest validated count is a lower bound.

The recommendation is 90% of the highest fully passed total, rounded down.
Subtract the number of enabled cameras and use zero if that difference is
negative. This is a margin in camera count. CPU, storage and memory reserves
depend on the workload. Retest after adding cameras or changing stream,
recording, storage or hardware settings. The test adds temporary load and
can be cancelled. It uses local streams and the existing recording,
playback and export pipeline. Camera Wi-Fi and remote access remain outside
the test. The detailed results include measured quota throttling, storage
responsiveness, temperature and recording tmpfs availability. Only a
reported fallback counts as a disk fallback.

For existing remote installations, review [the optional TURN quota update and rollback](../TURN-SETUP.md#updating-the-allocation-limit). The application does not rewrite private configuration or restart coturn.
