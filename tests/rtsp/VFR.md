# Variable frame rate and RTSP timing lab

Use a disposable Linux test environment with the regular test dependencies, FFmpeg (libx264), ffprobe and writable /dev/shm. No external camera or credentials are used. Run from the repository root with RECORDER_SOURCE_CLOCK unset.

```sh
export DATA_DIR="$(mktemp -d)"
python -m unittest discover -s tests -p test_vfr.py
python tests/rtsp/vfr.py
python tests/rtsp/vfr.py incident
python tests/rtsp/vfr.py matrix
python tests/rtsp/vfr.py pair
python tests/rtsp/vfr_workers.py
```

The dedicated GitHub workflow runs incident and worker tests on lab changes or manual dispatch. Only the first command belongs to normal test discovery. The remaining runs require real time, several local CPU cores and transient loopback sockets. Do not run them on a working recorder.

## What is being measured

* The deterministic test supplies explicit 90 kHz PTS and passthrough output. The 150 s reference alternates 40 and 60 ms at 30, 60, 90 and 120 s. Check 3,250 archived packet times against that reference. Exercise the spool, archive join, timeline groups, ONVIF notification parsing, expected windows, person-only control and admin alert projection. This fixture deliberately supplies the whole event to assembly. The worker test covers automatic splitting.
* The live fixture encodes one ordered H.264 sequence, then supplies its own RTP timestamps and TCP pacing. The raw input rate only sets encoder signalling. Each access unit has one independent scheduled timestamp. The server is a minimal single-client video-only test double. No audio, RTCP synchronisation, Wi-Fi, camera firmware, B-frames or hardware filtering. A moving patch, abrupt brightness changes, synthetic noise, grayscale and changing GOP duration model the transition. The reverse case returns to bright, faster video. Each mode uses its own recorder process.
* JSON rows report generated access units, completed socket writes, FFmpeg demux observations from debug_ts (version-dependent), MP4 samples, decoded frames from ffprobe and ordered compressed VCL slice equality against intended transmission. Socket writes do not prove receipt. A simulated loss skips access units before packetisation. Corruption intentionally damages a slice. The delay mode queues all frames until release. send_gap uses monotonic time, longest is the longest MP4 video sample, media sums file durations and join_gap compares CSV starts to measured ends. Debug output is temporary and test-only.
* The incident run compares four closely spaced frames followed by a 2.048 s source interval with queued delivery producing the same send gap. The matrix varies the hold or omission from 100 ms to 30 s. The long cases are observational because a transport timeout can terminate FFmpeg. The pair run starts three concurrent streams. The separate worker run shares an actual budget, receiver, indexing worker and audit, keeps motion active across a 120 s rotation and advances only audit time after shutdown.
* Wall-clock cuts and scheduler jitter vary by run. Matrix and incident runs measure segments, not final archive coverage. Use the regular audio-equipped tests/rtsp/timing.py as a complementary case.

## Characterisation on FFmpeg 6.1.1

On the deterministic reference, every picture survived but twelve 20 ms differences between measured ends and the next start made 13 timeline groups. The final packet was 240 ms early. The test checks intra-segment timing, explains the accumulated shift using the measured boundaries and bounds each residual. Zero drift is also accepted. The separate delay and omission controls both yielded a continuous MP4 interval with a long sample, despite differing by 50 pictures.

With reception timestamps, a queued burst and sparse input both produced a 2.048 s sample. With RTP timestamps, queued delivery kept short samples, but a simulated timestamp reset reduced the summed duration of a 16 s source to about 8 s. These findings are reasons to validate each clock independently. They do not establish the cause of a real camera incident.
