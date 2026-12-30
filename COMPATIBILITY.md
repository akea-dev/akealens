# Tapo camera compatibility

Check the hardware revision and firmware in the Tapo app. Even cameras with the same model name can behave differently. For a first test, use a local camera account, try live video and [play back a motion event](docs/INSTALLATION.md#3-start-and-record-an-event).

Use the [1.0.0 compatibility table](https://github.com/akea-dev/akealens/blob/v1.0.0/COMPATIBILITY.md) for the published release. The [development checks](#development-checks) below separate newer controls from the original recording tests.

| Camera | Status | Scope |
| --- | --- | --- |
| C200 v5.0, C210 v3.0 | **Verified** | [Project tests](#project-tests) on physical cameras. Each result applies to the listed feature and setup. |
| C320WS, C246D wide-angle lens | **Expected to work** | [Manufacturer specifications](#manufacturer-specifications) match the basic video requirements. No project test yet. |
| C410, C420, C425 | **Unsupported** | These battery cameras lack the RTSP stream required by the recorder. [TP-Link protocol FAQ](https://www.tp-link.com/us/support/faq/4465/) |
| C246D telephoto lens | **Unsupported** | Its stream numbers are outside the [available profiles](#manufacturer-specifications). |

An unlisted model is unknown. One failed setup can identify a problem without ruling out the model. [Report even one feature](https://github.com/akea-dev/akealens/issues/new?template=camera_compatibility.yml).

## Project tests

Two Raspberry Pi 4 recorders running 64-bit Linux used [Akealens 1.0.0 RC1](https://github.com/akea-dev/akealens/releases/tag/v1.0.0-rc.1), build `26Q4.1-rc.1`, on one LAN. The following results combine two short field checks.

| Feature | C200 v5.0 | C210 v3.0 |
| --- | --- | --- |
| Firmware | 1.5.7 Build 260918 Rel.63858n | 1.4.1 Build 261028 Rel.60365n |
| HD / SD in WebRTC | Working in Chrome | Working in Chrome through Federation |
| Shared HD HLS | Working | Working through Federation |
| Emergency HLS on the other profile | Untested in these checks | Untested in these checks |
| Continuous recording | Working at 1920 × 1080 | Working at 2304 × 1296 |
| Motion events and event recording | Working, H.264 MOV | Working, H.264 MOV |
| Person events and People only | Untested | Untested |
| Recorded audio | Working, G.711 A-law in MOV | Working, G.711 A-law in MOV and converted AAC in MP4 |
| Talkback | Limited, silent packets sent | Limited, silent packets sent |
| PTZ movement | Untested | Working, two steps and position readback through Federation |
| PTZ presets | N/A in RC1 | N/A in RC1 |
| Camera setting changes | Untested in these checks | Untested in these checks |

**Working** means the stated check succeeded. **Limited** marks a partial result. **Failed** records an unsuccessful attempt. **Untested** leaves the result open. **N/A** means the feature does not apply to that setup.

- **28 December 2026.** The [deployed RC1 checks](https://github.com/akea-dev/akealens/issues/52#issuecomment-8159159880) covered continuous clips, HD and SD, remote HLS, return audio packets and remote pan and tilt. The return stream was silent. Speaker output still needs an audible test. RC1 offers [directional movement](source/akealens/ptz.py), with [presets requested separately](https://github.com/akea-dev/akealens/issues/84).
- **29 December 2026.** ONVIF identified the revisions and firmware above. FFprobe found H.264 and G.711 A-law in motion MOV files from both cameras at the listed resolutions. A second recorder simultaneously saved C210 continuous video with AAC in MP4. The [RC1 comparison](https://github.com/akea-dev/akealens/issues/52#issuecomment-8177047732) also verified H.264 and AAC in two shared HLS segments per camera. These samples establish the stream formats. See [field validation](https://github.com/akea-dev/akealens/issues/52) for ongoing coverage checks.

In a separate C200 test with unspecified firmware, motion sensitivity read back as 80 after requests for 90 or 100. Verify the saved value on your own camera. For C210, check separate motion episodes and person notifications independently. See the [physical test procedure](docs/VALIDATION.md#physical-raspberry-pi-and-camera-acceptance) and [motion policy checks](docs/VALIDATION.md#motion-policy-on-tapo-c200-and-c210).

## Development checks

The following trials apply to the C200 v5.0 and C210 v3.0 on the firmware revisions listed above. They cover individual 1.1.0 development changes. Recheck your installation after a camera firmware update.

| Function | What the evidence supports |
| --- | --- |
| PTZ movement | [Direction and hold checks](docs/measurements/ptz-171.md) compare ONVIF coordinates with image displacement on two mountings. [Current operation](docs/PTZ.md) includes owner-side model checks and limitations. |
| Native patrol | [Physical trials](docs/TAPO-DEVICE.md#physical-verification) exercised individual horizontal and vertical sweeps. The camera's patrol status could remain idle during a sweep. Akealens routes are separate. |
| Microphone and speaker | [On-device readback](docs/TAPO-DEVICE.md#additional-device-control-checks) confirmed a one-step level change and restoration on each camera. Audible talkback requires a listener. |
| Pet and vehicle detection | Both cameras rejected the tested direct and primary-channel reads. Positive control tests used simulated responses. A model name or a detection listed as an alarm source is insufficient. |
| Tracking and Home | A position readback alone cannot establish where the lens returns after following a subject. See [the tracking investigation](https://github.com/akea-dev/akealens/issues/84) and [physical procedure](docs/VALIDATION.md#ptz-and-native-settings). |

## Manufacturer specifications

TP-Link lists H.264, RTSP and ONVIF for the [C320WS](https://www.tp-link.com/us/home-networking/cloud-camera/tapo-c320ws/) and [C246D](https://www.tp-link.com/us/home-networking/cloud-camera/tapo-c246d/). Those specifications support a prediction for basic video only. Verify event delivery, audio, talkback and camera controls separately.

On dual-lens models, TP-Link assigns the wide-angle feed to `stream1` and `stream2` and the telephoto feed to `stream6` and `stream7`. Akealens accepts only the first pair. See [TP-Link's stream guide](https://www.tp-link.com/us/support/faq/2680/) and the [Akealens profile mapping](source/akealens/live_source.py). Check the exact model before choosing a battery camera.

## Community reports

No community results are included in this table yet. [Search existing reports](https://github.com/akea-dev/akealens/issues?q=is%3Aissue%20in%3Atitle%20%22Camera%20report%22) and add a comment if your model is already covered. Include any difference in firmware or setup. Otherwise, [open a camera compatibility report](https://github.com/akea-dev/akealens/issues/new?template=camera_compatibility.yml). A model and one result are enough.

> **Example with a fictional model**
>
> Tapo Cxxx, firmware unknown. HD video played in Chrome. I have not tried event recording.

Reports are public. Omit credentials, stream URLs, IP addresses, hostnames, serial numbers, identifiable recordings and raw diagnostic bundles. Follow the [security policy](SECURITY.md) for suspected vulnerabilities.

Maintainers check which feature was exercised and link the issue or comment here with the date, version and setup when available. Community observations stay separate from project tests. Keep conflicting results side by side, with separate entries for different hardware or firmware.
