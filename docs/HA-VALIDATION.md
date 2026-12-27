# Home Assistant live video on Raspberry Pi 4

## Physical camera experiment

One Pi 4 with a 4 GiB memory configuration ran Akealens and Home Assistant Container 2026.12.3. The camera recorded continuously in HD. Chrome ran on a separate LAN client. The HA test instance was accessed through a private SSH tunnel. The browser connected directly to the recorder gateway on UDP 8555 for video and audio. A second Pi handled a different camera for the Federation tests.

Each row covers one 30-second sample. CPU is a percentage of one core. Memory is the mean container working set in MiB, calculated as cgroup memory.current less inactive file pages. Traffic is the sum across non-loopback container interfaces in decimal kbit/s. A sample every half second counted established TCP connections to camera port 554. Totals include ongoing recording and background requests. Different process uptimes and the scene affect these short samples.

| Viewing mode | Akealens CPU | HA CPU | Akealens MiB | HA MiB | Akealens RX / TX | HA RX / TX | Camera RTSP connections |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Recording only | 9.65% | 0.11% | 122.4 | 308.6 | 1553 / 76 | 2 / 1 | 1 |
| HA JPEG preview | 26.83% | 0.25% | 123.7 | 308.8 | 1548 / 230 | 189 / 96 | 1 |
| HA WebRTC | 15.79% | 0.06% | 107.2 | 305.9 | 1566 / 1588 | 1 / 1 | 1 |
| HA WebRTC and Akealens HD | 19.82% | 0.32% | 114.9 | 305.5 | 1573 / 3142 | 2 / 1 | 1 |

- The prior HA MJPEG endpoint returned 13 JPEG frames in about 36 seconds. The first complete JPEG arrived after 2.065 seconds. This was measured locally on the HA host. Its browser delivery cost can vary with the route.
- Chrome received H.264 at 1920 × 1080 and PCMA through the actual HA camera WebSocket offer API. Chrome counted 505 frames in 30.95 seconds (16.32 fps) and 601 in 36.58 seconds (16.43 fps) with an additional viewer. The recording reported 1920 × 1080 at a nominal 50/3 fps. No fixed output frame rate, resizing or video transcoder was used.
- Time from creating the browser offer to nonzero video dimensions was 0.825 seconds and 2.128 seconds respectively. This measures startup, including keyframe wait. It does not measure sensor-to-display latency. Both streams reported zero lost RTP packets during these samples. Chrome's audio and video estimated playout timestamps differed by 130 ms and 107 ms in two isolated observations. These counters alone cannot establish lip sync.
- Browser audio and video share one peer connection. The physical test negotiated PCMA without a second camera stream and toggled browser mute. The separate player for Akealens also decoded HD frames and received audio. The HA server carried signaling only. The increase in outbound traffic reflects one full-rate stream per viewer.
- HA discovered the camera, accepted a labelled recording trigger and found the matching recording. Both horizontal HA PTZ commands completed. The exact camera angle was not measured. Camera, recorder and storage sensors remained healthy in the post-test sample. The last recorded integrity interruption was the planned container restart. No fresh physical motion or person event was independently confirmed during the measurement.

These are short development-image observations using the same recorder pipeline on the same host. They are not long-term thermal or reliability results. Repeat with the installed camera, day and night bitrates, actual browser route and the expected number of clients. Verify sync with a simultaneous visible and audible event where a human observer can compare both.

## Isolated checks

The tests under [tests/home_assistant](../tests/home_assistant) run HA Core, simulated service responses and a synthetic media source. Chromium opened the native HA camera dialog with H.264/PCMA at 640 × 360, decoded 30 frames over two seconds at 15 fps, and verified audio, mute, unmute, read-only access and grant revocation. The Akealens tests separately cover scoped tokens, missing recorder feeds, generation changes, motion policies, trigger overlap and playback authorization. See [setup and limitations](HOME-ASSISTANT.md).
