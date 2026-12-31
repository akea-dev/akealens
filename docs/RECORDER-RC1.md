# Recorder decisions for RC1

This is the design history from RC1 through the 1.0.0 release. For current operations, see [recording and recovery](RECORDING.md), [hardware measurements](CHOOSING.md#what-has-been-measured) and [capacity testing](CAPACITY.md).

## What saturated the Pi

On two four-core Pi 4 hosts with 4 GB of RAM, one physical source and four simultaneous synthetic continuous sources reproduced the Beta 15 CPU protection stop. A 500 ms process trace showed concurrent FFmpeg concat jobs followed by FFprobe and decode checks. The test source was already running during the low-load warm-up. The playback and export counters were still zero at the stop. A run with naturally separated completions behaved differently. This makes simultaneous assembly and validation the first bottleneck to address. There is no evidence here that the camera's original audio alone or a particular release caused the spike.

The [comparison in #76](https://github.com/akea-dev/akealens/issues/76) records the builds, host and container scopes, cadence, CPU distribution, time above 95%, memory, storage, camera traffic, protection, lag and coverage. A real stream and four loopback fixtures exercise different network and camera limits from five independent physical cameras. Repeat the test with the intended resolution, audio, storage and normal viewers. Leave additional headroom for outages, recovery and exports.

## Capture and publication

Keep the input stream, event boundaries, segment ownership, pre/post-roll and validation policy unchanged. Limit concurrent assembly and validation to one slot per pair of available CPUs, with at least one slot. On the target Pi 4, two completions can proceed at once. A private directory of advisory file locks works across recorder threads and the separate capacity process. The kernel releases the locks on exit. The directory is transient and contains no media or credentials.

A busy slot leaves the pending event in the controller and its journal. The next tick tries again without charging a failed storage attempt. The capture path continues collecting segments. Retain pending media through an interruption. A capacity result must account for actual publication, including deferred work. The new model marks earlier results stale. CPU protection remains active. Archive delay includes the time to obtain complete input segments and to observe the output. The test allows two segment intervals plus 15 seconds. This threshold is a test limit, not a promise about slow or disconnected storage.

Staggering scheduled rotation alone leaves simultaneous motion endings and recovery bursts untreated. Removing validation risks accepting damaged media. A second durable work queue would require another crash recovery and acknowledgement protocol. The existing journal already protects pending work. File locks do not guarantee FIFO order, so monitor oldest pending work and latency as well as throughput.

## Test source startup

When a stage launches more virtual sources than available CPUs, the test spaces their initial RTSP probes by up to half a second. The total scheduled wait stays within six seconds. Recording starts, simultaneous event endings and validation in the regular recorder are unchanged. If a synthetic source switches to a different audio path, the test reports a profile mismatch and withholds the estimate. Check the actual audio and available resources before repeating. An audio mismatch alone does not establish a recording gap.

## Ownership and recovery

Keep one controller per camera. It serializes event qualification, changes between motion and continuous recording, rotations, retries, controlled stop and journal acknowledgement. The camera worker owns acquisition and hands completed segments to storage. Storage owns publication and the archive index. The supervisor owns worker lifetime. The controller must retain the final decision to release pending media.

Move notification normalization into `recorder/notifications.py` and the event record, journal validation and reconstruction into `recorder/journal.py`. These operations can be tested independently with malformed input, mixed event types, rotation continuations and interrupted clips. Keep tests at the controller boundary as well. In particular, a mocked save must actually receive the qualified event, and a retry must retain its source segments.

Splitting every state transition into a separate service or rewriting the controller would spread ordering decisions across more owners. A broader change would need deterministic replay of event, segment, storage and shutdown timings. Revisit that decision if contention or a reproducible ordering failure appears. Longer field runs, physical storage interruptions, night transitions and real high-event workloads remain tracked in [#52](https://github.com/akea-dev/akealens/issues/52).

## Follow-up after RC1 · overlapping pre-roll

Two motion episodes can span the same recording format change. Their pre-roll can include the same first frame and even identical media bytes. [Issue #90](https://github.com/akea-dev/akealens/issues/90) showed that using the timestamp alone could lose the second episode's ending.

The controller checks the episode and part before accepting an existing assembly. A filename collision can add a small integer offset to the numeric suffix. The journal records this optional `slot` before assembly retries. Media times, source selection and the timeline sidecar stay unchanged. A retry can discover a format boundary and change the part numbers that follow. Later rotations of that episode wait for the earlier assembly, including during shutdown. Independent episodes can proceed.

The recorder reserves each pending name through archive cleanup. If another episode needs the same name before both the video and its timing sidecar are removed, the controller keeps its journal entry and retries. Other names remain available.

Publication checks ownership even for pending RC1 files. If an archive name is occupied, a private `.archive` file beside the pending clip records the chosen offset before copying. Recovery uses that name even if a preceding clip has since been deleted. This keeps a hidden recording under its existing identity. Preserve the complete pending directory, including hidden files. If ownership or the offset is uncertain, or only a NAS receipt remains for the destination, the pending source stays available for review.

After an interruption, Delete and permanent deletion can fail while a pending file could still publish to a selected archive name. This check covers every part of the episode and all 128 possible numeric offsets, even if the sidecar or binding is missing. Allow the archive to finish recovery, refresh the selection and retry. See [issue #106](https://github.com/akea-dev/akealens/issues/106).

Keep the matching stopped snapshot for [rollback](../UPDATE.md#rollback). RC1 cannot read a journal containing `slot`. Preserve newer media and pending work separately. The fix cannot reconstruct footage that RC1 already discarded.
