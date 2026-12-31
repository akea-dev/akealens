# Install and operate Akealens

[All guides](README.md) · [First recording](QUICKSTART.md) · [Updates and rollback](../UPDATE.md) · [Troubleshooting](TROUBLESHOOTING.md)

This guide covers **[1.0.0 Stable](https://github.com/akea-dev/akealens/releases/tag/v1.0.0)**. The home setup installs a prebuilt image. The detailed steps below build the same release from source behind an HTTPS proxy.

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

For an upgrade test, follow the [restore checklist](../UPDATE.md#independent-restore-check) instead of generating new keys. Verify a reported motion event. For 24/7 recording, also wait for a file to close and play a quiet interval. Use the detection list to reach a motion marker. Recording Integrity checks reported motion only.

## New LAN installation

**Source build with an HTTPS reverse proxy.** For direct access over HTTP on a trusted LAN, use the [single-file setup](QUICKSTART.md).

The project has been tested with Tapo C200 and C210 cameras. Check [your hardware revision and firmware](../COMPATIBILITY.md), confirm RTSP and ONVIF support and enable motion detection on the camera. Use the [hardware checks](VALIDATION.md#physical-raspberry-pi-and-camera-acceptance) to verify a new installation.

For this source build you need Git, Python 3 for the key examples, Docker Engine and Compose v2 on 64-bit Linux, an HTTPS reverse proxy and a Tapo camera with a local camera account. Have a DNS name and a valid TLS server certificate ready for the proxy. Modern browsers require HTTPS for the microphone and for Akealens' persistent login.

**Upgrading?** Work from the active deployment directory. Keep the existing ENV, keys, Compose overrides, proxy aliases and persistent paths. Follow the [update and rollback guide](../UPDATE.md) before starting the new image.

### 1. Clone and configure secrets

```sh
umask 077
git clone --branch v1.0.0 https://github.com/akea-dev/akealens.git &&
cd akealens &&
cp -n akealens.env.example akealens.env &&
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

### 2. Prepare the storage and proxy network

Choose a local persistent path (the example uses `/srv/akealens`). Create it before starting Compose, restrict host access and ensure the container user can write to it. For the supplied image, create a private directory with these permissions.

```sh
sudo install -d -m 0700 /srv/akealens
```

If you customize the runtime UID/GID, set ownership explicitly for that service. Attach any separate archive mount before starting and set `STORAGE_LOCAL_ROOT` to its path inside the container. The initial start must have enough space for the buffer, archive and exports.

For a new proxy network, choose an unused private subnet and reserve a proxy IP outside the dynamic pool. The example leaves `172.30.80.10` free for Traefik. Skip network creation if you have an existing proxy network. Inspect its IPAM and reserve a free address there.

```sh
docker network create --driver bridge --subnet 172.30.80.0/24 --ip-range 172.30.80.128/25 proxy
```

Point the reverse proxy at `http://akealens:8080` on this network and have it preserve the public Host and set the forwarded HTTPS scheme. Join the proxy to the external network with its reserved static IP. For a concrete Traefik example and checks after recreation, see [the reserved proxy address](../TURN-SETUP.md#reserve-the-proxy-ip-required-for-both-topologies).

The [Traefik file-provider example](TRAEFIK.md#3-route-https-to-the-service) covers the HTTPS router, certificate and backend URL. If you use the Docker provider too, disable automatic routing for the local build with the `traefik.enable: "false"` service label.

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
docker compose config --quiet && docker compose build akealens && docker compose up -d --no-build
docker compose ps
```

Wait for `healthy`. If you set an initial administrator through the environment, skip the following command.

```sh
docker compose exec akealens python -m akealens create-admin
```

Enter a new Akealens username and a long, unique password when prompted. Akealens rejects a duplicate username or a password shorter than eight characters. On success you see `Administrator <username> created.`

The container health check covers HTTP and SQLite. Camera reachability and recording have separate status in the UI.

For unattended provisioning, the first startup can instead create an admin from `ADMIN_USERNAME` and `ADMIN_PASSWORD` when no users exist. Skip the interactive command in this case. Remove the bootstrap variables once the account exists and recreate the container to clear them from its environment.

1. Sign in over HTTPS with the new Akealens administrator account. Choose **Cameras → Add camera**. Enter a name, the camera's address and the local camera credentials created in the Tapo app. [Example form](screenshots/camera-new.png).
2. Choose **Save camera** and review [camera permissions](#camera-permissions-and-default-credentials) before activation. On **Overview**, select **Test connection and enable recording**. A check in **Diagnostics** only updates the diagnostic results. The optional Tapo account password is separate from the local account.
3. Verify that the camera is enabled and appears in **Live & Archive**. If you want independent recording checks for the first event, enable **Recording integrity monitoring** in **Diagnostics → Diagnostic settings** before triggering motion.
4. Walk through the camera's detection area, then let motion stop. Allow for post-roll, segment closure and indexing. Open the event and verify playback before and after the trigger. The ONVIF capability check alone cannot establish event delivery.
5. Review [camera permissions](#camera-permissions-and-default-credentials), retention and free space before adding other accounts or cameras.

Under **My profile**, each user can choose the language, theme, preferred camera, live quality, whether playback starts with sound and the initial timeline zoom. A browser may require a click before playing sound. Microphone access requires a separate action.

## Camera connectivity

[![Camera connections and LAN ports. The camera sends events back to the Docker host on TCP 8081.](diagrams/camera-connectivity.svg)](diagrams/camera-connectivity.svg)

[Open full size](diagrams/camera-connectivity.svg) · [Editable draw.io file](diagrams/camera-connectivity.drawio) · [Streaming and recording](LIVE-STREAMING.md#streaming-and-recording)

Read the arrows as connection attempts. For example, the recorder opens RTSP to the camera, then video flows back. The three RTSP rows show possible uses of the same port. The connection test also probes RTSP with FFprobe.

**If live video works but events are missing**, check both directions. Akealens subscribes to the camera’s ONVIF service on TCP 2020. The camera then sends HTTP notifications to the private address advertised by `ONVIF_WEBHOOK_BASE_URL`. With the supplied [source-build configuration](../compose.yaml), that address is `http://<AKEALENS_BIND_IP>:8081`. The LAN and Traefik templates use `x-lan-ip` for the same purpose. Check that the camera can reach it across any VLAN or firewall. Trigger motion and verify that an event appears.

Camera settings and talkback use separate local Tapo services. Availability depends on firmware and credentials. Optional ping history measures reachability independently of recording.

## Optional features after initial sign-in

- Create or [restore a configuration backup](BACKUPS.md) as administrator. 1.0.0 accepts backups from [schema 25 through 27](BACKUPS.md#compatible-configuration-backups). On a replacement host create a bootstrap administrator first and keep cameras isolated until review completes.
- [Pair a remote site](FEDERATION.md) with a private HTTPS route and an explicit sharing policy. The [editable network diagram](diagrams/federation.drawio) includes the two-site test layout.
- [Install the Home Assistant component](HOME-ASSISTANT.md) on Home Assistant. Start with a single monitored camera. Test the browser route to Akealens before granting live video.
- [Choose a recording policy](RECORDING.md), [review the archive](ARCHIVE.md) and check [storage limits](SMB.md#retention).
- Plan [remote access and TURN](../TURN-SETUP.md) separately. Check your [existing TURN allocation limits](../TURN-SETUP.md#updating-the-allocation-limit) before changing them. Updating the app leaves private configuration and running TURN services alone.

## Settings and archive

| Task | What to check |
| --- | --- |
| <a name="motion-recording"></a>[Save motion events](RECORDING.md#motion-recording) | Start with All motion. People only requires both motion and person notifications from the camera. |
| <a name="continuous-recording"></a>[Record around the clock](RECORDING.md#continuous-recording) | A site-wide 24/7 policy takes precedence over individual camera rules. Check estimated storage first. |
| <a name="recording-audio"></a>[Choose an audio format](RECORDING.md#recording-audio) | Check a new clip after switching between MP4/AAC and original camera audio in MOV. |
| <a name="file-view"></a>[Review complete files](ARCHIVE.md#file-view) | Select a camera and date, then check which files a bulk action covers. |
| <a name="recording-duration-and-export"></a>[Export a time range](ARCHIVE.md#recording-duration-and-export) | [Clip rotation](RECORDING.md#clip-rotation) controls files on disk. An export can include extra video at either end. |
| <a name="controlled-stops-and-recorder-changes"></a>[Stop or reconfigure a recorder](RECORDING.md#controlled-stops-and-recorder-changes) | Keep a 60-second stop budget and check pending work afterwards. |
| <a name="recording-buffer-and-recovery"></a>[Check buffering and recovery](RECORDING.md#recording-buffer-and-recovery) | Protect pending clips and the journal before moving data. |

### Settings changes

- The Settings page saves overrides in `/data/application-settings.json`. Reset uses ENV defaults. Invalid settings files are left intact for repair. go2rtc enablement/address changes require container recreation or restart. Changing the buffer segment length restarts camera workers. Reserve and motion settings are applied without replacing healthy workers. See [Recorder diagnostics](RECORDER-DIAGNOSTICS.md).
- New cameras are available to Administrator and User accounts by default. Choose a custom role to require explicit camera access. Administrators manage accounts, cameras and storage. HTTPS sessions can be remembered for up to 30 days and revoked under **My profile**. HLS does not carry microphone talkback.

### Browser live video

- **Advanced settings → Maximum concurrent HLS cameras** limits active cameras to 1–8 (default 8). The ceiling leaves headroom during camera switches and starts no idle producers. Viewers share one FFmpeg process per camera, profile and route. A camera can have two shared profiles and one direct emergency producer during a transition. At capacity, existing cameras remain accessible and a different camera waits for a slot. Lowering the limit leaves current viewers connected. Idle cameras release their slots after about 35–38 seconds.
- Start with the smallest limit you need. Each extra camera requires CPU, RAM and space in the shared 64 MiB HLS tmpfs. The app refuses a new producer below 8 MiB free. This check cannot reserve future space for bitrate spikes. Monitor recording continuity and free space, particularly with HD or video re-encoding.
- In **Advanced settings → HLS stream profile**, SD uses the camera substream (`stream2`). HD uses its main stream (`stream1`, default). This is a preference for new playback. A stalled HD player can switch to shared SD. A failed or disabled gateway permits direct emergency playback using the other camera profile (HD recording → SD playback, SD recording → HD playback). All HLS paths are receive-only. See [live paths and recovery](LIVE-STREAMING.md). The player reports the actual profile. Recording and WebRTC quality remain independent.
- HD can increase network traffic considerably. Allow the stream bitrate per viewer on the outgoing link. A main stream using a codec unsupported by the browser may not play with video copy. Start with SD and check camera connection limits before switching to HD. See [HLS test results](HLS-VALIDATION.md).

## Factory settings

For UI-managed fields, saved overrides take precedence over explicit environment values and then the factory baseline. Default labels show the reset baseline. ENV marks explicit deployment values. Reset removes saved overrides for the selected group. Diagnostics reset also disables Recording Integrity. Infrastructure keys and secrets remain outside UI reset. Review [upgrade behavior](../UPDATE.md) before resetting retention.

The recording baseline is all motion, 10 seconds before, 25 seconds after, 6-second segments and 120-second rotation. New installations keep 30 days, reserve 2 GiB and have no total quota. See [the complete list](../akealens.env.example) for all ENV-backed controls. TURN and TURN over TLS are off. The HLS ceiling allocates no streams until requested.

Retention rules can delete recordings before the selected age limit when the archive fills up. Check the [disk reserve and cleanup rules](SMB.md#retention). Leave more than 1 GiB free and enough space for the configured reserve, buffering and exports.

Recording Integrity starts disabled and stores its setting in the database. Network storage policies apply per destination. Developers can check [runtime defaults](../source/akealens/runtime_settings.py) and [the matching tests](../tests/test_factory_defaults.py) when changing the deployment example.

## Camera permissions and default credentials

Open **Security → Users** to create an account or change its role. Every account has one role. New accounts default to **User**. Assign a custom role before giving someone credentials if they should only see specific cameras.

| Role | Current cameras | New local and newly shared cameras |
| --- | --- | --- |
| Administrator | All available rights and system administration | All available rights |
| User | All available rights except permanent deletion by default. Administrators can restrict each camera or reset the role. | All available rights except permanent deletion |
| Custom | A new role preselects available rights except permanent deletion for review | No rights until granted |

### Share only the entrance live view

1. Under **Security → Roles**, create a custom role such as *Entrance viewer*. Clear the preselected permissions first.
2. Grant live viewing for the entrance only. Check that talkback, camera movement, archive and deletion stay off. Review the other cameras and save.
3. Assign the role under **Security → Users**. Sign in as that user to check the result. Keep in mind that live viewing includes sound when available.

### Review individual rights

Under **Security → Roles**, select or clear all cameras, a site, a camera or one function across cameras. A dash means only part of a group is selected. Unavailable rights are disabled. Talkback and camera control require live video and sound. Export requires archive access. Anyone allowed to play a recording can save the delivered bytes. The export right controls explicit downloads and assembled exports.

For each local camera, **Hide recording** and **Delete permanently** are independent. Both require archive access. Clearing **Archive** clears both permissions. Selecting a camera, site or all cameras leaves permanent deletion unchecked unless you have already granted it. Enable that right explicitly in its own column. A copied role also starts with permanent deletion unchecked. Remote cameras never allow deletion. An upgrade from Beta 15 preserves the ability to hide recordings for existing local archive viewers and leaves permanent deletion with administrators.

| Hide | Delete permanently | Regular user experience |
| --- | --- | --- |
| No | No | No deletion action |
| Yes | No | Delete with the usual confirmation |
| No | Yes | Delete with an irreversible deletion warning |
| Yes | Yes | Choose a method and confirm the result |

Check **Affected accounts**, enter your administrator password and save. Changing an account's role signs it out. Changing a role's rights invalidates existing media grants and can interrupt active streams. Refresh an open tab to see newly available cameras. Reassign every account before deleting a custom role. The two built-in roles cannot be renamed or deleted. Keep at least one active local administrator.

The upgrade from Beta 15 keeps existing role assignments. Older installations may already have custom roles named after the account and its number. Those roles preserve previous exclusions and site restrictions. Review them before switching accounts to **User**, which also receives future cameras automatically. The [sharing site](FEDERATION.md#access-and-playback) limits all remote rights, including administrator access.

[Camera permissions](#camera-permissions-and-default-credentials) determine whether an account can hide recordings, permanently delete them or choose between both actions. Hiding affects all regular users. Only administrators can view and restore hidden clips. Retention limits still apply to hidden clips. A hidden clip invalidates previous export links for the camera. Deleting a camera is a separate operation that removes its entire archive and working directories.

### Camera credentials and activation

Under **Security → Credentials**, manage the local account used for RTSP and ONVIF separately from the optional Tapo password for talkback. Each type can have one default. New cameras inherit configured defaults. For each camera choose the default, a named profile or individual values independently. Select no Tapo password to omit talkback credentials. Reassign cameras before removing a profile in use. Review the affected names before confirming a shared change. The encryption key must stay with the database.

Use **Overview** to test a camera or deactivate it. Deactivation ends live sessions and recording after a controlled stop. Pending work remains protected. Existing footage stays available under the same permissions and retention rules. Select **Test and reactivate** to resume only after a successful connection check. A profile change never reactivates a manually disabled camera. After changing a local account, check the results for the previously active cameras. Correct any failed account and test again.

**Connection** controls the address, stream and assignments. **Recording** shows individual overrides and effective values. A global 24/7 policy preserves the individual settings for later use. **Camera features** covers orientation, talkback and [supported settings on the device](TAPO-DEVICE.md). A saved password alone does not prove the speaker works. **Advanced** contains technical details and removal. Switching tabs keeps unsaved inputs for the current camera. Save changes before switching cameras.

For a Tapo API authentication error, check the password and the camera's lockout state. Diagnostics lets you retry manually after the displayed wait. RTSP recording, ONVIF and live viewing continue when their own camera connection is working.

## Persistent paths

Protect the **entire** `/data` mount and any separate archive while the service is stopped. The example host path is `/srv/akealens`. Check your actual mounts before copying.

| Location | What to keep together |
| --- | --- |
| `/data` | `tapo.db` and SQLite sidecars, settings such as `application-settings.json`, `capacity-result-*.json`, pending work and `installation.key` when generated |
| `users/<namespace>/camera-<id>/` and `videos/<namespace>/camera-<id>/` under the data root | Camera working data and recordings. Preserve the original names and any configured external archive location. |
| Deployment directory and external secrets | Compose files, overrides, any `.env` and `akealens.env`, original external keys, proxy and remote access configuration |

Follow the [update and rollback guide](../UPDATE.md). Keep each image with its matching stopped snapshot and keys. A [configuration backup](BACKUPS.md) alone cannot recover footage.

## Troubleshooting

| What you see | Next check |
| --- | --- |
| Can't start or sign in | [First recording checklist](QUICKSTART.md#if-something-goes-wrong) or [troubleshooting](TROUBLESHOOTING.md) |
| <a name="camera-diagnostics-and-recording-recovery"></a>Live video but no recording | [Camera diagnostics and recovery](TROUBLESHOOTING.md#camera-diagnostics-and-recording-recovery) |
| <a name="recording-integrity"></a>Missing or short clip | [Recording Integrity](TROUBLESHOOTING.md#recording-integrity) and [recorder diagnostics](RECORDER-DIAGNOSTICS.md) |
| <a name="diagnostics-and-system-capacity"></a><a name="estimate-how-many-cameras-you-can-add"></a>Unsure how many cameras to add | [Run and interpret the capacity test](CAPACITY.md#diagnostics-and-system-capacity) |
| Storage problem | [SMB recovery](SMB.md#recovery-and-limitations) and [snapshot procedure](../UPDATE.md#before-changing-the-running-service) |

Use [validation](VALIDATION.md) for development commands and the [third-party notices](../THIRD_PARTY_NOTICES.md) before distributing source or images.
