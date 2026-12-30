# Live streaming

[All guides](README.md) · [Camera and browser ports](INSTALLATION.md#camera-connectivity) · [Remote access](../TURN-SETUP.md) · [Troubleshooting](TROUBLESHOOTING.md)

Open **Live & Archive**, select a camera and start live video. Choose **HD** to see more detail or **SD** if the picture stalls on a slow connection. This only changes your view. The recorder keeps using the stream selected under **Cameras**.

| What you see | What it means | What to try |
| --- | --- | --- |
| WebRTC | Low-latency live video. Incoming sound depends on the camera and browser. | Unmute the player. Use **Talk** separately to send your voice. |
| HLS fallback | The browser can keep showing video with a longer delay while WebRTC retries. | Wait for WebRTC if you need the microphone. Selecting HLS explicitly stops those retries. |
| Picture but no sound | The browser may have blocked automatic audio playback. | Use the sound control. Compare with a saved clip to check whether the camera sends audio. |
| Video works but an event is missing | Live viewing and [event recording](RECORDING.md) have different requirements. | Check the recording policy and [camera notifications](INSTALLATION.md#camera-connectivity). |

These instructions cover the 1.1.0 development player. See [1.0.0 live streaming](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/LIVE-STREAMING.md) for the published build. Learn how to [save a view and return Home](PTZ.md).

## Speak through the camera

1. As administrator, check **Cameras → Camera features → Talkback**. Assign the TP-Link account password for this camera under **Connection**. Its local RTSP/ONVIF account alone cannot open the talkback channel. Grant the viewer live video and talkback under **Security → Roles**.
2. Use the Akealens web interface over HTTPS. Wait for WebRTC, select **Talk** and allow microphone access in the browser. Ask someone at the camera to confirm the sound. Neither a saved password nor outgoing packets prove that the speaker works.
3. After a network change or a switch to HLS, wait for WebRTC and select **Talk** again. Akealens keeps the microphone off until you restart it. If the connection stays on HLS, check [LAN access](INSTALLATION.md#camera-connectivity) or the [remote relay](../TURN-SETUP.md#troubleshooting).

## Other viewers

[Home Assistant](HOME-ASSISTANT.md) uses its camera WebSocket API for signaling. Media flows from the Akealens gateway to the browser. The configured recorder profile must already be publishing. The HA viewer cannot select a different camera stream or initiate a direct camera connection. Its JPEG preview uses the same recorder feed. PTZ requires a separate grant.

[Federation](FEDERATION.md) uses one upstream per active remote camera and profile. The controller negotiates with the edge over HTTPS and sends private UDP checks to the configured edge address on port 8555. The browser uses the controller as usual. The edge keeps recording when viewers leave or the controller becomes unreachable.

## Ending a session

Signing out, revoking a device session, changing a password or reaching a session expiry cuts off WebRTC access, including talkback. The supervisor checks expiry every second. Akealens tracks sessions that successfully negotiated a camera stream since go2rtc started. Closing a tab does not clear that entry. When a tracked session loses access, the shared gateway restarts to close its peers. Other viewers may briefly reconnect. The recorder runs independently.

## Streaming and recording

[![Recording, shared live sources, direct emergency HLS and browser delivery over LAN or WAN](diagrams/streaming-recording.svg)](diagrams/streaming-recording.svg)

[Open full size](diagrams/streaming-recording.svg) · [Editable draw.io file](diagrams/streaming-recording.drawio) · [Camera connections and ports](INSTALLATION.md#camera-connectivity) · [Remote access](../TURN-SETUP.md)

Arrows show media flow. **R** is the recording profile and **A** is the other camera profile. The table shows where live video comes from when the recorder publishes a usable copy.

| Live route | R = stream1 (HD) | R = stream2 (SD) |
| --- | --- | --- |
| WebRTC or shared HLS in HD | Recorder copy via go2rtc | Camera stream1 via go2rtc |
| WebRTC or shared HLS in SD | Camera stream2 via go2rtc | Recorder copy via go2rtc |
| Emergency HLS | FFmpeg reads stream2 directly | FFmpeg reads stream1 directly |

If the matching feed is absent or reports a writer error, [source selection](../source/akealens/live_source.py) can use the camera directly through go2rtc. [Emergency HLS](../source/akealens/live.py) bypasses go2rtc entirely. Sources can overlap during recovery, so the table does not set a maximum connection count.

Signalling remains authenticated through the web app. The private go2rtc API and RTSP listener bind to loopback. The shared feed uses the existing live media paths. The browser still needs access to the LAN gateway or a configured TURN relay for remote WebRTC. Check the active path in live view. Browser statistics can omit the relay protocol.

## Live settings

Use **Settings → Advanced settings** to select **HLS stream profile** (HD by default) and **Maximum concurrent HLS cameras** (1–8). A lower limit keeps current viewers connected. It can delay a new camera until an idle slot closes. These settings leave recording quality and WebRTC selection independent. At high bitrates watch available RAM and allow outgoing bandwidth for each viewer. See the HLS [measurements and limitations](HLS-VALIDATION.md).

### Checking TURN use

- **Settings → Integrations → Remote Access & TURN** shows whether TURN is configured and enabled. **Effective settings** distinguishes a saved preference from current service availability. TURN cannot issue new credentials if WebRTC was disabled at startup or is now switched off. When the two WebRTC values differ, review the pending restart even after resetting the preference to its default. These views only read existing observations. A last media timestamp requires an actual WebRTC consumer on the corresponding stream, its selected relay matching an offered endpoint on the configured TURN server, and a positive media byte count. Issuing credentials, gathering ICE candidates and playing a direct LAN stream do not establish use. This is evidence of transmission, not playback or uninterrupted availability.
- Akealens samples the private local gateway once three seconds after a remote video answer, at most once per five seconds or thirty seconds after a positive observation. Short sessions, slow setup and unavailable counters can leave the status unknown. The server keeps only a UTC timestamp after sampling, marks it historical after five minutes and clears it on restart or a TURN configuration change. A newer failed diagnostic is shown separately. Opening the settings does not start a probe. Run the explicit diagnostics when needed.

## Playback and recovery

- Replacing a recorder feed or recording profile during WebRTC setup can make a pending answer stale. Akealens rechecks the session, camera and permissions. When access is still valid it withholds the stale answer and returns HTTP 409. Automatic recovery can try again while an existing HLS picture keeps playing. A new viewer can start HLS during recovery. The gateway keeps tracking expiry for upstream peers. Actual revocation still closes the shared gateway as described above.
- If gateway registration times out, Akealens first looks for a current shared playlist for the requested profile or SD. It must match the camera endpoint, credentials and gateway process and contain at least two segments. An absent or stale playlist can still trigger direct fallback. Once WebRTC takes over, a delayed HLS timer, player callback or failed play request cannot restart the abandoned stream.
- On a shared hostname the authenticated HTTPS ingress determines whether to use direct ICE or TURN. A network hint alone cannot authorize a direct offer. If a TURN credential request reaches the LAN after a remote access check, the server returns 403. The player checks the path once more and switches to direct ICE only when that request confirms LAN access. Other denials stop the attempt. On a confirmed move to the LAN the first recovery probe behind HLS can run after one second, subject to server retry limits. Later failed probes use the usual LAN interval. The player creates a fresh peer with the new ICE configuration because each go2rtc exchange uses a single offer and answer.
- HD and SD select WebRTC. Choosing HLS explicitly skips WebRTC probes. All HLS playback is receive-only. Talk requires a fresh user action on WebRTC and stops on loss, fallback or backgrounding. After a network change, wait for the WebRTC label and active microphone button. The first frame can appear before the player confirms that decoding is progressing. PTZ remains independent.
- Start with the configured HLS preference (HD by default). Each new normal HLS viewer joins its profile's single producer. WebRTC and HLS consume the same registered camera source. A camera may also have an on-demand Opus audio conversion for WebRTC. HLS uses the existing mono AAC conversion. H.264 is copied by default. If a camera is incompatible with stream copy, disabling **HLS without video re-encoding** increases CPU use for HLS.
- A stalled HD player retries in SD. A WAN connection failure alone does not select emergency mode. If a shared FFmpeg producer dies or its playlist stops advancing, its profile cools down for 30 seconds. If both requested and SD paths have failed or gateway registration is unavailable, emergency HLS copies the opposite stream directly (HD recording → SD, SD recording → HD). It still requires a working camera, FFmpeg, app and HTTPS path. A single stalled client cannot evict other viewers. An otherwise healthy SD producer remains preferred over opening direct camera connections.
- The foreground watchdog samples once per second. It observes presented frames where supported, with playback quality or media time as fallbacks. A 9.5 second rendering stall triggers recovery. For a stable peer with fresh stats, nine seconds without new inbound packets plus 7.5 seconds without a rendered frame also triggers recovery. A buffered picture can delay detection after packet loss. A black scene with advancing frames is valid. Pause, autoplay blocking, backgrounding and suspended clocks should not trigger recovery.
- WebRTC gets 10 seconds on LAN or 12 on WAN initially. The complete attempt bounds all stages. A recovery peer has 32 seconds while HLS remains visible. A decoded-frame delta gates the switch when supported. The server limits signalling to two slots, one second of access-lock waiting and an eight-second upstream SDP timeout. A browser abort cannot forcibly remove an upstream peer. The gateway and TURN server expire abandoned state. Global termination remains reserved for existing access revocation and service lifecycle operations.
- HLS retries have exponential delay from one to 30 seconds plus jitter. Remote RTC probes back off from 30 seconds to five minutes with jitter and at least ten minutes on observed TURN 486. LAN probes normally wait one minute. Emergency HLS checks shared availability after 40–45 seconds with a short muted test player. It switches after video progresses. A new player can briefly buffer. A downgraded shared SD player stays SD until WebRTC recovers or the user reselects. Explicit stop, archive and access denial end automatic recovery.
- Admission counts cameras (default eight), with at most two shared FFmpeg slots per camera and one independent emergency slot. Up to three producers per camera can overlap. Idle cleanup normally takes 35–38 seconds. The existing 8 MiB free-space guard is a snapshot, not a future reservation. The 64 MiB tmpfs and actual bitrate may constrain small systems well before the configured ceiling. Start small and monitor RAM, egress and recording.

## Recorder copy and fallback

The first FFmpeg output writes recording segments. A second output copies encoded video and audio over RTSP/TCP to the existing loopback listener. There is no UDP-to-RTSP FFmpeg bridge and no second AAC encoder in the recorder. The live output accepts initial audio packets even without keyframe flags and limits interleaving to 100 ms at both muxing stages. A 128-packet FIFO sheds live packets under pressure, retries after failure and resumes at a keyframe. A null tee slave isolates writer failures.

The gateway declares 128 empty private publish targets at startup. Each camera endpoint and profile keeps its own target for the process lifetime, including recorder restarts. Unused targets create no network traffic. If all targets have been assigned, new sources use direct on-demand access. Browser requests still use authenticated camera names. On registration, wait briefly for a video publisher before negotiating, up to 2.5 s plus the last local API request. An already active source needs only a local readiness check. The browser must still negotiate ICE and wait for a decodable keyframe. The existing on-demand audio-only Opus conversion remains available for incompatible browser codecs.

The optional report identifies profile and generation. Queue, connection and writer counters count observed log messages. A local publication retry does not imply camera failure. Native Tapo talk is separate. Emergency HD may exceed a weak connection’s capacity.

## Diagnostics

During a five-minute administrator report, repeat the same camera and quality on normal and private mobile Chrome without clearing browser state. Record UTC, selected transport, decoded frames, HTTP result and gateway wait/work times. Activate talk explicitly for more than five seconds to compare successive outbound counters. Confirm the speaker independently. A stalled browser negotiation after permission is cancelled after 32 seconds. Only the play button or an explicit user action can restore sound when the browser blocks autoplay.

In 1.1.0 enable **My profile → Advanced diagnostics** and save. In 1.0.0 look under **Diagnostics → Diagnostic settings**. This personal administrator setting starts off. It makes connection history (up to 16 entries per tab), console traces and report controls available on the next page load. Switching it off clears the current tab's history and tells other open players in the same browser to discard active reports. The server also rejects report requests while disabled. Enabling the setting starts no capture. These tools collect troubleshooting evidence. The normal health snapshot, warnings, recording integrity, current transport, stall detection, WebRTC retries and HLS fallback stay available. Recorder incident collection and ping history retain their own installation-wide switches.

Admins can start a five-minute report in Live View and download JSON before leaving the page. The tab keeps up to 360 entries. When full, it discards repeated media, RTP, talk and server samples first, initially retaining samples across five-second windows. Startup, transport changes, disconnects and errors take priority. If these alone exceed the limit, the opening entries and the most recent events survive. Camera numbers are per-report pseudonyms. No recordings, SDP, network addresses, credentials or raw error strings are exported. Browser evidence includes the selected path, ICE, per-interval inbound counters, rendered progress and monotonic durations. RTT and jitter are seconds. Missing statistics are unknown. Server snapshots contain app-wide signalling counters and last timings plus this camera's HLS slots. They do not count actual TURN allocations or active WebRTC peers. A 429 is admission pressure, a reported 486 is a TURN capacity signal, and an unanswered offer alone cannot diagnose a mobile operator.

In the JSON file, `coverage.durationMs` is the elapsed capture time at stop or download. `observed` counts entries before trimming. `omittedSamples` and `omittedEvents` count discarded periodic samples and other entries respectively. Gaps in `sequence` locate omissions. Compare `elapsedMs` to see the time between retained entries. A missing sample gives no evidence of packet loss. Each retained delta still describes its original sampling interval.

## Reproduction and evidence

For [#98](https://github.com/akea-dev/akealens/issues/98), run the default desktop `python tests/test_browser_mock.py`. It accelerates the LAN probe interval, keeps the real 12-second HLS deadline and checks the recovered peers after 15.5 seconds. The mock exercises a stalled manifest, a rejected play request and late player callbacks alongside an unaffected viewer. Run `PYTHONPATH=source:tests python -m unittest test_media_downloads test_live_video_copy test_gateway` for concurrent offers, source changes at registration and answer delivery, expiry, revocation, and shared versus direct HLS.

An additional isolated Linux run used two signed-in Chromium viewers, go2rtc 1.11.0, synthetic H.264/PCMA RTSP at 15 fps (640×360 recording and 320×180 viewing), and FFmpeg stream copy to MOV. The test rotated the feed registration twice, held the HLS manifest in a test player and accelerated LAN probes. WebRTC returned 409, 409, then 200. Over the next 15.5 seconds the two peers decoded 231 and 226 more frames. Ten failed HD registrations reused the advancing SD playlist. Two RTSP connections remained, including recording. The 24.54-second recording decoded with a maximum video DTS interval of 72 ms. This test simulated the source changes and timeout. It did not measure phone handover or physical talkback.

An isolated two-viewer handover check at `c19cf9c` used the same synthetic profiles, Chromium 160 at 375 × 800, a second desktop viewer, go2rtc 1.11.0, coturn 4.19.2 and a PCMA test receiver. The test switched trusted ingress metadata and immediately requested a timeline refresh. ICE statistics verified direct and relay paths. The following times exclude the wait for a scheduled poll.

| Transition | First presented frame | Talk enabled | First 10 PCMA packets after a new tap |
| --- | ---: | ---: | ---: |
| Direct to TURN/UDP | 1,076 ms | 1,200 ms | 1,666 ms |
| TURN/UDP to direct | 619 ms | 788 ms | 1,655 ms |

Each new peer remained connected for another 15.5 seconds. The unchanged viewer decoded 562 additional frames during the run. Two camera RTSP connections remained, including the recorder. The 40.21-second MOV decoded through 604 video packets with a maximum DTS interval of 73 ms. This single run establishes initial packet delivery to a synthetic receiver. Phone mobility, mobile-network delay, sustained speaker output and audible speech still need field testing.

Earlier Chromium tests found an unreachable **Enable audio** control when the browser blocked audible autoplay. The [1.1.0 fix and regression check](https://github.com/akea-dev/akealens/issues/95#issuecomment-8204722426) verified pointer, touch and keyboard recovery with simulated media. [Later automatic transition tests](measurements/1.1.0-milestone-evidence.md#automatic-transitions) used controlled network changes without a page refresh.

The mobile Chromium fixture in [test_browser_mock.py](../tests/test_browser_mock.py) exercises both directions, the credential race, a failed first LAN attempt followed by HLS recovery, and denial of a recheck. Run with `TEST_TURN=1 TEST_LANG=en TEST_ROLE=user TEST_MOBILE=1 python tests/test_browser_mock.py`. The race reproduced a timeout at the direct connection assertion on b14c0bb. Media, credentials and network changes are simulated. Physical cellular and Wi-Fi transitions, including sleep and resume, still require [field validation](https://github.com/akea-dev/akealens/issues/52).

Use a disposable Linux test environment with the test venv, Chromium, FFmpeg, GStreamer RTSP fixture, iproute2, user namespaces and the pinned go2rtc binary. Never apply traffic shaping on the host. The lab wrapper creates a private network namespace with its own loopback and dummy interface.

```sh
export GO2RTC=/usr/local/bin/go2rtc
bash tests/live_lab.sh --netem
RTSP_TEST_AAC=1 bash tests/live_lab.sh
python tests/benchmark_hls.py --seconds 15 --cameras 2 --viewers 10 --profile HD --faults
WEBRTC_SMOKE=1 bash tests/image/turn_smoke.sh
```

Local WSL observations with synthetic 640×360 and 320×180 at 15 fps, go2rtc 1.10.0 and Chromium. These are individual runs.

| Check | Observation |
| --- | --- |
| Baseline fc4e157 | Independent copy recorder and WebRTC HD used two camera RTSP sockets. Joining HLS HD raised that to three. |
| Shared HD | The same workload stayed at two sockets. Adding shared SD raised it to three. Both PCMA and AAC fixtures delivered H.264 and AAC HLS. |
| Gateway termination | Direct SD delivered a two-segment playlist in about 2.5 s. Recorder stayed running. After closing live producers only the recorder socket remained. |
| Two cameras, ten authenticated viewers each | One camera socket and one HLS process each. In 15.9 s, segment GET p95 was 44.2 ms, FFmpeg RSS about 52 MiB per camera and combined window 380888 bytes. |
| Network impairment | UDP both directions on 8555. Configured 20/75/200 ms per leg, 0/25/75 ms jitter, 0/3/10% loss. Observed ICE RTT samples 41/148/353 ms. The two netem queues reported cumulative drops 0/0, 1/16 and 30/107. |
| Media-only interruption | With ICE still connected and downstream RTP suppressed the watchdog reported no RTP at 11.96 s from filter installation. Decoding resumed on restoration. This isolated check observes detection and recovery of the original peer. |
| Ingress | Docker coturn and browser direct → TURN/UDP → HLS → direct with advancing video and subsequent access revocation. Separate allocation tests exercised 486 and TLS 1.3 via Traefik SNI. |
| Rapid selection | 50 alternating profile admissions reused compatible producers. Mock browser profile changes retained only the latest peer. |

Pending field validation includes physical Pi 4 resource limits, long numbered recordings, real Tapo session limits, Safari and Android, end-to-end TURN/TLS selection, both 5G locations, extended quota expiry and full latency distributions across the outage, bandwidth and handoff matrix. The tests do not establish a specific carrier fault or a universal recovery time.

## December 24 historical UDP bridge measurements for #213

Linux x86-64 under WSL, synthetic RTSP, go2rtc 1.10.0, Chromium and FFmpeg. Run `bash tests/live_lab.sh --copy` with `GO2RTC` set to the binary. Repeat with `--sd`, `--netem` and `RTSP_TEST_AAC=1`. Each run uses an isolated network namespace. The network test shapes the isolated WebRTC path only.

| Measurement | Observed result |
| --- | --- |
| Original HD recorder with HD WebRTC then HD and SD HLS | 2, 2 and 3 camera RTSP connections. First frames after 1.30 s in one run. |
| Copy with HD or SD recording | 1 connection with same-profile WebRTC and HLS, 2 with the other profile. 50 alternating HLS starts reused both tokens. |
| First frames and playlist | Approx. 4.6–6.3 s for WebRTC. Same-profile HLS with warm WebRTC took 2.85–3.66 s for two entries. These are individual observations. |
| Warm second viewer with `--copy --cycles` | 50 Chromium reloads, offers and closes with the first viewer connected. Frames in 1.003 s median and 1.023 s p95 including a fixed 600 ms gather wait. One upstream RTSP connection at each ten-cycle sample. Consumer count returned to baseline. |
| Gateway termination | 2 connections with opposite-profile emergency HLS, back to 1 after cleanup. Both profiles produced H.264 with AAC. |
| Independent muxer faults | Identical numbered input produced byte-identical MP4 segments with no reader, a failed FIFO sink and a saturated one-packet test queue. |
| Full worker with copy enabled | Normal and rotated runs each launched once, with 1 and 3 clips respectively and no measured gap. An intentional camera interruption produced two launches and a visible 8.454 s gap. |

The previous UDP bridge design added audio and loopback work even when idle. Cold startup, long-run resource ceilings and intermittent camera behavior need Pi measurements before rollout. The lab does not establish real WAN talk, mobile Chrome profile isolation, seamless source migration for already-connected peers or a hard upper bound on transient connections during faults.

### Comparing mobile reports

Start Live Streaming Diagnostics before starting another live attempt. Keep the same camera, account, requested quality and network. Record normal, private and clean sessions separately without erasing site data. The first event marks report activation. Camera numbers are aliases within a report. Compare UTC times, run, rtcAttempt and talkId. Check the number of relays and last numeric ICE error at cancellation, then signalling, selected pair, media deltas and cleanup. For talk, confirm actual sound at the camera independently.

A single TURN URL may still have outstanding gathering work after a relay appears. The same 500 ms grace for additional candidates now applies to one or multiple URLs. The outbound offer still requires a relay for remote access. A cancellation with gathering in progress alone cannot tell whether a candidate existed.

## Direct RTSP validation on Pi 4 and Chromium

An isolated ARM64 container used the bundled 1080p20 H.264/AAC fixture through a separate synthetic RTSP server. No network except loopback, no host data mounts, read-only root, temporary recording space, 0.65 CPU and 256 MiB limits. Both runs used the same recorder input and measured the whole test container including the synthetic source. CPU percentages refer to one core. Memory includes tmpfs. These short windows are indicative, not sustained-load estimates.

| Measurement | UDP bridge | RTSP push |
| --- | ---: | ---: |
| First fragmented MP4 media block from an active recorder | 6.983 s | 1.126 s |
| No viewer, 6 s | 22.31% | 18.51% |
| One viewer, about 7 s | 41.84% | 17.59% |
| Container memory at end of viewer sample | 95.2 MiB | 66.8 MiB |

The recorder publishes only when its primary video comes from encoded input packets. An encoder-backed fixture with raw input bypasses publication because FFmpeg 7 can fail inside RTP before the optional H.264 filter rejects raw frames. A repeat Pi run with the guard measured 0.835 s to first media, 13.82% idle, 16.99% with viewer and 65.5 MiB.

Both audio and video counters advanced. During a six-second suspension of the isolated gateway the direct recorder produced three additional files. After gateway termination and restart the same recorder published again. Spot checks found H.264 and AAC in the recordings.

Browser checks are separate. Run `bash tests/live_lab.sh --copy --cycles --browser-ice` in the isolated Linux lab and repeat with `RTSP_TEST_AAC=1` and `--sd`. This uses ICE completion polling in place of the older fixed 600 ms test delay. On local Chromium with an active publisher, HD/PCMA and SD/AAC reached advancing video in 0.79 and 1.04 s respectively. A simultaneous cold recorder start also incurs camera probing and publication time. Browser startup across real 5G and the physical camera GOP remain unmeasured.
