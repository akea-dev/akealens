# Recording mode and people on motion clips

Recording evidence for [#133](https://github.com/akea-dev/akealens/issues/133), tested in isolated Linux workspaces.

## What a clip can establish

The controller selects the effective rule at the start of an episode. It carries that selection through rotation, format changes, processing and recovery. Changing the current policy cannot relabel earlier footage. Existing 24/7 files keep their continuous flag and their motion and person intervals. New event files carry `recording_mode` in the optional timeline sidecar. An older event file without this evidence has unknown historical mode. No backfill uses today's camera settings.

In All Motion, a fresh positive IsPeople transition can mark the portion of a recording where a person was reported. An initial subscription state cannot open a marker. A classification alone never opens or extends a recording. A short history retained in memory covers pre-roll, and completed parts receive separate intervals clipped at their boundaries. People Only records its mode without duplicating the classification as an extra detection. The recording policy and independent integrity ledger continue to make their own decisions.

Live and pending entries carry the mode when known. Detections appear with playable footage. The archive reader filters markers by recorded mode, available intervals and visibility. The raw intervals remain separate so grouping can respect gaps, deletion and restoration.

## Durability and limits

Every mandatory journal write includes current evidence. Additional person updates are batched at five-second intervals while recording. A sudden power loss can omit the latest marker changes, especially when the recorder is backlogged. The journal caps open person intervals at the last processed time to avoid projecting a detection into unseen footage after recovery. A normal shutdown flushes recent changes.

- The camera keeps up to 1,024 marker intervals per part. Optional intervals yield to timing, media coverage and automation data at the 64 KiB sidecar limit.
- In a large backlog, optional classifications and then optional modes can be dropped from the recovery snapshot to keep the original 4 MiB journal bound. This leaves the recording jobs and their source protection intact.
- The additional journal map is outside individual clip records. Recovery checks the numeric ID, episode and part before associating evidence. Invalid optional rows cannot invalidate media coverage. Legacy controllers can ignore the new map.

The unmodified readers and writers from RC1 `143db58`, the private 1.0.0 candidate `25c3136` and `6583766` were exercised in all nine directions. Each recovered a qualified pending job, a retry deadline and an interrupted active job, and retained the measured segments of an event sidecar. Only the new reader consuming new data identified the saved modes and people. These checks used ordinary, non-colliding recording IDs. Follow [UPDATE.md](../../UPDATE.md) for installation rollback.

## Playback and integrity checks

The HTTP webhook regression starts two synthetic cameras from identical 16-second H.264/AAC input at 160×120, 20 fps, two-second segments, two seconds each of pre-roll and post-roll, and a ten-second rotation. One receives extra person reports before, during and after the motion. Both produce the same two parts, the same stored segment ranges and one covered window from two seconds before the trigger to 14 seconds after it. FFmpeg decodes both tracks of every file. Only the classified recording contains person intervals, including both halves of a marker across rotation. The original implementation on `271985e` reported neither event mode.

The restart regression interrupts a controller with a pending first part and an active successor, starts the replacement in People Only and discards in-memory activity again before publication. Both archived files retain the original All Motion mode and their respective person intervals. A repeated sweep leaves two files. A separate checkpoint test recovers a snapshot taken before the last person stop was durable.

```sh
PYTHONPATH=source:tests python -m unittest test_recording_integrity test_recorder_boundaries test_native_recorder
```

## Cost of optional journal data

Run `PYTHONPATH=source python tests/measure_person_markers.py` on Linux. To compare revisions, invoke the same script by absolute path from each checkout with that checkout's `source` on the Python path. The fixture accelerates five minutes of local receipts at 2 Hz through the controller, including actual atomic writes and syncs. The stream stays inside one 600-second rotation. It ends before media assembly. The classified case supplies ten nine-second positives. The storm alternates every half second for 300 positives. The initial idle write creates the empty journal.

Medians of three runs per case on Ubuntu 24.04 under WSL, with synthetic queues and no camera or network sessions. CPU is process time during controller execution. RSS is the process high-water mark including fixtures. Write bytes come from Linux `/proc/self/io`. The counts refer to raw intervals, before display grouping.

| Revision | Input | Markers saved | Journal writes | Write bytes | CPU ms | RSS KiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `b34890a` | Idle with classifications | 0 | 1 | 4,096 | 6.14 | 34,676 |
| `6583766` | Idle with classifications | 0 | 1 | 4,096 | 7.91 | 34,764 |
| `b34890a` | Motion | 0 | 3 | 12,288 | 7.89 | 35,188 |
| `6583766` | Motion | 0 | 3 | 12,288 | 13.21 | 35,276 |
| `b34890a` | Classified motion | 0 | 3 | 12,288 | 13.26 | 36,212 |
| `6583766` | Classified motion | 10 | 32 | 131,072 | 47.35 | 36,812 |
| `b34890a` | Storm | 0 | 3 | 12,288 | 14.17 | 38,004 |
| `b8e108e` | Storm, writing every edge | 300 | 603 | 4,820,992 | 703.22 | 37,008 |
| `6583766` | Storm, batched | 300 | 62 | 499,712 | 97.30 | 37,068 |

Person history costs additional writes during classified recordings. Batching limits the effect of rapidly toggling inputs while retaining all 300 intervals in this run. These isolated numbers exclude the camera, decoder and finalizer. They cannot establish the sustained capacity or storage wear of a Raspberry Pi.
