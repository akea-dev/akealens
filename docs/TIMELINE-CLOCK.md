# Timeline timing and coverage

[Find a clip](ARCHIVE.md) · [Check recording evidence](TROUBLESHOOTING.md#recording-integrity) · [Source map](ARCHITECTURE.md)

For a visible gap, first check the selected day, archive time zone and available files. This guide explains how frame timing limits what the recorder can establish at a boundary.

## Interpreting evidence

A segment filename identifies a buffer file. FFmpeg opens the file on a whole-second naming grid, which can differ from the presentation time of its first frame. For example, a clip spanning 100.8–220.2 s has 119.4 s of video. Anchoring that video at 100 s puts the end at 219.4 s. A second clip named at 220 s then appears to start 0.6 s too late.

New recordings use the FFmpeg segment muxer's CSV entries on the existing progress pipe. Each entry supplies a start on the common input timeline before MP4 timestamp reset. The recorder tracks up to 4096 entries per camera and releases them when the corresponding source file is pruned. Moving a completed RAM segment to persistent storage retains its entry. The segment muxer still copies video, and no additional network connection or persistent per-segment log is needed.

- **receive** uses FFmpeg's reported epoch input start plus the relative segment timestamp. This measures reception time. Network delays can affect it.
- **rtp** retains the relative presentation clock. Absolute placement uses the local session launch as an estimate because relative RTP timing alone does not identify UTC capture time. Connection setup time and camera clock drift remain uncertain.
- **Estimated legacy placement** applies when a clip lacks a complete, ordered set of compatible observations. This includes old files, ambiguous filenames and recovery after loss of volatile timing. No historical sidecars are rewritten. A displayed legacy gap cannot by itself prove missing camera frames.

For the first part of an event, a segment just before the nominal pre-roll window can still contain requested frames. The recorder checks its receive times during protection and its video intervals during assembly. Keeping the complete segment can produce a longer lead-in than requested. The event journal can retain the preceding filename and its receive start so a restarted worker can repeat that check. This single observation cannot establish a measured clock for the entire clip. Rotations keep their existing file boundaries.

The existing version 1 sidecar retains its segment pairs. The optional clock field records the anchor source. Optional skips record MP4 time that passes inside a fragmented source hole, indexed by the following interval. A missing source file adds no playback time. The common mapping caps coverage at validated video duration. A measured join permits up to 1 ms for time-base conversion. Rotation alignment only applies to consecutive measured parts of the same episode. Playback still uses the original media offsets. Legacy filename rounding is handled separately. Previously stored integrity verdicts are not silently recalculated.

No index migration is needed. Existing files keep their metadata and duration entries. A changed sidecar invalidates its media proof when checked. Index publication rechecks file and sidecar identity. Unknown coverage stays unverified if validation fails.

## Uncertain frame timing at a join

The muxer start and the end of the preceding MP4 do not always agree. In a controlled 15 fps fixture, frame 90 arrived at 6.064 seconds. The first segment ended at 6.000 seconds both in the CSV and in the MP4. All 360 numbered frames survived concatenation in order. The earlier 1 ms comparison counted 64 ms as missing even though this fixture lost no frames. Agreement between the CSV end and MP4 duration alone therefore cannot prove a loss. This reproduction does not establish what happened in any individual field recording.

The recorder keeps the original segment positions. New sidecars can also contain the following evidence.

- `uncertain_joins` lists indices of intervals whose preceding boundary is inconclusive. These do not add video to the timeline. Confirmed gaps remain in `gaps`.
- `head_clock` and `tail_clock` summarize the first and last eligible source segments. Each contains a random per-process identifier, segment sequence number, muxer edge time, average interior sample period and edge sample duration. These allow consecutive parts of one episode to be checked in either scan order.
- In an extended diagnostic snapshot, a `join` event records the next start, residual against the preceding MP4, residual against the muxer end, cadence and edge sample pairs, and whether the join was inconclusive.

Only adjacent CSV entries in the same recorder run are candidates. Both sides need sufficient video samples with comparable cadence. Fragment holes, reordered timestamps, interrupted clips, removed segments and restarts are excluded. A deficit shorter than a local frame period or a compressed boundary sample can make a join inconclusive. A full frame missing on a stable grid without compensating timing evidence remains a gap. Timing cannot establish frame identity on an arbitrary camera. Loss and jitter can coexist.

A window with only inconclusive gaps has an unknown verdict. An event in one of those intervals is unknown, while observed instants stay covered. Export reports separate `uncertain_seconds` and mark the estimate. Existing sidecars and stored historical evidence are left alone. This analysis uses the existing bounded MP4 parser and a small amount of additional metadata per clip, without another decoder, camera connection or per-frame disk writes.

Run `python -m unittest discover -s tests -p test_join_evidence.py` for the muxer experiments. They encode numbered sources with delayed GOP boundaries at 15 and 16⅔ fps and use real FFmpeg CSV output. The paired loss control removes one numbered frame at the end of a GOP. The archive integration test in `test_recording_integrity.py` exercises the RAM handoff, indexing and event verdicts.

## Reproduction

Run from the repository root in the Linux test environment with FFmpeg including drawtext, GStreamer RTSP bindings and the test dependencies installed.

```sh
python -m unittest discover -s tests
python tests/rtsp/run.py rotate --extended
python tests/rtsp/run.py during --extended
RECORDER_SOURCE_CLOCK=Lab python tests/rtsp/run.py normal --extended
python tests/rtsp/timing.py
python tests/rtsp/pair.py
```

The numbered fixture uses a 5 fps source with a two-second GOP, a nominal five-second split and alternating six/four-second segments. It verifies each decoded frame hash against the original over 250 s including midnight and two 120 s rotations. It separately removes a complete segment and verifies the missing duration. Other fixtures exercise RTSP delay, actual frame loss, reconnect, audio padding, reordered video and storage fallback. A held frame or a timestamp jump alone does not establish the cause of a missing image.

For a local resource comparison run the following on each revision on the same host with the same test dependencies. Repeat on an idle Pi for hardware-specific numbers. This measures the Python parent process only. It excludes the child encoders, recorder FFmpeg processes and browser.

```sh
PYTHONPATH=tests/rtsp python - <<'PY'
import pair, resource
pair.run()
r = resource.getrusage(resource.RUSAGE_SELF)
print(r.ru_utime + r.ru_stime, r.ru_maxrss, r.ru_oublock)
PY
```
