# Archive worker CPU measurements

The local Linux test uses Python 3.12 under WSL, synthetic metadata and a temporary filesystem. It compares main at b14c0bb with the changes for [integrity](https://github.com/akea-dev/akealens/issues/56) and [retention](https://github.com/akea-dev/akealens/issues/57). These are worker CPU times, independent of other threads. No camera connection, video decoding or Raspberry Pi is involved.

Run `python tests/measure_archive_work.py` with the project test dependencies. For the baseline, copy the same script into the old checkout's tests folder. Each entry below is the median of seven runs. Fresh files, directory creation, fixture setup, queued notification draining and restoring removed files are outside the measured intervals.

| Work per round | Before, CPU ms | After, CPU ms | Sidecar opens before → after | Concurrent submit p95, µs before → after |
| --- | ---: | ---: | ---: | ---: |
| 80 windows in one clip | 42.77 | 35.09 | 80 → 1 | 16.72 → 17.39 |
| 80 windows in 80 clips | 43.26 | 45.06 | 80 → 80 | 17.12 → 16.31 |
| 6,314 recordings, none eligible | 60.85 | 41.91 | — | — |
| 6,314 recordings, trim 12 by quota | 63.97 | 64.06 | — | — |

The integrity fixture uses real SQLite index entries with 64 segment timings per clip. It counts calls to the metadata reader on valid files. Each such call opens one sidecar. The 80 notifications enter the bounded queue from a separate thread while the worker verifies coverage. The p95 values measure submission only. This comparison shows savings when the same sidecar is needed repeatedly and a small overhead with distinct files. Short local timings can vary with scheduling and filesystem caching.

The worker keeps up to 32 parsed sidecars in the existing reconciliation inventory, scoped to one batch of at most 160 windows and its two-second scheduling budget. It checks identity and change time on reuse. Each verification continues to query current index evidence and check the media identity. A missing or changed sidecar cannot reuse an old parse. No SQLite reader is retained across windows.

The retention fixture distributes files over two cameras and 24 days with a 30-day policy. The quiet case has no quota. The trim case sets one across both cameras. Both count usage. Timestamp parsing and sorting only run when age, free space or quota can require deletion. The relative benefit on real storage depends on how much of the round goes to the mandatory inventory.
