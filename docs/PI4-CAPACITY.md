# Raspberry Pi 4 capacity comparison

[Issue #156](https://github.com/akea-dev/akealens/issues/156) tracks the
measurements by exact revision, including the final integrated build,
the first failed stage in each mode and the controlled counter-runs.
[PR #160](https://github.com/akea-dev/akealens/pull/160#issuecomment-8192644214)
records the separate before/after check of controller responsibilities.

This is a diagnostic comparison of burst handling. For the regular,
incremental camera estimate on your installation use the
[capacity validation guide](VALIDATION.md). The number selected here is
the **additional** simulated stream count, on top of the real background.
A short successful stage alone does not establish sustained capacity.

| Input | Event recording | Continuous recording |
| --- | --- | --- |
| Per simulated source | 2560 × 1440 H.264 at 20 fps, about 4 Mbit/s, native G.711 | Same |
| Segment / rotation | 4 s / 20 s | 10 s / 100 s (the full test profile's cap) |
| Pre-roll / post-roll | 3 s / 4 s | None |
| Pressure | Overlapping bursts, then a separate sustained trial | Two full rotations and controlled stop |
| Maximum publication delay | 23 s | 35 s |

These historical runs used the full profile and a 250 MiB recorder budget on a
544 MiB tmpfs. The configured rotation input for continuous mode is 300 s.
Check the effective rotation in the output. A limit on archive delay, I/O
wait or backlog is a failed stage even if every clip eventually decodes.
Compare the same number of streams twice over complete rotations before
reporting a confirmed level. Record the full range of outcomes at the
boundary, including unsuccessful attempts.

## Reproduce a stage

Use a disposable Pi lab with a known-good recording backup and a local, revision-labelled development image for each commit. Keep the application running with the same background profile. The comparison process has an isolated network namespace, a fresh writable image layer on the same local drive and no application volume. Do not use a public channel image or share a live data directory.

```sh
# Run from the repository root on the lab host. IMAGE is a local image ID.
docker run --rm --pull=never --network none --init --cpu-shares=128 \
  --tmpfs /ram:size=544m --cap-drop ALL --security-opt no-new-privileges \
  -w /tmp -v "$PWD/tests/capacity_boundary.py:/boundary.py:ro" \
  -e PYTHONPATH=/app --entrypoint python "$IMAGE" -u /boundary.py motion 3
```

Change the last arguments to `continuous 3`, then vary the count by one. Compare identical arguments and the same drive, cooling and host load. Check the selected revision and available storage before each run. Record any failure, let the stage drain and check the base recorder and temperature again. This driver deliberately stops on the first failed stage. It never refines after a stop. Use `--variant sustained` for a 68 s motion event per camera with aligned stops, `--variant serial` to constrain the existing finalization admission to one slot, or `--variant offset` for continuous starts 2.5 s apart. Serial and offset runs test causation only. Never use them to raise the default estimate.

The driver replays the comparison configuration using the production capacity worker. It reports the stage result and monotonic end times and durations of selected calls. The last full audio and video decode happens **after** the samples. Keep that CPU time outside the recording measurement. The first stage is a 30 s baseline. The non-empty stage includes warmup, regular camera workers and journals, a live viewer, playback, an export and final queue drain. The worker applies its original load, headroom, coverage and publication checks. The local RTSP generator and consumers use the same CPU and loopback interface. The application's physical background is outside this test container and its assembly locks.

For deeper timing, correlate the clip identifier and requested end in `RecordingActivity.track`, the first assembling phase, entry and exit of `_save_clip` inside the admission slot, `validate_and_publish`, `LocalStorage.put`, publication and the first `PublicationProgress.uploaded` observation. A busy slot returns before assembly. Do not add overlapping intervals. The workload samples progress at approximately two-second intervals, so observation can lag actual publication. Match IDs **per camera** because two cameras may cut on the same timestamp. Keep only aggregates.

Check host `vcgencmd get_throttled` before and after. Resolve the actual device under the Docker data root with `findmnt`, then sample its block statistics each second. For Linux block statistics, write MiB = change in sectors written / 2048 and mean write time = change in milliseconds spent writing / completed writes. These are host-wide estimates, including background work and filesystem metadata. The comparison includes the synthetic file system inside the container. Log actual network throughput separately from loopback. Keep the workload's per-process CPU categories separate from total host utilization because short-lived media processes can fall between samples.

## Isolate storage cost

For a separate diagnostic counter-run only, put the disposable synthetic
workspace on tmpfs while retaining the existing recorder buffer and every
worker check. Use this only when the host has adequate available memory for
the whole workspace and safety reserve. For a four-stream control add the Docker option `--tmpfs /tmp:size=3456m,nosuid,nodev` on a
4 GiB lab host with over 2,900 MiB available before launching the disposable
container. The mount size is a ceiling. Only allocated pages consume RAM.
Monitor free memory and the reported workspace peak. Stop on low headroom.
The purpose is to isolate the cost of persistent writes. This volatile setup
cannot establish safe recording capacity or provide recovery after power loss.
Never use this option for an installed camera archive.
