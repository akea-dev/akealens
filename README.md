# <img src="source/akealens/static/apple-touch-icon.png" alt="Akealens logo" width="38" height="38" align="middle" hspace="6">Akealens

**A self-hosted network video recorder (NVR) for TP-Link Tapo cameras.**

Your camera detects motion. Akealens records what happened before, during and after it. Watch live video or find a clip in your browser. Run it on a Raspberry Pi or home server with your own storage. Local recording works without a subscription or a dedicated GPU.

[**Make your first recording**](docs/QUICKSTART.md) · [Check your camera](COMPATIBILITY.md) · [Take the tour](docs/TOUR.md) · [All guides](docs/README.md) · [1.0.0 Stable](https://github.com/akea-dev/akealens/releases/tag/v1.0.0)

<a name="interface"></a>
<a href="docs/TOUR.md">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/timeline-desktop.png">
    <img src="docs/screenshots/timeline.webp" alt="A fox crossing the garden, with the day's events and recording timeline beside the live view">
  </picture>
</a>

*Simulated garden footage in 1.0.0 Beta 7. [See the phone view and camera setup](docs/TOUR.md#use-a-phone).*

## What happened in the garden last night?

Open the camera, choose yesterday and tap an event. By default, Akealens aims to save **10 seconds before motion** and **25 seconds after it stops**. You can see where the visitor came from and [export the part you want to keep](docs/ARCHIVE.md#recording-duration-and-export).

- <a name="recording-by-camera"></a>**Choose what to keep.** Record the driveway continuously and the garden only on motion. [People only](docs/RECORDING.md) works when the camera reports both motion and people.
- **Watch and respond.** Switch between HD and SD on your phone or computer. Pan and tilt supported cameras. [Talkback](docs/LIVE-STREAMING.md#speak-through-the-camera) also needs HTTPS, WebRTC and a Tapo login.
- **Adjust the camera itself.** Change [motion sensitivity or speaker volume](docs/TAPO-DEVICE.md) in the browser and read back the value. Available settings vary by camera and firmware.
- **Decide who sees what.** Give someone a live view of the entrance without access to the archive. [Check roles](docs/EVERYDAY.md#share-one-live-view) before sharing.
- **Choose where recordings live.** Set how long to keep clips locally or on a [NAS over SMB](docs/SMB.md).
- **See two locations in one browser.** [Link another recorder](docs/FEDERATION.md) over a private network. Each site keeps recording if the link drops.
- **Connect Home Assistant.** [Monitor a camera or trigger a recording](docs/HOME-ASSISTANT.md) from an automation, for example when a door opens.
- **Check what was saved.** Enable [Recording Integrity](docs/TROUBLESHOOTING.md#recording-integrity) to compare events the recorder received with the footage in the archive. It cannot detect an event the camera never reported.

<a name="tested-hardware"></a>

## Will it run on my hardware?

Akealens uses the camera's own detections and normally saves its H.264 video without re-encoding. Motion mode still reads the stream continuously to keep the seconds before an event. [How this differs from server-side detection](docs/CHOOSING.md#where-does-detection-happen).

| What you need | What to check |
| --- | --- |
| A compatible Tapo camera | Local Camera Account, H.264 over RTSP and ONVIF notifications for motion recording. The Tapo app may be needed for setup. [Tested models](COMPATIBILITY.md) include C200 v5 and C210 v3. |
| An always-on computer | Docker Engine and Compose v2 on 64-bit Linux (ARM64 or AMD64). Tested on Raspberry Pi 4. |
| Space for video | One continuous 3 Mbit/s stream uses about **32.4 GB per day** before audio and overhead. [Estimate disk space](docs/CHOOSING.md#how-much-disk-space-should-i-allow). |

In a [102-minute field check](docs/CHOOSING.md#what-has-been-measured), median CPU use across all four cores was **2.41%** on a Pi 4 with two cameras and little motion and **4.40%** on another Pi 4 recording one camera continuously. Busy scenes and simultaneous exports can use more CPU. The built-in [Camera capacity test](docs/CAPACITY.md) estimates headroom on your own machine.

<a name="quick-start"></a>

## Make your first recording with 1.0.0 Stable

For a new installation on a **trusted home network**, follow the [step-by-step setup](docs/QUICKSTART.md). The LAN template uses unencrypted HTTP. Keep the ports private. For HTTPS, see [Traefik](docs/TRAEFIK.md) or [other setups](docs/IMAGES.md).

1. Save the [release template](https://raw.githubusercontent.com/akea-dev/akealens/v1.0.0/compose.lan.yaml) as `compose.yaml` in a new private directory. Set `x-lan-ip` to the computer's private IPv4 address and replace the value of `ADMIN_PASSWORD` with a unique password. Check space under `/srv/akealens`.
2. Run `docker compose config --quiet && docker compose up -d` there. When `docker compose ps` shows **healthy**, visit `http://<host-ip>:8080` and sign in as `admin`. Remove both `ADMIN_` entries and run `docker compose up -d` again.
3. Enable motion detection in the Tapo app. In **Cameras → Add camera**, enter a name, the camera's address and its local Camera Account. Save, review **Security → Roles**, then choose **Overview → Test connection and enable recording**.
4. Let the buffer fill, walk past the camera, leave the scene quiet for a minute and play the clip in **Live & Archive**. [No recording?](docs/TROUBLESHOOTING.md)

<a name="documentation"></a>

## Guides and support

[Everyday tasks](docs/EVERYDAY.md) · [Playback and export](docs/ARCHIVE.md) · [Backup](docs/BACKUPS.md) · [Update and rollback](UPDATE.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)

<a name="camera-ping-history"></a><a name="recording-and-monitoring-defaults"></a>
[Recording defaults](docs/RECORDING.md) · [Camera diagnostics](docs/TROUBLESHOOTING.md#camera-ping-history) · [Remote access](TURN-SETUP.md) · [Architecture](docs/ARCHITECTURE.md) · [API](docs/API.md) · [Release notes](CHANGELOG.md)

<a name="feedback-and-security"></a>
[Tried another camera? Share your result](https://github.com/akea-dev/akealens/issues/new?template=camera_compatibility.yml) · [Issues and feature requests](https://github.com/akea-dev/akealens/issues) · [Contribute](CONTRIBUTING.md)

Keep recordings, credentials, network details and raw logs private. [Report security issues privately](SECURITY.md).

## Credits and licensing

Copyright © 2026 Akealens contributors. Akealens is free software under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`). You may use, modify and redistribute it under those terms. It is provided without warranty to the extent permitted by law.

Akealens is a modified version of [Tapo Uploader by Luigi Elle Balotta](https://github.com/LuigiElleBalotta/tapo-uploader). Changes in 2026 include local recording, camera control, storage and the web interface. The [original MIT notice](source/licenses/tapo-uploader-MIT.txt) and [third-party terms](THIRD_PARTY_NOTICES.md) remain in effect. See the [stable release](https://github.com/akea-dev/akealens/releases/tag/v1.0.0) for source and image digests and the [distribution guide](docs/DISTRIBUTION.md) for verification. No codec patent clearance is implied.

TP-Link and Tapo are third-party trademarks. Akealens is an independent project with no affiliation or endorsement.
