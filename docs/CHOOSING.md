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

The [29 December field check](https://github.com/akea-dev/akealens/issues/52#issuecomment-8185141006) used the [1.0.0 release revision](https://github.com/akea-dev/akealens/tree/v1.0.0), two separate 4 GB Raspberry Pi 4 hosts and USB storage. The comparison covered **102 minutes**. These are application CPU medians across all cores. Peaks and whole-host load can be higher.

| Recorder | Workload | Median CPU | What was checked |
| --- | --- | ---: | --- |
| First Pi | C200 and C210 on motion, native A-law audio in MOV | 2.41% | All four reported C200 motion windows had readable video. The C210 reported no motion. |
| Second Pi | The C210 recorded continuously, MP4 with AAC conversion | 4.40% | 51 continuous files overlapped the measurement window. |

This was a short, quiet run. The two workloads used different settings. The results do not establish long-term reliability, peak load or gap-free footage. See the [field notes](https://github.com/akea-dev/akealens/issues/52#issuecomment-8185141006) for timing uncertainty, restarts and outstanding checks.

Before buying another camera, run [Camera capacity](CAPACITY.md) with your usual workloads. Check a real recording afterwards. A benchmark cannot reproduce every Wi-Fi problem or busy night.

## Which version am I using?

These guides cover **1.0.0 Stable**, build `26Q4.1`. The [published release](https://github.com/akea-dev/akealens/releases/tag/v1.0.0) identifies the image and source. For a local build, record the Git commit as well as the footer version.

On Stable, use **Events** to review clips and the directional controls to pan or tilt a supported camera. Named views, automated Home return, the combined Activity list and Managed Site administration belong to the [1.1.0 development branch](https://github.com/akea-dev/akealens/tree/develop). A Stable installation does not gain those controls by downloading a new Compose file.
