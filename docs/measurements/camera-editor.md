# Camera setup and recording checks

Development evidence for [#89](https://github.com/akea-dev/akealens/issues/89), 29 December 2026. The examples use synthetic accounts and camera data. The version in the page footer follows the repository build constants. These are development captures.

## Finding the right control

| Task | Earlier workflow | Camera editor |
| --- | --- | --- |
| [Set up a camera](https://github.com/akea-dev/akealens/issues/86) | Select a credential source even on a new installation with only one valid choice. | [Enter the local account](../screenshots/camera-editor/setup.png) directly with a name, address and quality. Optional Tapo access and orientation can wait. A saved default stays linked until explicitly changed. |
| [Check a camera](https://github.com/akea-dev/akealens/issues/87) | Cross-check the connection test with separate diagnostic pages. | [Overview](../screenshots/camera-editor/overview.png) separates worker observations, past service checks, grants and the selected rule. A verified service can still have no evidence of event delivery. |
| [Change the recording](https://github.com/akea-dev/akealens/pull/130) | Use Connection for the stream and two different recording forms for format and timing. | [One review and save](../screenshots/camera-editor/recording.png) covers all four choices. A pending event keeps its timing. Global 24/7 leaves the saved policy, timing and independent audio preference intact. |

Keeping the section URLs lets the camera picker carry the selected task to another camera. The editor keeps each form in place during section changes. Drafts have a visible marker and a discard prompt before leaving. An explicit write to a physical camera stays separate from changing the local orientation preference.

The same setup and recording controls apply to fixed, PTZ and unknown cameras. On an explicit check, a PTZ service and a configured media profile show advertised support. A complete response without either hides the direction preference while preserving its value. A timeout, incomplete evidence or an expired result leaves the control and retry available. No check requests movement. [#84](https://github.com/akea-dev/akealens/issues/84) covers actual positioning.

## Synthetic checks on Linux

The editor at `e6712e0` combined the changes for #86 and #87 with [recording changes](https://github.com/akea-dev/akealens/pull/130), [credential checks](https://github.com/akea-dev/akealens/pull/127) and [explicit save intent](https://github.com/akea-dev/akealens/pull/128). In WSL, 53 targeted tests passed. Chromium exercised the HTTP forms in eight languages at 360 and 1280 CSS pixels. The broader matrix covered 272 page loads at four viewport sizes with both themes, an administrator and a restricted account. Contextual help also ran at 320 CSS pixels.

- With and without profiles, verify that changing sections keeps inputs, reverting clears the marker and failed validation retains a typed password without writing web storage. Test automatic and pinned profiles independently. A diagnostic password test alone keeps both the assignment and the previous verification.
- Test a fixed, a PTZ and an inconclusive profile at 320 and 1280 CSS pixels in all languages. Check keyboard and touch navigation, detector warnings and deep links. No camera API request or connection test ran during section changes. The regular frontend build check remains independent.
- Validate all recording fields before writing. An invalid timing, outdated review or simulated SQLite failure leaves the old stream and recording options intact. For a people-only rule, the controller saved the two person episodes and ignored the intervening ordinary motion. The new post-roll took effect at the next event boundary.
- After integrating [playback recovery](https://github.com/akea-dev/akealens/pull/131), the test at `4c07f79` submitted a reviewed stream, format and timing edit while the simulated gateway held back a WebRTC response. The obsolete offer returned HTTP 409, both viewers stayed registered and a retry succeeded. Explicit deactivation revoked the peers. The mobile browser checks used simulated WebRTC and HLS, directly and with simulated TURN.
- A device button named `action` shadowed the browser's form URL and caused HTTP 404 in the preview. At `531c49e` the test reached the real device route, retained volume 57 during a busy response, retried and displayed the simulated firmware readback of 60.

Run the checks from the repository root with the test dependencies and Chromium installed.

```sh
export PYTHONPATH=source:tests
python -m unittest test_camera_profiles test_camera_recording test_camera_info test_camera_probe
python -m unittest test_admin_overview.AdminOverview.test_camera_device_controls_follow_confirmed_parent_values
python -m unittest test_backup test_backup_ui test_backup_runtime
python tests/camera_wording.py
python tests/ui_matrix.py
python tests/test_setting_help.py
TEST_LANG=th TEST_ROLE=user TEST_MOBILE=1 python tests/test_browser_mock.py
TEST_TURN=1 TEST_LANG=en TEST_ROLE=user TEST_MOBILE=1 python tests/test_browser_mock.py
```

## Upgrade and recovery

Seed disposable schema 27 installations using the original RC1 sources at `143db58` and the private 1.0.0 candidate at `25c3136`. Each fixture has a linked local default, pinned Tapo profile, stream 2, inherited people-only rule, explicit zero pre-roll and AAC, an excluded camera, a three-second synthetic H.264/AAC recording and pending work. Stop the fixture and copy its entire data directory with keys before testing.

Both paths through `e6712e0` preserved these choices after an administrator renamed the camera, temporarily enabled global 24/7 and restarted. The former version opened the stopped copy again. The archive returned identical bytes through the media route and decoded with FFmpeg. The saved interrupted job, retry count and pending media survived. This check reads pending work without attempting to publish it.

For each predecessor, export both a clear and an encrypted backup through the administrator download route. Use three accounts and two manually disabled cameras. After export, revoke archive access for one account and limit the other to archive playback. Remove its export, deletion, purge and local PTZ grants and reduce a synthetic peer grant to live only. Change the recording settings to distinguish the two snapshots.

All four imports passed in isolated Linux processes. An incomplete drain cancelled restoration. A process exit after preparing restoration and before startup commit rolled back on the next start. A real loopback HTTP upload, validation, confirmation and two restarts exercised the review gate. The previous session was rejected. A cold restart preserved the restored settings and newer access restrictions. The restricted viewer played the local clip and could not download it. The excluded account could not play it. Peer rights were checked in storage. Both cameras remained inactive. These backups contain configuration. The test retained videos and pending work on the destination.

## Raspberry Pi 4

The physical recording check used an isolated ARM64 image at `98b18f2` with two real camera feeds, controlled motion notifications, four-second segments and four seconds of pre-roll. The private lab installation remained separate. Runtime was about two minutes plus decoding. This measures planned interruption and media output. It does not establish sustained capacity, physical ONVIF delivery, audible synchronization or gap-free coverage during a source change.

- Repeated camera and settings requests kept both original FFmpeg processes and workers. No extra FFprobe process was visible at the sampling points.
- An invalid edit and unconfirmed reviews left the first recording unchanged. The accepted edit changed stream 1 to stream 2, preferred original audio and set 17 seconds of post-roll. The recorder started once more on that camera. The second camera retained the original worker. From submitting the save to observing fresh video took about 5.14 seconds including verification.
- A second, timing-only edit changed the saved post-roll to eight seconds. The active event kept 17 seconds to its boundary. The pending count on the first camera went from two to one to zero. An earlier trial had inspected the queue before assembly finished.
- All four clips decoded. The first camera produced 14.421 and 2.392 seconds of 1920-pixel-wide H.264/AAC MP4 and 31.363 seconds of 1280-pixel-wide H.264/G.711 A-law MOV. The second produced 36.127 seconds of 1280-pixel-wide H.264/AAC MP4. A later deliberately failed verification paused only the first camera. An explicit retry restored recording. Both journals ended empty.

## Remaining limits

[Home Assistant mode writes](https://github.com/akea-dev/akealens/issues/96) remain a maintenance dependency. In the two predecessor fixtures and the development editor, reading `motion` preserved the rule. Writing that same value back replaced both explicit and inherited people-only rules with all motion. With the event controller, the ordinary motion then qualified alongside the person episode. Avoid echoing the mode until the maintenance fix is integrated and retested.

Repeat upgrade checks against the released predecessor when available. Resource measurements on the combined build and physical mobile handover belong to separate field validation.
