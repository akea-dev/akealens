# <img src="source/akealens/static/apple-touch-icon.png" alt="Akealens logo" width="38" height="38" align="middle" hspace="6">Akealens

**A self-hosted network video recorder (NVR) for TP-Link Tapo cameras.**

Your camera detects motion. Akealens records what happened before, during and after it. Watch live video or find a clip in your browser. Run it on a Raspberry Pi or home server with your own storage. Local recording works without a subscription or a dedicated GPU.

**1.1.0 Release Candidate 1** · [Try RC1](https://github.com/akea-dev/akealens/blob/v1.1.0-rc.1/docs/QUICKSTART.md) · [Install 1.0.0 Stable](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md) · [Compare versions](docs/CHOOSING.md#which-version-am-i-using) · [All guides](docs/README.md)

<a name="interface"></a>
[![Akealens showing the garden, a pan and tilt controller and three saved views](docs/screenshots/guide/live-dark.webp)](docs/TOUR.md)

*Early 1.1.0 interface with simulated footage. [Explore the desktop and mobile views](docs/TOUR.md). Some controls have changed since these images were taken.*

## What you can do in 1.1.0 RC1

- **Look at the gate, then return to the garden.** On a supported camera, save named views, tap a thumbnail to move and set a Home position. [Choose when to return](docs/PTZ.md#saved-positions-and-home) or [plan a patrol](docs/PTZ.md#patrols-events-and-visibility).
- **Find a visitor in an afternoon of video.** Open [Activity](docs/ARCHIVE.md#recordings-and-detections-in-activity) and jump from a detection to the recording. The list adapts to each clip's recording mode.
- **Change a camera setting from the same browser.** Read supported [Tapo settings](docs/TAPO-DEVICE.md), adjust a detector or the speaker and check what the camera accepted. Available controls depend on model and firmware.
- **Help manage another location.** With a confirmed [Managed Site](docs/FEDERATION.md#managing-cameras-on-another-site), an administrator can change cameras at a second recorder. The recording site keeps the original archive. Limited sharing is available too.

[Test RC1 in isolation](docs/INSTALLATION.md#try-110-in-isolation) · [Review the changes](CHANGELOG.md) · [See the 1.0.0 interface](https://github.com/akea-dev/akealens/blob/v1.0.0/README.md#interface)

<a name="what-you-can-do-with-100"></a>

## Recording features in both versions

By default, Akealens aims to save **10 seconds before motion** and **25 seconds after it stops**. See how a visitor arrived, then [save the relevant interval](docs/ARCHIVE.md#recording-duration-and-export).

- <a name="recording-by-camera"></a>**Choose what to keep.** Record the driveway continuously and the garden only on motion. [People only](docs/RECORDING.md) works when the camera reports both motion and people.
- **Watch and respond.** Switch between HD and SD on your phone or computer. Pan and tilt supported cameras. [Talkback](docs/LIVE-STREAMING.md#speak-through-the-camera) also needs HTTPS, WebRTC and a Tapo login.
- **Decide who sees what.** Give someone a live view of the entrance without access to the archive. [Check roles](docs/EVERYDAY.md#share-one-live-view) before sharing.
- **Choose where recordings live.** Set how long to keep clips locally or on a [NAS over SMB](docs/SMB.md).
- **See two locations in one browser.** [Link another recorder](docs/FEDERATION.md) over a private network. Each site keeps recording if the link drops.
- **Connect Home Assistant.** [Monitor a camera or trigger a recording](docs/HOME-ASSISTANT.md) from an automation, for example when a door opens.
- **Check what was saved.** Enable [Recording Integrity](docs/TROUBLESHOOTING.md#recording-integrity) to compare events the recorder received with the footage in the archive. It cannot detect an event the camera never reported.

<a name="tested-hardware"></a>

<a name="will-it-work-with-my-setup"></a>

## Will it run on my hardware?

Akealens uses the camera's own detections and normally saves its H.264 video without re-encoding. Motion mode still reads the stream continuously to keep the seconds before an event. [How this differs from server-side detection](docs/CHOOSING.md#where-does-detection-happen).

| What you need | What to check |
| --- | --- |
| A compatible Tapo camera | Local Camera Account, H.264 over RTSP and ONVIF notifications for motion recording. The Tapo app may be needed for setup. [Tested models](COMPATIBILITY.md) include C200 v5 and C210 v3. |
| An always-on computer | Docker Engine and Compose v2 on 64-bit Linux (ARM64 or AMD64). Tested on Raspberry Pi 4. |
| Space for video | One continuous 3 Mbit/s stream uses about **32.4 GB per day** before audio and overhead. [Estimate disk space](docs/CHOOSING.md#how-much-disk-space-should-i-allow). |

The [Camera capacity test](docs/CAPACITY.md) estimates how many cameras you can add. In one [Pi 4 development trial](docs/CHOOSING.md#what-has-been-measured), two real feeds plus ten simulated streams passed. With two real feeds and eleven simulated streams, the test exceeded CPU and archive delay limits. That short test cannot predict how many physical cameras your network and recorder can sustain.

<a name="quick-start"></a><a name="which-version-am-i-reading"></a>

## Make your first recording with 1.1.0 RC1

Use an isolated test host for [`v1.1.0-rc.1`](https://github.com/akea-dev/akealens/releases/tag/v1.1.0-rc.1), build `26Q4.2-rc.1`. For a stable installation use the [1.0.0 guide](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md) and its [LAN template](https://raw.githubusercontent.com/akea-dev/akealens/v1.0.0/compose.lan.yaml). For an existing recorder, first [test a stopped copy](UPDATE.md#independent-restore-check).

For a new installation on a **trusted home network**, follow the [step-by-step setup](docs/QUICKSTART.md). The LAN template uses unencrypted HTTP. Keep the ports private. For HTTPS, see [Traefik](docs/TRAEFIK.md) or [other setups](docs/IMAGES.md).

1. Save the [RC template](https://raw.githubusercontent.com/akea-dev/akealens/v1.1.0-rc.1/compose.lan.yaml) as `compose.yaml` in a new private directory. Set `x-lan-ip` to the computer's private IPv4 address and replace the value of `ADMIN_PASSWORD` with a unique password. Check space under `/srv/akealens`.
2. Run `docker compose config --quiet && docker compose up -d` there. When `docker compose ps` shows **healthy**, visit `http://<host-ip>:8080` and sign in as `admin`. Remove both `ADMIN_` entries and run `docker compose up -d` again.
3. Enable motion detection in the Tapo app. In **Cameras → Add camera**, enter a name, the camera's address and its local Camera Account. Save, review **Security → Roles**, then choose **Overview → Test connection and enable recording**.
4. Let the buffer fill, walk past the camera, leave the scene quiet for a minute and play the clip in **Live & Archive**. [No recording?](docs/QUICKSTART.md#if-something-goes-wrong)

<a name="documentation"></a><a name="explore-further"></a>

## Guides and support

[Everyday tasks](docs/EVERYDAY.md) · [Playback and export](docs/ARCHIVE.md) · [Backup](docs/BACKUPS.md) · [Update and rollback](UPDATE.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)

<a name="camera-ping-history"></a><a name="recording-and-monitoring-defaults"></a>
[Recording defaults](docs/RECORDING.md) · [Camera diagnostics](docs/TROUBLESHOOTING.md#camera-ping-history) · [Remote access](TURN-SETUP.md) · [Architecture](docs/ARCHITECTURE.md) · [API](docs/API.md) · [Release notes](CHANGELOG.md)

<a name="feedback-and-security"></a>
[Tried another camera? Share your result](https://github.com/akea-dev/akealens/issues/new?template=camera_compatibility.yml) · [Issues and feature requests](https://github.com/akea-dev/akealens/issues) · [Contribute](CONTRIBUTING.md)

Keep recordings, credentials, network details and raw logs private. [Report security issues privately](SECURITY.md).

## Credits and licensing

Copyright © 2026 Akealens contributors. Akealens is free software under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`), without warranty to the extent permitted by law.

Akealens is a modified version of [Tapo Uploader by Luigi Elle Balotta](https://github.com/LuigiElleBalotta/tapo-uploader). Changes in 2026 include local recording, camera control, storage and the web interface. The [original MIT notice](source/licenses/tapo-uploader-MIT.txt) and [third-party terms](THIRD_PARTY_NOTICES.md) remain in effect. See the [RC release](https://github.com/akea-dev/akealens/releases/tag/v1.1.0-rc.1) or the [stable release](https://github.com/akea-dev/akealens/releases/tag/v1.0.0) for image digests and corresponding source. Follow the [distribution guide](docs/DISTRIBUTION.md) for verification. No codec patent clearance is implied.

TP-Link and Tapo are third-party trademarks. Akealens is independent of TP-Link and is not endorsed by it.
