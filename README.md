# Akealens

**A self-hosted video recorder for TP-Link Tapo cameras.** Record on a Raspberry Pi or another Linux machine, open a live view on your phone and go back to the moment something happened. You choose which cameras record, where the footage lives and who can see it.

[![Image and regression tests on main](https://github.com/akea-dev/akealens/actions/workflows/image-smoke.yml/badge.svg?branch=main)](https://github.com/akea-dev/akealens/actions/workflows/image-smoke.yml?query=branch%3Amain)
[![RTSP variable frame rate lab on main](https://github.com/akea-dev/akealens/actions/workflows/vfr-lab.yml/badge.svg?branch=main)](https://github.com/akea-dev/akealens/actions/workflows/vfr-lab.yml?query=branch%3Amain)

[**Install 1.0.0 and make your first recording**](docs/QUICKSTART.md) · [Check your camera](COMPATIBILITY.md) · [Browse the guides](docs/README.md) · [Upgrade safely](UPDATE.md)

<a name="interface"></a>[![Live camera view with directional controls in the dark theme](docs/screenshots/guide/live-dark.webp)](docs/TOUR.md)

*Development preview of 1.1.0 with synthetic footage. [See the desktop and mobile tour](docs/TOUR.md).*

## What you can do with 1.0.0

- <a name="recording-by-camera"></a>**Catch the start of an event.** Keep video from before motion through the quiet period afterwards. Record all motion, save only events the camera classifies as involving a person, or record continuously. Mix policies across cameras.
- **Watch from a browser.** Switch between HD and SD, pan and tilt a supported camera or use two-way audio over HTTPS and WebRTC. HLS provides a receive-only fallback. The interface supports eight languages and light and dark themes.
- **Find and save footage.** Pick a day on the timeline, review a multi-part event or export a time range. Video cuts can include extra footage around keyframes. Check the included times before sharing.
- **Keep control of storage.** Normal recording copies H.264 video without re-encoding. Choose compatible MP4 with AAC or preserve supported camera audio in MOV. Keep files locally or use an SMB share for storage, backup or archiving.
- **Share selectively.** Assign camera permissions to roles, view another recorder over a private network with Federation or connect Home Assistant for monitoring, recording triggers and playback.
- **Check your recordings.** Enable Recording Integrity to compare received events with the video actually saved. A working live stream alone cannot confirm that an event reached the archive.

## Will it work with my setup?

| You need | What to check |
| --- | --- |
| <a name="tested-hardware"></a>A compatible camera | Start with a local camera account, H.264 over RTSP and ONVIF notifications for event recording. The Tapo app may be needed for setup. [Physical tests](COMPATIBILITY.md#project-tests) include the C200 v5 and C210 v3. Features vary by firmware. |
| An always-on host | Docker Engine and Compose v2 on 64-bit Linux, ARM64 or AMD64. The project uses Raspberry Pi 4 for field tests. [Estimate capacity on your own host](docs/CAPACITY.md). |
| Persistent storage | Allow space for recordings, temporary work and backups. At 3 Mbit/s, one continuous stream produces about **32.4 GB per day** before audio and overhead. Actual rates vary. |

## Quick start

For a **new installation** on a trusted LAN, the following file pins the published [1.0.0 image](https://github.com/akea-dev/akealens/releases/tag/v1.0.0). HTTP carries credentials and video in clear text. Keep these ports private. For HTTPS use [Traefik](docs/TRAEFIK.md) or [your own proxy](docs/IMAGES.md#new-installation-without-git).

```sh
umask 077
mkdir akealens && cd akealens &&
curl -fsSL https://raw.githubusercontent.com/akea-dev/akealens/v1.0.0/compose.lan.yaml -o compose.yaml
```

1. In `compose.yaml`, set `x-lan-ip` to the Docker host's private IPv4 address and replace `CHANGE_ME` in `ADMIN_PASSWORD` with a long, unique password. Check that `/srv/akealens` is available for data.
2. In that directory run `docker compose config --quiet && docker compose up -d`. When `docker compose ps` shows **healthy**, sign in as `admin` at `http://<host-ip>:8080`.
3. Remove both `ADMIN_` lines and run `docker compose up -d` again. Your account stays in the database.
4. Enable motion detection in the Tapo app. Under **Cameras → Add camera**, enter the camera address and its local Camera Account. Save, review **Security → Roles**, then choose **Overview → Test connection and enable recording**.
5. Walk through the scene, leave it quiet for about a minute and play the event in **Live & Archive**. [Trouble seeing it?](docs/QUICKSTART.md#if-something-goes-wrong)

<a name="recording-and-monitoring-defaults"></a>New installations keep 10 seconds before motion and 25 seconds after it. Review the 30-day retention setting and 2 GiB reserve. Space pressure can remove video sooner. [Back up the full stopped installation](UPDATE.md#updating-a-published-image), including `installation.key`. A configuration backup excludes video.

## Which version am I reading?

**[1.0.0 Stable](https://github.com/akea-dev/akealens/tree/v1.0.0)** is the published release, build `26Q4.1`. Use its [versioned guides](https://github.com/akea-dev/akealens/tree/v1.0.0/docs) for the exact screen labels and options in that image.

**1.1.0 is in development.** This branch documents the upcoming [PTZ controls, presets and patrols](docs/PTZ.md), [Tapo device settings](docs/TAPO-DEVICE.md), [Managed Sites](docs/FEDERATION.md) and [updated roles](docs/INSTALLATION.md#camera-permissions-and-default-credentials). The quick start installs Stable. See the [changelog](CHANGELOG.md) for the differences.

<a name="documentation"></a>

## Explore further

| Goal | Guides |
| --- | --- |
| Run a recorder | [Recording policies and audio](docs/RECORDING.md) · [Playback and export](docs/ARCHIVE.md) · [SMB](docs/SMB.md) · [Backup and restore](docs/BACKUPS.md) |
| Connect other systems | [Home Assistant](docs/HOME-ASSISTANT.md) · [Federation](docs/FEDERATION.md) · [Remote access and TURN](TURN-SETUP.md) |
| <a name="camera-ping-history"></a>Investigate an issue | [Troubleshooting](docs/TROUBLESHOOTING.md) · [Live streaming](docs/LIVE-STREAMING.md) · [Recorder diagnostics](docs/RECORDER-DIAGNOSTICS.md) |
| Understand or change the code | [Architecture](docs/ARCHITECTURE.md) · [API](docs/API.md) · [Validation](docs/VALIDATION.md) · [Contributing](CONTRIBUTING.md) |

<a name="feedback-and-security"></a>[Search issues](https://github.com/akea-dev/akealens/issues) · [Report a bug](https://github.com/akea-dev/akealens/issues/new?template=bug_report.yml) · [Suggest a feature](https://github.com/akea-dev/akealens/issues/new?template=feature_request.yml) · [Share a camera result](https://github.com/akea-dev/akealens/issues/new?template=camera_compatibility.yml)

Use synthetic examples in public reports. Keep credentials, addresses, recordings and raw logs private. [Report security issues privately](SECURITY.md).

## Credits and licensing

Copyright © 2026 Akealens contributors. Akealens is free software under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`), without warranty to the extent permitted by law.

Akealens is a modified version of [Tapo Uploader by Luigi Elle Balotta](https://github.com/LuigiElleBalotta/tapo-uploader). Changes in 2026 include local recording, camera control, storage and the web interface. The [original MIT notice](source/licenses/tapo-uploader-MIT.txt) and [third-party terms](THIRD_PARTY_NOTICES.md) remain in effect. See the [stable release](https://github.com/akea-dev/akealens/releases/tag/v1.0.0) for image digests and corresponding source and the [distribution guide](docs/DISTRIBUTION.md) for verification. No codec patent clearance is implied.

TP-Link and Tapo are third-party trademarks. Akealens is independent of TP-Link and is not endorsed by it.
