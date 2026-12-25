# HLS fallback validation

See [Current live paths and measurements](LIVE-STREAMING.md) for the shared gateway architecture. Earlier direct-camera measurements below describe the previous implementation.

## Reproduce on a disposable Linux host

Install the normal test requirements, FFmpeg, openssl and the system Python
GStreamer RTSP fixture dependencies used by `tests/rtsp/run.py`. Run from the
repository root with no production configuration mounted.

```sh
export GO2RTC=/usr/local/bin/go2rtc
python tests/benchmark_hls.py --viewers 10 --seconds 70 --profile SD
python tests/benchmark_hls.py --viewers 10 --seconds 70 --profile HD
python tests/benchmark_hls.py --cameras 2 --viewers 10 --seconds 70 --faults
python tests/benchmark_hls.py --viewers 20 --seconds 22 --faults
```

The fixture uses a temporary database, a separate authenticated session per
viewer, a loopback HTTPS server with a disposable certificate and a synthetic
RTSP source. Each client starts the camera, polls playlists and downloads all new
segments. It checks sequence continuity, producer identity, private access after
revocation and a sample decode. An additional camera above the configured limit receives HTTP 409. The optional fault run abandons one delayed duplicate read, checks a missing
segment, stops the disposable producer and verifies a fresh generation.

## Short WSL observations before multi-camera support

| Clients | Source | Duration | HLS producers | RTSP sockets at sample | Segment GET p95 |
|---:|---|---:|---:|---:|---:|
| 1 | SD | 16 s | 1 | 1 | 16.6 ms |
| 5 | SD | 16 s | 1 | 1 | 22.4 ms |
| 10 | SD | 21 s | 1 | 1 | 27.8 ms |
| 10 | HD | 21 s | 1 | 1 | 28.4 ms |
| 20 | SD with faults | 23 s | 1 | 1 | 29.8 ms |

SD and HD here identify camera paths. The test images are small moving patterns
at 320×180 and 640×360 respectively. Both ten-client profile runs used 0.48 s
FFmpeg CPU time and about 53 MiB FFmpeg RSS each. Segment GET timing excludes
playlist polling, capture, decoding and player buffering.

On a separate short ten-client SD comparison, caching camera grants reduced
SELECTs from 2,500 to 1,110 over 20.8 s. Python CPU time including test clients
was 3.20 vs 3.17 s. No meaningful CPU saving is established. Login authentication
still runs on every request. Positive grants expire within 60 seconds or at
session expiry. The application clears the bounded cache on media revocation.

Two independent SD fixture processes also served ten clients each for 70 s,
with one FFmpeg process and one RTSP socket each. A concurrent independent
`python tests/rtsp/run.py normal --diagnostics` run had one launch, 12 segments,
180 selected and 180 output samples and no reported gap. This does not exercise
two cameras within the same application or a physical camera connection limit.

## Two cameras in a single instance (#188)

In WSL, 20 HTTPS sessions across two SD cameras ran for 70.7 seconds. Each
client received 68–69 consecutive segments. Segment GET p95 was 22.2 ms.
Each camera had one FFmpeg process (~53 MiB RSS, 1.44 and 1.38 CPU seconds)
and one established RTSP connection. The third camera received 409. After
stopping the first producer and replacing it, its old playlist expired and
the second camera stayed accessible, including after access to the first
camera was revoked. A separate concurrent synthetic recorder run produced
12 segments in one launch with 180 selected and 180 output samples and no
reported gap. These are short synthetic runs on the same host.

## Remaining acceptance work

Use a separate Pi 4 with representative main and substream bitrates, production-like
Waitress and HTTPS proxy settings, real hls.js and Safari players. Compare a
recorder-only baseline with 1/5/10 viewers for 30 minutes each and a two-hour
ten-viewer soak. Track CPU, temperature, memory, disk writes, tmpfs, egress,
queueing, slow clients, source outages, synchronized WebRTC retries, first
picture, end-to-end latency and recorder continuity against a numbered source.
The loopback harness uses Werkzeug and requests, so it cannot establish Pi
capacity, real browser playback performance or headroom for a particular camera count.
