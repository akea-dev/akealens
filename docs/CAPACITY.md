# Estimate camera capacity

[1.1.0 development guides](README.md) · [Recording policies](RECORDING.md) · [Pi 4 benchmark procedure](PI4-CAPACITY.md) · [Validation](RECORDING-LABS.md#adaptive-camera-capacity)

The built-in benchmark simulates additional cameras while your existing cameras keep recording. It estimates headroom on **this machine**. Network quality, storage speed, scene complexity and concurrent viewing can change the result. No single camera count applies to every Pi 4.

## Estimate how many cameras you can add

1. Check that your existing cameras are recording normally, storage is healthy and the host has free space. The test adds CPU, memory and disk load.
2. Open **Diagnostics → Camera capacity**. Choose the resolution nearest to the cameras you might add. Expand **Simulated recording profiles** and check the mix of recording modes and audio.
3. Run a Quick Test for an initial estimate. Use the Full Benchmark during a representative workload to check a wider range and the impact of simultaneous recordings. Cancel if the real system shows signs of trouble.
4. Check the highest fully passed total, the recommendation and the limiting factor. Review a new clip on an existing camera. Recheck after changing stream quality, storage, recording settings, resource limits or the number of cameras.

## Reading the result

Suppose two cameras are already recording and four simulated cameras join them in the last passing stage. The following numbers illustrate how the estimate works.

| Result | Why |
| --- | --- |
| 6 tested in total | Two real cameras plus four simulated streams |
| 5 recommended in total | Akealens multiplies six by 90% and rounds down |
| 3 additional cameras | Five recommended minus two already enabled |

If there is no recommendation, check the stop reason. A cancelled test, an unsafe condition or incomplete measurements can leave only preliminary evidence. For a valid result, subtract the enabled cameras from the recommended total, with zero as the minimum.

After adding a real camera, check [a saved recording](ARCHIVE.md) while other cameras are busy. Verify playback and archive delay again with simultaneous motion and your usual number of viewers.

A stage includes real and simulated cameras. A higher failing stage does not imply trouble with the current cameras. A test that reaches its ceiling establishes a lower bound for that workload. A partial run leaves uncertainty. A storage safety stop gives no recommendation. A margin in camera count does not guarantee spare CPU, RAM or disk.

The last result for each resolution is saved separately. A change in workload, a method change or an age over 30 days can make the estimate stale. Verify camera Wi-Fi, WAN, browser decoding, network storage and long-term reliability separately. See [measured examples](measurements/1.1.0-milestone-evidence.md#raspberry-pi-4-arm64-measurements) for the difference between physical feeds and added loopback streams.

## Diagnostics and system capacity

Check **Diagnostics → System Health** before running the test. Compare the [recording buffer](RECORDING.md#recording-buffer-and-recovery), recent recording activity and storage status before and after. If the recorder already shows gaps or a growing queue, [investigate that first](TROUBLESHOOTING.md#follow-a-missing-event).

## What the benchmark does

The 1.1.0 development build uses the recorder’s automatic memory policy. There is no separate RAM sizing checkbox. A stage can pass after switching to temporary disk storage, so check the amount written and the archive delay. For the released workload use the [1.0.0 guide](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md#diagnostics-and-system-capacity).

Choose 1080p or 1440p (2K) in **Diagnostics → Camera capacity**. **Quick Test** gives a preliminary estimate using fewer stages. **Full Benchmark** tests more stages, adds a brief burst of overlapping motion and live viewing, and can check skipped camera counts after a capacity limit if production and system load recover. Either test can be cancelled. Short recording windows usually allow the Quick Test to finish in a few minutes. Longer pre-roll, post-roll or segment settings extend the test, up to 15 minutes for Quick and 35 minutes for Full.

Open **Simulated recording profiles** to check the assumptions. Virtual cameras repeat the enabled local cameras' effective recording profiles, interleaving motion, people-only and continuous modes and their audio paths. A small stage may cover only part of a large installation. With no enabled cameras the reference profile follows system defaults. The selected H.264 fixture runs at 20 fps with two-second keyframes and nominal video rates of 2.4 Mbit/s (1080p) or 4 Mbit/s (1440p). The test uses loopback RTSP with 8 kHz mono G.711 A-law for either AAC encoding or native MOV recording, and video alone for a camera reporting no audio. It follows the observed recorder format, including an AAC fallback, or the preferred format while detection is pending. A change in effective audio or integrity monitoring invalidates the estimate.

The test uses real buffering, assembly, local publication and indexing in isolated directories. After a quiet warm-up, groups of cameras report overlapping motion with aligned end times. People-only profiles also receive a person event. Event profiles use their own pre-roll and post-roll. Continuous profiles must publish at least two clips per stage. For this simulation only, long continuous rotations are shortened to five segments in Quick or ten in Full. The profile lists the shorter interval where applicable. More frequent file changes can add work. With integrity monitoring enabled the test performs bounded stream inspections, excluding persistent audit history and delayed checks. A short live read, paced archive read and bounded export exercise the first profile, including AAC conversion for native clips. The test verifies the recorded audio path for each virtual camera.

### Stages and recovery

Full Benchmark first
measures the enabled cameras, then tries four additional streams. With plenty
of headroom it can double the synthetic load. Near a limit it adds four, two
or one stream depending on steady CPU use, memory stalls, storage
responsiveness and temperature. High or rising temperature, tight storage
space and high I/O wait can reduce the step. The existing equipment
and recording safety thresholds apply. A CPU-only protection stop removes the
synthetic load and requires both quiet system measurements and confirmation
that production recording is healthy before testing a lower untested count.
Recovery is required even if the last failed and passed counts are adjacent.
A critical condition, failed recovery or cancellation leaves only preliminary
evidence. If there is time to finish safely after recovery but insufficient
time to test the middle count, the report marks the untested range. When all
attempted loads pass, the highest validated count is a lower bound.

The recorder and simulator share finalization slots. On an unrestricted four-core Pi two clips can be assembled and checked concurrently. Capture proceeds during the wait. The stage includes publication, a quiet observation period and up to 35 seconds for controlled shutdown, journal replay and publication of the last partial rotation. Each simulated camera must cover the requested windows. A second wave of motion must be accounted for even when the first clip has already arrived. Archive delay is measured from the requested end and includes waiting for closed segments. A delay above two segment lengths plus 15 seconds limits the estimate. CPU protection remains active during this work.

### CPU and safety limits

Open **Advanced benchmark details** for stage evidence and limiting factors. Sustained host or container CPU load limits a stage at 70% mean or 85% p95 during regular load, with at least three elevated samples for the p95 criterion. A busy individual CPU core is reported as a warning. During synthetic load, the CPU protection stops the stage after at least six seconds of consecutive intervals averaging at least 95% host CPU or 95% container CPU. Samples normally span about two seconds and include the first elevated interval. Measured quota throttling retains its separate 12% threshold. A single burst resets the count when the load falls again. Missing or delayed measurements can end the run. Recording health, temperature, memory, storage and service protections apply throughout, including during bursts.

### Memory and temporary disk use

The estimate includes the simulator's CPU cost. Process-level samples may miss short-lived tasks. The test does not open extra sessions on physical cameras or publish simulated video to the live gateway or SMB. Each stage can use up to half of the free disk space above the reserve on each filesystem. The reserve is the configured minimum (at least 1 GiB) plus 0.75 GiB. Recorder and archive directories on the same filesystem share this allowance. The test counts allocated blocks once, decreases the allowance if other writers need space and frees completed test media before the next stage.

**Diagnostics** shows the highest passing total with and without temporary spill. A missing observation means no simulated stage passed in that mode. Each stage lists peak synthetic buffer bytes, peak overall memory utilisation and its scope, changes of mode, reasons and temporary disk bytes. The spill total combines the bytes written by real and simulated cameras during that stage. The two counts are also shown separately. A live-only spill counts even if its segment started before the stage. Spill includes the copied prefix of a partially buffered upload. Deliberate RAM-off operation, normal persistence, archive publication, playback and export do not contribute to that byte count. A passing disk-backed stage counts fully. High memory utilisation alone cannot stop a test. Actual memory stalls, storage pressure, delayed publication and production failures still matter.

See [automatic RAM buffering](RECORDING.md#recording-buffer-and-recovery) for the conditions that send a segment to disk and the checks for returning to RAM.
