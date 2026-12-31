# Recorder decisions and recovery

[Architecture](ARCHITECTURE.md) · [Operator guide](RECORDING.md) · [Verification labs](RECORDING-LABS.md) · [1.0.0 RC1 background](RECORDER-RC1.md)

In the 1.1.0 development tree two objects separate policy and pending work from the controller's queue, workers and clock. Neither starts a thread, probes media or writes files. For comparison, [the earlier controller](https://github.com/akea-dev/akealens/blob/aa2fb73/source/akealens_motion.py) held all of these decisions in the same loop.

| Owner | Input and decision | Invariant |
| --- | --- | --- |
| `recorder.transitions.RecordingTransitions` | Advance the local receipt clock, apply a rule only while idle, use MotionPolicy for qualification, maintain pre-roll evidence and split a clip at a selected closed boundary. | In All motion a classification alone cannot start or extend recording. A completed part owns independent intervals. Only the successor can still change. |
| `recorder.pending.PendingClips` | Inspect closed-tail evidence and time, select each episode's first eligible part, reserve names, order splits and retries, stage a handoff and determine protected sources. | A busy slot costs no retry. A later part cannot overtake an earlier part that might still split. Independent episodes may proceed during backoff. |
| `akealens_motion.controller` | Consume receipts and policy snapshots in order, coordinate spool and worker, write the journal and notify RecordingActivity. | One owner writes each camera journal. One assembly job per camera can run at once. Different cameras can finish concurrently. |

## Continuous clip timing

The supervisor and the isolated capacity worker each share one
`recorder.rotation.RotationSchedule` among their own controllers. Recording
starts immediately. For cameras with the same interval, the first part can
be shorter to avoid a burst of writes, remuxes and media checks. Choose a
whole-segment reduction that maximizes distance to the nearest other cut,
including across the period boundary. Prefer the longest part once the gap
reaches 1.5 segments. Keep at least half the interval and five segments.
A single camera, minimum-length intervals and triggered recordings keep
their original targets.

Every successor uses the full configured interval from the actual cut.
Only the existing closed-segment logic chooses that cut. A late keyframe,
a reconnect or a common shutdown can still bunch completions together.
No thread waits for another camera or for an archive slot to begin recording.
The schedule holds no media or journal state. Leaving continuous mode or
exiting the controller releases its reservation. Recovery still replays the
original clip boundaries before a fresh run chooses its first target.

## Durable boundaries

1. Advance the clock before accepting a new observation or changing an idle
   policy. The first triggered part includes pre-roll. Later parts start at
   the cut. Markers are intersected with the recorded interval. An open
   classifier can be checkpointed only to the processed receipt. On restart
   `recorder.journal.restore` recovers qualified parts and their saved mode,
   never a new live signal. Existing journal and archive layouts still apply.
2. The controller supplies closed segment evidence to `ready`. Normal final
   tails wait one segment plus three seconds and, with the spool, up to 30
   further seconds for a late successor. Interrupted work and proven closed
   intermediate parts can start earlier. A failed attempt backs off for 30
   seconds. After three failures the next attempt must preserve evidence in
   quarantine. A format split renumbers pending, staged and open successors
   before scheduling resumes.
   Cleanup, storage backoff and live clip retries use the controller's
   monotonic clock. Media boundaries and retention cutoffs use wall time.
   The journal keeps the original wall-clock retry timestamp. On restart,
   a worker converts the remaining delay once, capped at 30 seconds. A
   clock correction can affect the wait for a missing final GOP.
3. On success `handoff` omits the part from the next snapshot but keeps its
   sources protected. The controller calls `committed` only after durable
   journal replacement. A failed write leaves the previous obligation
   recoverable. On success the controller forwards each acknowledgement
   once, making that part eligible for pruning. The independent archive
   worker still owns publication, retries under lock contention, and
   reconciliation of an already published file.
4. Shutdown checkpoints the producer tail first. The optional last assembly
   requires sufficient remaining time, no running job or deferred retry,
   and an eligible episode head. Otherwise recovery owns it.

## Verification

From the repository root with the test environment active, run

```sh
PYTHONPATH=source:tests python -m unittest test_recorder_transitions
PYTHONPATH=source:tests python -m unittest test_recording_lifecycle test_assembly_capacity \
  test_recording_validation test_recording_integrity test_controlled_stop \
  test_recovery_damage test_recorder_boundaries test_native_recorder
PYTHONPATH=source:tests python tests/benchmark_segment_selection.py
```

The first suite uses explicit receipts, deadlines and journal round trips.
The integration suites exercise concurrent controllers, a blocked archive,
actual media, retry, interruption and repeated recovery. Run the RTSP lab
and the [capacity checks](VALIDATION.md) separately. A retry benchmark
alone cannot establish camera capacity.
