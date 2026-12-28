# Original camera audio on Raspberry Pi 4

Development build 26Q4.1-beta.15-dev, 28 December 2026. Related to [#51](https://github.com/akea-dev/akealens/issues/51) and [field validation](https://github.com/akea-dev/akealens/issues/52).

## Recording cost

Two Raspberry Pi 4 hosts, one existing Tapo H.264 and 8 kHz mono G.711 A-law stream per host. Read each recorder's private RTSP copy on loopback without opening another camera session. Each run used FFmpeg 7.1.6, TCP, receive timestamps, video copy, six-second fragmented segments in ephemeral memory and a 78 s target. Order was MOV, AAC, fast AAC, fast AAC, AAC, MOV. Both AAC runs used 16 kHz mono at 64 kbit/s target. Fast AAC adds `-aac_coder fast`. Native MOV copies both streams.

| Feed and mode | Mean CPU seconds | Mean CPU | After first 5 s | Mean RSS MiB | Host CPU |
| --- | ---: | ---: | ---: | ---: | ---: |
| A, MP4/AAC | 4.53 | 1.44% | 1.25% | 53.57 | 7.54% |
| A, MP4/fast AAC | 3.47 | 1.10% | 0.92% | 53.57 | 7.39% |
| A, MOV/PCMA | 1.63 | 0.52% | 0.31% | 51.63 | 7.75% |
| B, MP4/AAC | 8.85 | 2.81% | 2.63% | 53.31 | 12.85% |
| B, MP4/fast AAC | 5.89 | 1.87% | 1.68% | 53.70 | 10.00% |
| B, MOV/PCMA | 1.73 | 0.55% | 0.29% | 51.78 | 11.92% |

[Per-run counters](native-audio.csv) are sampled at about 250 ms. Process CPU uses the last sampled user and system ticks divided by elapsed time and four cores. 100% means all four cores. The warm estimate excludes the first five seconds. The final fraction of a sampling interval can be missed. Host CPU includes the running installation and overlapping verification work. Only the measured recording process supports the comparison of approximately 64% and 80% less CPU. Neither host-wide savings nor the cost of running the complete service can be inferred from these trials. Peak temperatures reached 61.8 °C. Both hosts reported zero throttling flags after the trials.

All 160 segments contained both tracks and had increasing decode timestamps within tracks. The largest observed track duration difference was 118 ms. Startup of the reused feed can produce a long interval after its first video packet in both formats, up to 2.759 s in this sample. These tests cannot establish gap-free capture at the camera. Output size and process characters written are recorded separately. Ephemeral files do not measure physical block writes. No additional camera network bandwidth was requested. Scenes varied and no network byte counts were collected. Earlier identical-input splits showed 56.9% more space on a small stream and 1.6% more on a larger stream. Measure the target camera before planning retention.

## Compatibility and recovery

- The private recorder test used real loopback feeds with the segment receiver, controller, motion queue, rotation, publication and timeline discovery. Motion notifications in this test were generated. Initial conversion failed on both feeds because irregular sample arrival produced non-monotonic AAC timestamps. The converter now reconciles these timestamps on the audio sample clock. A dedicated jitter regression retains strict error handling and compares ordered video packet hashes.
- After the fix, two 100 s continuous and two 55 s motion-mode runs produced eight published MOV clips at inspection, including two with generated motion. All eight decoded, had strictly increasing per-track DTS, were recognized by the day inventory, and converted to MP4 with every video packet hash unchanged. Converting the six roughly 30 s files took 1.12–1.88 s each. Both four-clip native exports and both mixed three-clip exports completed. This counts published clips only. Rotation can leave work for the next start and this comparison does not establish complete coverage.
- In isolated Windows profiles with a synthetic 24 s sample, Chrome and Edge 159 reported decoded audio bytes on MOV. Firefox 143 requested the compatible MP4 and reported an audio track. All three sought and played at 1.5× with output muted. These checks do not establish audible synchronization or mobile support.
- Synthetic RTSP tests covered a 7.729 s outage, motion rotation, reconnect and fallback. The outage was recorded as a gap. Across a PCMA to AAC change the recorder kept separate files. Offline tests compare ordered packet hashes and reject a playable truncated prefix on recovery. Run `PYTHONPATH=source:tests python -m unittest test_native_recorder test_native_archive` with FFmpeg and the project dependencies.
- Archive playback keeps HTTP byte ranges for seeking. The earlier WebRTC bridge required a new producer for each seek and did not support independent speed control. Server-side AAC conversion uses the faster encoder only on demand. The ordinary MP4 recording profile is unchanged. Live WebRTC and HLS remain separate.
- Physical mobile handover, Safari, talkback while recording native audio, an actual 24-hour day/night cycle, abrupt power loss and physical NAS failures remain field work. The field checklist tracks these separately.

## Beta 15 preference and fallback checks

These additional tests use synthetic inputs in WSL, separate from the Pi measurements above. With the system preference set to original audio, Chromium saved an explicit AAC exception and verified the inherited choice, setting help and fallback text in all eight languages at 375 CSS pixels. The loopback RTSP recorder selected MOV for PCMA and MP4 for AAC. A video-only source published and decoded one clip with a single recorder launch. Switching from PCMA to AAC during an induced disconnect between motion events produced one indexed, decodable clip in each format on two launches. The quiet interval containing the disconnect does not establish continuous coverage.

Run with the project dependencies, FFmpeg and the GStreamer RTSP test server available to system Python.

```sh
python tests/rtsp/run.py normal --native-audio
RTSP_TEST_AAC=1 python tests/rtsp/run.py normal --native-audio
RTSP_TEST_SILENT=1 python tests/rtsp/run.py normal --native-audio
RTSP_TEST_RECONNECT_AAC=1 python tests/rtsp/run.py between --native-audio
```
