# Is Akealens a good fit for my cameras?

[All guides](README.md) · [Tested models](../COMPATIBILITY.md) · [Screen tour](TOUR.md) · [First recording](QUICKSTART.md)

Start with a camera you already own. If it can send a local video stream and report motion, you can try a recording before buying a dedicated recorder or more storage.

## Check the camera first

| Check | Why it matters |
| --- | --- |
| Exact model, hardware revision and firmware | Look up the [compatibility table](../COMPATIBILITY.md). A successful live stream says little about the speaker, camera movement or event delivery. An unlisted revision is still an open question. |
| Local Camera Account and an H.264 RTSP stream | This is the login and video feed the recorder uses. The Tapo app may be needed to set them up. A camera that only streams through a vendor app cannot supply that feed. |
| ONVIF notifications | Enable motion detection and test a real event. For **People only**, check that the camera sends both motion and person notifications. Start with **All motion** so you can tell whether events arrive. |
| An always-on host | Use 64-bit Linux on ARM64 or AMD64 with Docker Engine and Compose v2. An existing computer can work if it stays awake, can reach the camera and has persistent storage. |

The basic recording path uses the **local Camera Account**. Keep your Tapo account password separate. Optional device controls and talkback may require additional credentials. Local recording needs no Akealens cloud account or subscription. The camera's setup, firmware and vendor services have their own requirements.

## Where does detection happen?

Akealens listens to events the camera sends. It normally copies the H.264 video into recordings, so the host can save motion clips without running an object detection model. Preparing files, converting audio, serving viewers and exporting clips still use CPU. A quiet camera still sends video because the recorder keeps a rolling buffer.

**If a camera misses a person**, Akealens cannot recover that classification from the picture. Use **All motion** if general motion is reliable, or **Continuous** to keep footage even without a trigger. Try both daytime and night scenes. [Compare recording modes](RECORDING.md).

If you want the recorder itself to recognize objects in the video, see how [Frigate detects objects locally](https://docs.frigate.video/). If your camera already reports the events you care about, try [recording one of them with Akealens](QUICKSTART.md).

## How much disk space should I allow?

For continuous video, multiply the average bitrate in Mbit/s by **10.8** for decimal GB per day per camera. For example, 3 Mbit/s × 86,400 seconds ÷ 8 = 32,400 MB. Multiply by the days you want to keep and add the cameras together.

| Average video rate | One day | Seven days | 30 days |
| --- | ---: | ---: | ---: |
| 1 Mbit/s | 10.8 GB | 75.6 GB | 324 GB |
| 3 Mbit/s | 32.4 GB | 226.8 GB | 972 GB |
| 5 Mbit/s | 54 GB | 378 GB | 1,620 GB |

These estimates cover video alone. Leave room for audio, file overhead, temporary files, exports and free space. For event recording, measure **the files saved over several typical days**. A busy road, rain or a long lead-in can make a motion archive much larger than expected. Two cameras each saving two hours per day at 3 Mbit/s would together use about 5.4 GB per day for video.

New installations default to 30 days of retention and a 2 GiB free-space reserve. Space pressure can shorten that period. [Plan storage and retention](SMB.md) and keep a separate copy of anything you need long term.

## What has been measured?

The [1.1.0 Pi 4 development run](measurements/1.1.0-milestone-evidence.md#raspberry-pi-4-arm64-measurements) at `9185621` combined two physical feeds with simulated 1440p streams at 20 fps and 4 Mbit/s. It used motion recording, native G.711 audio and integrity monitoring.

| Physical + simulated | Mean host CPU | Longest archive delay | Result |
| --- | ---: | ---: | --- |
| 2 + 6 | 25.22% | 30.59 s | Passed |
| 2 + 10 | 33.12% | 33.09 s | Passed |
| 2 + 11 | 36.78% | 40.96 s | CPU and publication limits exceeded |

The simulated streams ran locally, bypassing camera Wi-Fi and real network paths. The result describes a short test on one machine. Do not size a physical deployment from the passing row. For the [published 1.0.0 field check](https://github.com/akea-dev/akealens/issues/52#issuecomment-8185141006), the hardware, inputs and CPU metric differed.

Before buying another camera, run [Camera capacity](CAPACITY.md) with your usual workloads. Check a real recording afterwards. A benchmark cannot reproduce every Wi-Fi problem or busy night.

## Which version am I using?

Check the footer and the image you deployed. [1.0.0 Stable](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md) shows `1.0.0` and `26Q4.1`. [1.1.0 RC1](https://github.com/akea-dev/akealens/releases/tag/v1.1.0-rc.1) shows `1.1.0` and `26Q4.2-rc.1`. For a local build keep the source commit too. Early development builds shared the Stable version and build number.

| Task | 1.0.0 Stable | 1.1.0 RC1 |
| --- | --- | --- |
| Find footage | Events and separate detection controls | [Activity](ARCHIVE.md#recordings-and-detections-in-activity) combines recordings and applicable detections |
| Move a camera | Directional pan and tilt on supported models | [Saved views, Home, patrols and movement rules](PTZ.md) on compatible cameras |
| Change Tapo settings | A limited set of camera controls | [More device controls](TAPO-DEVICE.md) with model-specific checks and readback |
| Connect two recorders | Share selected views and actions. Administration and deletion stay local. | [Limited sharing and Managed Site](FEDERATION.md#choose-a-pairing-mode) with separate remote permissions |
| Give someone access | Playback and export are separate. Custom roles may start with rights selected. | [New role defaults and groups](INSTALLATION.md#camera-permissions-and-default-credentials). Check older grants before expanding them. |
| Automate recording | Motion and continuous modes. Selecting motion can replace a people-only rule. | [Additional policies](API.md#recording-mode-compatibility) and [preset recall](HOME-ASSISTANT.md) |

Use the [published guides](https://github.com/akea-dev/akealens/tree/v1.0.0/docs) for a pinned release, or [try RC1 on separate data](INSTALLATION.md#try-110-in-isolation). Keep the matching Home Assistant component with its recorder.
