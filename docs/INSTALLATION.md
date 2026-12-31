# Install and operate Akealens

[All guides](README.md) · [First recording](QUICKSTART.md) · [Updates and rollback](../UPDATE.md) · [Troubleshooting](TROUBLESHOOTING.md)

The published release is **[1.0.0 Stable](https://github.com/akea-dev/akealens/releases/tag/v1.0.0)**. The HTTPS source-build example pins that tag. Operator notes on this branch also cover **1.1.0 in development**, including the revised roles, camera editor and Managed Site controls. For the exact controls in the published image, see the [1.0.0 operator guide](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md).

## Choose your installation

**First time?** Follow the [home setup guide](QUICKSTART.md) from download to playback.

| Deployment | Start here |
| --- | --- |
| Trusted LAN, direct HTTP | [Single Compose file](IMAGES.md#single-file-lan-setup) with a private host IP and an initial password |
| Existing Traefik network | [Traefik template and HTTPS route](TRAEFIK.md) |
| Published image with HTTPS proxy | [Docker Compose without Git](IMAGES.md#new-installation-without-git) |
| Existing installation | [Update and restore](../UPDATE.md) |
| Build Stable from source with an HTTPS proxy | [Use the release tag](#new-lan-installation) |
| Test the 1.1.0 interface | [Build on a separate machine](#try-110-in-isolation) |

## Test an upgrade in isolation

Keep the test host, data and archive independent. Do not connect a second recorder to cameras already in production.

For an upgrade test, follow the [restore checklist](../UPDATE.md#independent-restore-check) and keep the matching keys. Verify a reported motion event. For continuous recording, also inspect a quiet interval after publication. Recording Integrity checks reported motion windows.

## Try 1.1.0 in isolation

The published Compose templates install 1.0.0. To evaluate 1.1.0 on a trusted LAN, use a separate Linux machine or VM with Docker Engine, Compose v2 and Git. Give it an unused private address, its own storage and a test camera. The example uses unencrypted HTTP. Keep it on the private network. For talkback, use the HTTPS build below.

1. Check that the test machine has no existing `akealens` project, `akealens:lab` image or `/srv/akealens` data. The supplied templates reuse the project name, ports and data path.
2. Check out the code and record its exact commit alongside any test results. Different development builds can display the same version number.

```sh
umask 077
git clone --branch develop https://github.com/akea-dev/akealens.git akealens-lab &&
cd akealens-lab &&
git rev-parse HEAD
```

3. In the new checkout, review the revision and build a separate image. Copy the LAN template to a private file **outside** the checkout to keep credentials out of Git.

```sh
docker build --build-arg REVISION="$(git rev-parse HEAD)" -t akealens:lab -f Dockerfile source &&
mkdir ../akealens-lab-run && cd ../akealens-lab-run &&
cp ../akealens-lab/compose.lan.yaml compose.yaml &&
chmod 600 compose.yaml
```

4. In the copy, replace the entire `image` value with `akealens:lab`. [Set the LAN IP and password](QUICKSTART.md#3-change-two-values) for the test machine. Check that `docker compose config --images` prints `akealens:lab`. The image can still display 1.0.0 in the footer. Use the recorded commit to identify the test build.
5. [Start the service and remove the initial password](QUICKSTART.md#4-start-akealens-and-sign-in). Use `http://<test-host-ip>:8080` and follow the [camera activation steps](#activate-a-camera) for this branch. Test both live video and a new recording.
6. When finished, run `docker compose stop --timeout 60 akealens` from the lab deployment directory. Keep this data separate from Stable.

To test an upgrade, follow the [isolated restore checklist](../UPDATE.md#testing-the-110-development-branch) with the matching keys and a copy of the original data.

## New LAN installation

**Source build with an HTTPS reverse proxy.** For direct access over HTTP on a trusted LAN, use the [single-file setup](QUICKSTART.md).

The project has been tested with Tapo C200 and C210 cameras. Check [your hardware revision and firmware](../COMPATIBILITY.md), confirm RTSP and ONVIF support and enable motion detection on the camera. Use the [hardware checks](VALIDATION.md#physical-raspberry-pi-and-camera-acceptance) to verify a new installation.

For this source build you need Git, Python 3 for the key examples, Docker Engine and Compose v2 on 64-bit Linux, an HTTPS reverse proxy and a Tapo camera with a local camera account. Have a DNS name and a valid TLS server certificate ready for the proxy. Modern browsers require HTTPS for the microphone and for Akealens' persistent login.

**Upgrading?** Work from the active deployment directory. Keep the existing ENV, keys, Compose overrides, proxy aliases and persistent paths. Follow the [update and rollback guide](../UPDATE.md) before starting the new image.

The HTTPS example builds **Stable** from source. To test 1.1.0 over HTTPS on an isolated host, use `--branch develop` in the clone step, review the checkout and record `git rev-parse HEAD` before building. Use fresh local storage, keys and a test camera.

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

### Activate a camera

**Testing a 1.1.0 development build?** Aim a new PTZ camera at its intended Home before its first activation. The recording site can capture a verified fixed position when ONVIF absolute positioning is available. Check [Home and automatic return](PTZ.md#saved-positions-and-home) before allowing movement. Existing cameras retain their choices.

1. Sign in with the new Akealens administrator account. Choose **Cameras → Add camera**. On a controller, first check [which site owns the camera](FEDERATION.md). Enter a name, the camera's address and the local camera credentials created in the Tapo app. Pick the initial recording quality. Leave Tapo access and mounting options for later if you do not need them. Review any shared defaults shown before saving.
2. Choose **Save camera** and review [camera permissions](#camera-permissions-and-default-credentials) before activation. On **Overview**, select **Test connection and enable recording**. The RTSP/ONVIF connection check in **Diagnostics** only updates the diagnostic results. The optional Tapo account password is separate from the local account.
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

- Create or [restore a configuration backup](BACKUPS.md) as administrator. The published 1.0.0 release accepts backups from [schema 25 through 27](BACKUPS.md#compatible-configuration-backups). On a replacement host create a bootstrap administrator first and keep cameras isolated until review completes.
- [Pair a remote site](FEDERATION.md) with a private HTTPS route and an explicit sharing policy. The [editable network diagram](diagrams/federation.drawio) includes the two-site test layout.
- [Install the Home Assistant component](HOME-ASSISTANT.md) on Home Assistant. Start with a single monitored camera. Test the browser route to Akealens before granting live video.
- [Choose recording rules](RECORDING.md) and [check playback](ARCHIVE.md) on every enabled camera. Set [retention and free-space limits](SMB.md#retention) before relying on the archive.
- For a remote browser, plan [HTTPS and TURN](../TURN-SETUP.md). Preserve site networking and any [existing TURN allocation limits](../TURN-SETUP.md#updating-the-allocation-limit) unless you choose to update them.

## Settings and archive

Use the **?** next to a setting for its limits, examples and dependencies. The recording policy help follows the selected mode. In Advanced settings the rotation help updates the allowed range, step and number of segments as you edit the segment length. A conflicting value keeps its error and suggested correction in the form. Opening help does not submit the form. Use Escape or Close to return to the field.

On 1.0.0 Stable, open [Storage → Network storage · SMB](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/SMB.md#setup) to configure a share. In 1.1.0, **Storage** opens the overview. Select its **Settings** tab for retention, disk limits and SMB. The help for early transfer or deletion follows the current SMB mode. Confirm the consequences before saving. The personal live and diagnostic preferences available to your account remain under **My profile**.

| Task | What matters |
| --- | --- |
| <a name="motion-recording"></a>[Motion recording](RECORDING.md#motion-recording) | Choose All motion or People only. The second needs both motion and person events. |
| <a name="continuous-recording"></a>[Continuous recording](RECORDING.md#continuous-recording) | A site-wide 24/7 rule takes precedence over individual event settings. Check estimated daily storage. |
| <a name="recording-audio"></a>[Recording audio](RECORDING.md#recording-audio) | Compare MP4/AAC with original camera audio in MOV. Check the observed format after a change. |
| <a name="recordings-and-detections-in-activity"></a>[Activity](ARCHIVE.md#recordings-and-detections-in-activity) | Find recordings and detection groups by day. |
| <a name="recording-duration-and-export"></a>[Recording duration](RECORDING.md#clip-rotation) and [export](ARCHIVE.md#recording-duration-and-export) | Rotation controls recording files. A time-range download can include extra video. |
| <a name="file-view"></a>[File View](ARCHIVE.md#file-view) | Filter, review and select complete files. Check visibility and deletion rights first. |
| <a name="controlled-stops-and-recorder-changes"></a>[Controlled stops](RECORDING.md#controlled-stops-and-recorder-changes) | Keep a 60-second stop budget. Check pending changes and playback afterwards. |
| <a name="recording-buffer-and-recovery"></a>[Buffer and recovery](RECORDING.md#recording-buffer-and-recovery) | Protect the journal and pending media before moving or restoring storage. |
| [Live settings](LIVE-STREAMING.md#live-settings) | Check HLS capacity, WebRTC and TURN separately from recording. |

### Recording and system settings

In 1.1.0, use **Settings → Effective settings** to find overrides and follow a link to the relevant editor. Select **Show where values come from** to distinguish installation defaults and saved changes. Camera exceptions appear separately. Addresses and credentials stay out of the summary. Recording policies describe the requested configuration. A current event can finish under the preceding policy. Global 24/7 temporarily takes precedence over a saved people-only rule. Changing it back reactivates that rule. **My profile** holds personal playback preferences.

Leave recording engine settings at their existing values unless a measurement suggests a change. The default six-second segment and 120-second rotation target avoid frequent file boundaries. Rotation needs at least five whole segments and at most 1800 seconds. The suggested adjustment requires an explicit choice. Keyframes and interrupted streams can change the duration on disk. Saved and ENV targets remain in place. A segment change requires a recorder restart.

**Advanced** shows the current RAM buffer usage and disk fallback count. The administrator footer shows the busiest memory scope and recorder mode while visible. Leave ONVIF state synchronization enabled for compatible devices. A camera that cannot answer still uses the event timeout. Opening settings does not request a status update or run a capacity test.

For local cleanup, network transfer and recording pause thresholds see [Storage](SMB.md#retention).

- The Settings page saves overrides in `/data/application-settings.json`. Reset uses ENV defaults. Invalid settings files are left intact for repair. go2rtc enablement/address changes require container recreation or restart. Changing the buffer segment length restarts camera workers. Reserve and motion settings are applied without replacing healthy workers. See [Recorder diagnostics](RECORDER-DIAGNOSTICS.md).
- New cameras are available to Administrator and User accounts by default. Choose a custom role to require explicit camera access. Administrators manage accounts, cameras and storage. HTTPS sessions can be remembered for up to 30 days and revoked under **My profile**. Review [live viewing requirements](LIVE-STREAMING.md) separately.

## Factory settings

For UI-managed fields, saved overrides take precedence over explicit environment values and then the factory baseline. Default labels show the reset baseline. ENV marks explicit deployment values. Reset removes saved overrides for the selected group. Diagnostics reset also disables Recording Integrity. Infrastructure keys and secrets remain outside UI reset. Review [upgrade behavior](../UPDATE.md) before resetting retention.

The recording baseline is all motion, 10 seconds before, 25 seconds after, 6-second segments and 120-second rotation. New installations keep 30 days, reserve 2 GiB and have no total quota. See [the complete list](../akealens.env.example) for all ENV-backed controls. TURN and TURN over TLS are off. The HLS ceiling allocates no streams until requested.

Retention can permanently delete clips based on age, archive quota and free space. For local-only storage, a zero reserve disables eviction based on free space. In SMB Backup and Archive modes, [early transfer or deletion under pressure](SMB.md#retention) can still remove confirmed local copies when enabled. That policy uses a minimum reserve of 1 GiB. Recording still needs more than 1 GiB free, or more than the configured reserve when that is higher.

On 1.1.0 Managed Sites, check [which defaults come from the controller](FEDERATION.md#managed-recording-defaults). The storage quota, free-space reserve, network and time zone remain local.

Recording Integrity starts disabled and stores its setting in the database. Network storage policies apply per destination. Developers can check [runtime defaults](../source/akealens/runtime_settings.py) and [the matching tests](../tests/test_factory_defaults.py) when changing the deployment example.

## Camera permissions and default credentials

The following matrix describes 1.1.0 development builds. In [1.0.0 Stable](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md#camera-permissions-and-default-credentials), export and playback are separate grants, PTZ covers directional control and remote deletion is unavailable.

Open **Security → Users** to create an account or change its role. Every account has one role. New accounts default to **User**. Assign a custom role before giving someone credentials if they should only see specific cameras.

| Role | Current cameras | New local and newly shared cameras |
| --- | --- | --- |
| Administrator | System administration and all available camera rights. Remote hiding and permanent deletion require individual grants. | All available rights except remote hiding and permanent deletion |
| User | Existing rights are preserved. Administrators can restrict each camera or reset the role. | Live, Talkback, PTZ Control, Archive and local hiding, within any sharing site's limits |
| Custom | A new role starts with no access | No rights until granted |

### Share only the entrance live view

1. Under **Security → Roles**, create a custom role such as *Entrance viewer*. Start with all permissions off.
2. Grant live viewing for the entrance only. Check that talkback, camera movement, archive and deletion stay off. Review the other cameras and save.
3. Assign the role under **Security → Users**. Sign in as that user to check the result. Keep in mind that live viewing includes sound when available.

### Review individual rights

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

### Camera credentials and activation

Under **Security → Credentials**, manage the local account used for RTSP and ONVIF separately from the optional Tapo password for device controls and talkback. Each type can have one default. New cameras inherit the recording site's configured defaults. For each camera choose the default, a named profile or individual values independently. Select no Tapo password to omit talkback credentials. Reassign cameras before removing a profile in use. Review the affected names before confirming a shared change. The encryption key must stay with the database.

For a [managed camera](FEDERATION.md#choosing-the-login-for-a-managed-camera), an administrator can also copy a selected profile from the managing site. Confirm each login separately. The receiving site stores an encrypted individual assignment for that camera. Later changes to either site's defaults leave this copy unchanged.

Use **Overview** to test a camera or deactivate it. Deactivation ends live sessions and recording after a controlled stop. Pending work remains protected. Existing footage stays available under the same permissions and retention rules. Select **Test and reactivate** to resume only after a successful connection check. A profile change never reactivates a manually disabled camera. After changing a local account, check the results for the previously active cameras. Correct any failed account and test again.

**Connection** controls the address and account assignments. **Recording** shows the recording stream, individual overrides and effective values. A global 24/7 policy preserves the individual settings for later use. **Camera features** includes orientation, talkback, [PTZ settings](PTZ.md) and [supported Tapo controls](TAPO-DEVICE.md). A saved password alone does not prove the speaker works. **Advanced** contains technical details and removal.

For a Tapo API authentication error, first check the [version-specific password behaviour](TROUBLESHOOTING.md#camera-diagnostics-and-recording-recovery) and the camera's lockout state. Diagnostics lets you retry manually after the displayed wait. RTSP recording, ONVIF and live viewing continue when their own camera connection is working.

### Camera edits and estimates

[Overview and recording examples](measurements/camera-editor.md) show synthetic camera data and the checks behind these changes.

Switching camera sections keeps edits in the open page. **Unsaved changes** marks the affected sections. Save the intended form before switching cameras or leaving. A confirmation offers to discard other edits. Akealens never stores a draft password in browser storage. If someone changed the camera or a credential profile, check the current values in another tab before reloading.

**Overview** shows the current recording rule, configured format and observed recording audio separately. Expand **Diagnostics & tests** for the last manual stream, ONVIF service and API checks. A camera may provide readable video without delivering events. A quiet event recorder can have no recent notifications. The segment and archive indicators describe workers. Check playback and recording integrity to investigate missing footage. Local permission counts reflect active accounts, including administrators. Disabled cameras retain grants for later use. Federation sharing is configured separately.

**Advanced** shows cached device information and any measured stream dimensions from the explicit connection check. A recent active recorder can satisfy the video check without a new probe or new measurements. The separate PTZ capability check reads ONVIF capabilities and media profiles. Initial activation can also check the stationary position. A complete response without a PTZ service or configured PTZ profile hides inversion until a new check or expiry. Failed or inconsistent replies leave it available. A profile confirms advertised support only. No movement is requested. Retest after firmware changes.

For 1.1.0 see [camera controls](PTZ.md) for the Live View controls, home behaviour, permissions and presets. To find **Motion tracking** on a previously verified Tapo, choose **Read live values** under Camera features after upgrading.

**Connection** assigns the local account and optional Tapo password independently. **Camera features** separates local PTZ direction preferences from changes sent to the physical camera. Device writes can also affect the Tapo app and other clients. Check the returned value when firmware adjusts a request. Read current settings again after changes from other clients. Detector conflicts use the last verified API read and the effective event policy. They do not change the camera automatically. Checks older than 30 days or invalidated by credentials are marked stale.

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
| Can't start or sign in | [First recording checklist](QUICKSTART.md#if-something-goes-wrong) or [diagnose the service](TROUBLESHOOTING.md#first-checks) |
| <a name="camera-diagnostics-and-recording-recovery"></a>Live video but no recording | [Event delivery](TROUBLESHOOTING.md#follow-a-missing-event) and [camera diagnostics](TROUBLESHOOTING.md#camera-diagnostics-and-recording-recovery) |
| <a name="recording-integrity"></a>Missing or short clip | [Recording Integrity](TROUBLESHOOTING.md#recording-integrity) and [recorder diagnostics](RECORDER-DIAGNOSTICS.md) |
| <a name="diagnostics-and-system-capacity"></a><a name="estimate-how-many-cameras-you-can-add"></a>Unsure how many cameras to add | [Run and interpret the capacity test](CAPACITY.md) |
| Storage problem | [SMB recovery](SMB.md#recovery-and-limitations) and [snapshot procedure](../UPDATE.md#before-changing-the-running-service) |

Use [validation](VALIDATION.md) for development commands and the [third-party notices](../THIRD_PARTY_NOTICES.md) before distributing source or images.
