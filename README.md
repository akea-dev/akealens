# Akealens

[![Image and regression tests](https://github.com/akea-dev/akealens/actions/workflows/image-smoke.yml/badge.svg?branch=main)](https://github.com/akea-dev/akealens/actions/workflows/image-smoke.yml)
[![RTSP variable frame rate lab](https://github.com/akea-dev/akealens/actions/workflows/vfr-lab.yml/badge.svg?branch=main)](https://github.com/akea-dev/akealens/actions/workflows/vfr-lab.yml)

Akealens is a small, self-hosted network video recorder for TP-Link Tapo cameras. It saves event-triggered or continuous video to local storage and brings live view, camera controls and archive playback together in a browser. Normal recording keeps the camera's H.264 video without re-encoding it.

**[Akealens 1.0.0](VERSION)** · Build [26Q4.1](BUILD) · [Published releases](https://github.com/akea-dev/akealens/releases) · [Changelog](CHANGELOG.md)

**New to Akealens?** [Make your first recording at home](docs/QUICKSTART.md) with one file and two settings. Already running a reverse proxy? [Use the Traefik guide](docs/TRAEFIK.md).

The [product version](VERSION) follows MAJOR.MINOR.PATCH. The build identifies a release within its calendar quarter. The stable build for version `1.0.0` is `26Q4.1`. Both values appear in the footer and live diagnostic reports. The [upgrade guide](UPDATE.md) covers the transition from RC1 and rollback.

- Open **Cameras** to check a recorder, update its connection, change recording policy or pause a camera while keeping its archive. Manage reusable camera accounts under **Security → Credentials**.

- [Connect another Akealens site](docs/FEDERATION.md) over a private network. Group cameras by site and share live video, talkback, PTZ, playback and export selectively.
- [Back up configuration and SQLite](docs/BACKUPS.md) from Settings. Download a password-protected file or schedule copies to SMB. Keep a separate backup of the videos.
- [Connect Home Assistant](docs/HOME-ASSISTANT.md) for monitoring, recording triggers, live WebRTC, PTZ and archive playback. Start with monitoring only and add permissions as needed.
- Keep recordings local or configure [SMB storage](docs/SMB.md) for primary storage, backup or age-based archiving. Read the retention and recovery notes before enabling it.
- Review a motion event as its parts become available. Download a finished event or [export a camera and time range](docs/INSTALLATION.md#recording-duration-and-export).
  The export can start earlier or end later to keep selected footage. Check the reported source times before sharing.
- Watch HD/SD live video with WebRTC or use the HLS fallback. Use pan, tilt and two-way audio on supported cameras.
- Record ONVIF motion with configurable pre-roll, post-roll and retention. Optionally keep only motion episodes with camera-detected people. The shared RAM buffer reduces idle writes and saves motion segments to persistent storage as they close.
- Manage local and federated camera access under **Security → Users / Roles**. Assign hiding and permanent deletion separately for each local camera. Only administrators can restore hidden clips.
- Use the interface in English, German, French, Italian, Spanish, Russian, Thai or Simplified Chinese.

[Image installation and migration](docs/IMAGES.md) · [Release notes](https://github.com/akea-dev/akealens/releases) · [Distribution review](docs/DISTRIBUTION.md)

## Recording by camera

Select **Continuous recording (24/7)** under **Settings → Recording** to record all enabled cameras. Individual motion settings are retained. [Recording audio](docs/INSTALLATION.md#recording-audio) can still follow the system default or use a camera override. Choose a motion policy in Settings to restore those controls and enable 24/7 on selected cameras only. [Storage and timeline details](docs/INSTALLATION.md#continuous-recording).

Under **Cameras → select a camera → Recording**, each duration has its own **System default** checkbox. Clear it to set 0–120 seconds before motion or 0–600 seconds after it. Zero and explicit values equal to the current default remain fixed. Check it again to follow future changes. Existing configurations remain in place on upgrade.

**All motion** keeps every motion episode. **People only** requires both motion and person notifications from the camera and keeps the complete associated episode. The recorder and Recording Integrity retain the starting rules across clip rotation and post-roll. Reload the camera page to check pending changes. A longer pre-roll needs time to fill. Archived clips remain unchanged.

## Tested hardware

The project has been tested with **Tapo C200 and C210** cameras on a **Raspberry Pi 4 running 64-bit Linux**. Check the [camera compatibility table](COMPATIBILITY.md) for firmware, recording formats, live video and controls. The camera may require the Tapo app for initial setup. See the [validation guide](docs/VALIDATION.md) for hardware checks.

Using another camera or firmware version? [Share a camera compatibility report](https://github.com/akea-dev/akealens/issues/new?template=camera_compatibility.yml). One success or problem is enough. No pull request needed.

## Documentation

| Task | Guide |
| --- | --- |
| Set up the recorder | [Single-file LAN setup](docs/IMAGES.md#single-file-lan-setup) / [HTTPS setup](docs/INSTALLATION.md#new-lan-installation) · [First recording](docs/INSTALLATION.md#3-start-and-record-an-event) · [Factory settings](docs/INSTALLATION.md#factory-settings) |
| Review recorder changes and capacity limits | [RC1 recorder design](docs/RECORDER-RC1.md) |
| Understand the architecture | [Camera connections and ports](docs/INSTALLATION.md#camera-connectivity) · [Streaming and recording](docs/LIVE-STREAMING.md#streaming-and-recording) |
| Find, save or delete footage | [File view](docs/INSTALLATION.md#file-view) · [Time-range export](docs/INSTALLATION.md#recording-duration-and-export) · [SMB storage](docs/SMB.md) |
| Manage access | [Camera permissions](docs/INSTALLATION.md#camera-permissions-and-default-credentials) · [Optional remote access](TURN-SETUP.md) |
| Investigate a problem | [Troubleshooting](docs/INSTALLATION.md#troubleshooting) · [Live streaming](docs/LIVE-STREAMING.md) · [Recorder diagnostics](docs/RECORDER-DIAGNOSTICS.md) |
| Maintain an installation | [Backup, update and rollback](UPDATE.md) · [Hardware checks](docs/VALIDATION.md#physical-raspberry-pi-and-camera-acceptance) |

## Quick start

Docker Compose pulls the official Akealens image from the GitHub Container Registry (GHCR) for 64-bit Linux (AMD64 or ARM64). You can install it without a GitHub account, a Git checkout or a local build.

Use the templates from your [published release](https://github.com/akea-dev/akealens/releases). The 1.0.0 templates pin `ghcr.io/akea-dev/akealens:v1.0.0` by default so you control when to upgrade. The `rc` channel follows release candidates. The `beta` and `latest` channels are reserved for beta and stable releases respectively.

Pick **one** setup. Save the chosen template as `compose.yaml` in an empty private folder.

| If you want to... | Template | Instructions |
| --- | --- | --- |
| Record at home without a proxy | [compose.lan.yaml](compose.lan.yaml) | [First recording](docs/QUICKSTART.md) |
| Use your existing Traefik network and HTTPS | [compose.traefik.yaml](compose.traefik.yaml) | [Connect Traefik](docs/TRAEFIK.md) |
| Keep separate configuration files behind a proxy | [compose.ghcr.yaml](compose.ghcr.yaml) | [Proxy and environment files](docs/IMAGES.md#new-installation-without-git) |

Already installed? Follow the [update guide](UPDATE.md) to keep your settings, camera passwords and recordings.

The [single-file LAN setup](docs/IMAGES.md#single-file-lan-setup) needs only the Docker host's private IPv4 address and an initial password. No separate environment file is required. Use this option only on a trusted network because HTTP is unencrypted.

1. Save [compose.lan.yaml](compose.lan.yaml) as `compose.yaml` in a private directory and edit `x-lan-ip` and `ADMIN_PASSWORD`.
2. Run `docker compose up -d` and sign in as `admin` at `http://<host-ip>:8080`.
3. Remove both ADMIN entries and run `docker compose up -d` again. [Back up the entire data directory](UPDATE.md#updating-a-published-image) with the service stopped, including `installation.key`.

See [optional settings](docs/IMAGES.md#optional-settings) for timezone, storage, camera networking and trusted proxy options.

Choose **Cameras → Add camera**, enter the name, address and local account (or use a saved default) and select **Save camera**. Review access under **Security → Roles**. On the camera’s **Overview** tab, select **Test connection and enable recording**. Trigger motion, wait for post-roll and play the finished recording.

[Local build and HTTPS setup](docs/INSTALLATION.md) / [Update and rollback](UPDATE.md) / [Remote access with HTTPS and TURN](TURN-SETUP.md)

## Interface

![Akealens live player with camera controls, timeline and calendar](docs/screenshots/timeline.webp)

RC1 examples use synthetic cameras and accounts. Browse [Overview](docs/screenshots/camera-overview.png), [Recording](docs/screenshots/camera-recording.png), [Credentials](docs/screenshots/camera-credentials.png), [Roles](docs/screenshots/camera-roles.png) and [Add camera](docs/screenshots/camera-new.png). Personal live diagnostics are in [Diagnostic settings](docs/screenshots/diagnostic-tools.png).

The player and the following examples show version 1.0.0, build 26Q4.1-beta.7, with simulated events and an AI-generated garden scene in the player.

- [Mobile timeline](docs/screenshots/mobile.webp) and [navigation menu](docs/screenshots/menu.webp)
- [Recording clip rotation interval](docs/screenshots/clip-rotation.png) and [range export](docs/screenshots/export-range.png)
- [Pending recorder changes](docs/screenshots/recorder-pending.png) and [interruption evidence](docs/screenshots/recorder-interruption.png)
- [Recording settings](docs/screenshots/settings.webp) and [storage overview](docs/screenshots/storage.webp)
- [System health](docs/screenshots/setup-check.webp), [camera diagnostics](docs/screenshots/camera-diagnostics.webp), [recording integrity](docs/screenshots/recording-integrity.webp) and [camera capacity](docs/screenshots/ux-82/capacity.webp).
- [Screenshot gallery](docs/screenshots/ux-82/README.md) with desktop, tablet and mobile examples in both themes.

## Recording and monitoring defaults

New installations record all motion with 10 seconds of pre-roll and 25 seconds of post-roll. Local retention starts at 30 days with a 2 GiB free-space reserve. Review **Settings** before relying on the archive. Space pressure can remove recordings earlier.

**Diagnostics → System Health** is available immediately. To verify saved footage against received events, enable **Recording integrity monitoring** under **Diagnostics → Diagnostic settings**. The separate **Recorder diagnostics** switch enables incident reports. Both are off by default. See the [48-hour observation guide](docs/RECORDER-DIAGNOSTICS.md#observe-for-48-hours).

## Camera ping history

Camera ping monitoring defaults to on. Use **Diagnostics → Diagnostic settings → Camera ping monitoring** to change it live. Saved choices override `PING_HISTORY`. An explicit 0 remains off because an old sample value is indistinguishable from a deliberate opt-out. On upgrade remove an inherited stock line or enable it in Diagnostic settings. **Diagnostics → System Health → Cameras → Ping** retains the previous 24 hours. A background task uses Linux ICMP datagram sockets and each active camera worker’s validated address. No ping binary, raw socket or extra container capability is needed. If the runtime denies ICMP, the panel reports that monitoring is unavailable.

The task staggers probes about five seconds apart per camera. Each completed two-minute window shows local start time, average latency of successful replies, replies over attempts and the percentage unanswered. Skipped probes do not count. The separate `ping-history.sqlite3` file keeps 24 hours of summaries while monitoring runs. Busy storage can leave blank windows. The main database is unchanged.

A camera can ignore pings while recording normally. Recording Integrity can mention repeated misses in an overlapping window if the camera has also answered pings. These observations cannot establish the cause of a gap, change its verdict or trigger recovery.

## Feedback and security

Search [existing issues](https://github.com/akea-dev/akealens/issues), [report a bug](https://github.com/akea-dev/akealens/issues/new?template=bug_report.yml) or [request a feature](https://github.com/akea-dev/akealens/issues/new?template=feature_request.yml). Remove credentials, network details and identifiable footage before posting.

See [Contributing to Akealens](CONTRIBUTING.md) for development setup, testing and pull requests.

For suspected vulnerabilities, follow the [private reporting instructions](SECURITY.md). Please keep security reports out of public issues.

## Credits and licensing

Copyright © 2026 Akealens contributors. Akealens is free software under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`). You may use, modify and redistribute it under those terms. It is provided without warranty to the extent permitted by law.

Akealens is a modified version of [Tapo Uploader by Luigi Elle Balotta](https://github.com/LuigiElleBalotta/tapo-uploader). Changes in 2026 include local recording, camera control, storage and the web interface. The [original MIT notice](source/licenses/tapo-uploader-MIT.txt) and [third-party terms](THIRD_PARTY_NOTICES.md) remain in effect. The [RC1 release](https://github.com/akea-dev/akealens/releases/tag/v1.0.0-rc.1) includes the image digests and a corresponding source archive with its SHA-256 checksum. No codec patent clearance is implied.

TP-Link and Tapo are third-party trademarks. Akealens is an independent project with no affiliation or endorsement.
