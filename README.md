# <img src="source/akealens/static/apple-touch-icon.png" alt="" width="36" height="36" align="middle"> Akealens

**Record your TP-Link Tapo cameras on a Raspberry Pi or home server.** Keep video on your own drives, watch live and find past events from a phone or computer. Local recording needs no subscription or dedicated GPU.

[Install 1.0.0 Stable](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/QUICKSTART.md) · [Try 1.1.0 RC1](https://github.com/akea-dev/akealens/blob/v1.1.0-rc.1/docs/QUICKSTART.md) · [Check your camera](COMPATIBILITY.md) · [Screen tour](docs/TOUR.md)

<a name="interface"></a>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/guide/garden-dark.webp">
  <img alt="Garden camera playing a recording with a timeline below the video and the day's Activity list on the right" src="docs/screenshots/guide/garden-light.webp">
</picture>

*[Akealens 1.1.0 at full size](docs/screenshots/guide/garden-light.webp) with simulated footage. Pick a recording in Activity, then use the timeline to explore the rest of the day.*

<a name="what-you-can-do-with-100"></a><a name="recording-by-camera"></a>

## Catch the start of a visit

When someone walks up to the door, the camera reports motion. Akealens keeps a short buffer so the clip can start **10 seconds before the alert** and continue **25 seconds after motion stops**. Change both times or choose [motion or continuous recording](docs/RECORDING.md) for each camera.

Looking for a delivery? Choose the day, jump to an event and [save just the part you need](docs/ARCHIVE.md#recording-duration-and-export). Keep recordings on a local drive or [send finished clips to a NAS](docs/SMB.md) over SMB.

## Check the gate from your phone

Watch [live video with sound](docs/LIVE-STREAMING.md) in your browser. On a compatible camera, use the [pan and tilt controls](docs/TOUR.md#frame-a-view) to save a view of the gate. Tap **Gate** to look there and **Home** to face the garden again.

<p align="center">
  <a href="docs/TOUR.md#use-a-phone"><img src="docs/screenshots/guide/mobile-light.webp" width="260" alt="Akealens 1.1.0 on a phone with live video, pan and tilt controls, Home and saved views"></a>
</p>

From the same browser you can [schedule a PTZ patrol](docs/PTZ.md#patrols-events-and-visibility) or change [Tapo settings](docs/TAPO-DEVICE.md) such as detection sensitivity and speaker volume. Controls and audio vary by model and firmware. [Talkback](docs/LIVE-STREAMING.md#speak-through-the-camera) also needs HTTPS, WebRTC and a Tapo login.

## Connect your home

- **[Home Assistant](docs/HOME-ASSISTANT.md#example-automation)** can start a recording when a door sensor opens, even if the camera misses the movement.
- **[Users and permissions](docs/EVERYDAY.md#share-one-live-view)** let you share a live view of the entrance without giving access to saved clips.
- **[Federation](docs/FEDERATION.md)** brings cameras from two homes into one browser. Each recorder keeps saving locally if the link drops.

<a name="tested-hardware"></a>

## Will it work with my setup?

**Camera.** The [compatibility guide](COMPATIBILITY.md) covers hands-on tests with the **Tapo C200 v5 and C210 v3**. Look for a local Camera Account and H.264 video over RTSP. Motion recording also needs ONVIF events. Some battery models lack the required stream.

**Recorder.** Use an always-on computer with 64-bit Linux (ARM64 or AMD64), Docker Engine and Compose v2. Akealens uses the camera’s own detections and normally saves video without re-encoding. See the [Raspberry Pi 4 tests](docs/CHOOSING.md#what-has-been-measured) and [check capacity on your own hardware](docs/CAPACITY.md).

**Storage.** One continuous 3 Mbit/s video stream uses about 32 GB a day before audio and overhead. [Estimate your storage](docs/CHOOSING.md#how-much-disk-space-should-i-allow).

<a name="quick-start"></a><a name="which-version-am-i-reading"></a>

## Make your first recording

For a trusted home network, use **one Compose file**. Set the recorder’s private IP address and a new admin password, start Akealens, then add your camera and walk past it. Keep the HTTP ports private.

- **[1.0.0 Stable](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/QUICKSTART.md)** is the current stable release. [Compare its features with 1.1.0](docs/CHOOSING.md#which-version-am-i-using).
- **[1.1.0 Release Candidate 1](https://github.com/akea-dev/akealens/blob/v1.1.0-rc.1/docs/QUICKSTART.md)** includes the Activity list, saved views and expanded camera settings shown here. Try it on a separate host. For an existing installation, [test an upgrade on a stopped copy](UPDATE.md#independent-restore-check) first.

<a name="documentation"></a><a name="explore-further"></a><a name="camera-ping-history"></a><a name="recording-and-monitoring-defaults"></a><a name="feedback-and-security"></a>

[All guides](docs/README.md) · [HTTPS setup](docs/TRAEFIK.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Changelog](CHANGELOG.md) · [Contribute](CONTRIBUTING.md)

[Tried another camera? Share your result](https://github.com/akea-dev/akealens/issues/new?template=camera_compatibility.yml). Keep video, credentials and network details private. [Report security issues privately](SECURITY.md).

## Credits and licensing

Copyright © 2026 Akealens contributors. Akealens is free software under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`), without warranty to the extent permitted by law.

Akealens is a modified version of [Tapo Uploader by Luigi Elle Balotta](https://github.com/LuigiElleBalotta/tapo-uploader). Changes in 2026 include local recording, camera control, storage and the web interface. The [original MIT notice](source/licenses/tapo-uploader-MIT.txt) and [third-party terms](THIRD_PARTY_NOTICES.md) remain in effect. See the [RC release](https://github.com/akea-dev/akealens/releases/tag/v1.1.0-rc.1) or the [stable release](https://github.com/akea-dev/akealens/releases/tag/v1.0.0) for image digests and corresponding source. Follow the [distribution guide](docs/DISTRIBUTION.md) for verification. No codec patent clearance is implied.

TP-Link and Tapo are third-party trademarks. Akealens is independent of TP-Link and is not endorsed by it.
