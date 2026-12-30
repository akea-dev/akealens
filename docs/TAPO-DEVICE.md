# Local Tapo camera settings in 1.1.0

As an administrator, open **Camera features → Device information** for the selected camera. Use **Read live values** after changing settings in the Tapo app. If the local camera API has never been verified, use the connection check in Diagnostics first. Opening a camera or switching tabs only reads stored observations. Refreshing makes local queries without moving the camera or changing settings.

## Editing settings

- Check the account type and verification time. Expand the model and firmware line for connection details. A check older than 30 days needs a refresh. A failed or unreadable check cannot establish that a feature is off.
- Change the desired controls, then select **Apply to camera** once. The camera and other clients see these changes. Turning a detector off can prevent event recordings, so the form requests confirmation. A hidden sensitivity is omitted and its original camera value is retained. The recording rule in Akealens does not change.
- The editor rechecks changed fields against their previous device values before writing. A concurrent change stops the batch. The camera may accept one setting and reject another. Akealens verifies readback and stops at the first failure. Check the values shown alongside your draft before retrying. Refreshing preserves unsaved fields that the camera still offers.
- Muting the microphone hides input volume and noise reduction. Day mode hides night vision choices. The **?** controls explain dependencies and the camera's sensitivity scale.

## Two different patrol functions

[TP-Link's Pan & Tilt FAQ, question 3](https://www.tp-link.com/us/support/faq/4650/) describes a single horizontal or vertical pass in the Tapo app for the C200 and C210. Some other camera models offer a route through marked positions. This comparison uses TP-Link's published app instructions. The physical checks below exercised the local camera API.

**Tapo Patrol** starts one sweep after confirmation. The recorded field of view changes during movement. **Stop sweep** interrupts it and can leave the camera facing another direction. It does not restore Home. Use Live View to inspect the result. Akealens never probes support by moving the motor.

The local API exposes a patrol action and a separate schedule switch on both tested builds. Both are **read only** in Akealens. The action remained `idle` even during a real single sweep. It cannot indicate whether that sweep is still moving or has finished. The camera's acceptance of a command also cannot verify its physical result. Native marked positions and schedule contents are neither imported nor edited. The [Akealens patrol](PTZ.md) has its own presets and order.

Single sweeps require a supported build and the patrol component, a verified idle schedule with its switch off, and Motion tracking confirmed off. Check any automatic Home return, active or scheduled Akealens patrol and cross-camera trigger first. These can interrupt a native sweep. No feature is turned off automatically. A stale reading or an unrecognised firmware build withholds movement controls. Explicitly unsupported features are hidden. Ambiguous replies leave the status unknown.

## Physical verification

Private Raspberry Pi 4 lab with two cameras on 30 December 2026. The local camera adapter from this change ran inside the camera environment. The browser and HTTP permission tests used isolated fixtures. No firmware or camera app was modified.

| Device | Firmware | Native patrol | Horizontal | Vertical | Stop during horizontal sweep |
|---|---|---|---:|---:|---|
| C200 v5.0 | 1.5.7 Build 260918 Rel.63858n | v1, idle, schedule off | 18.48 s | 4.11 s | Accepted in 0.83 s, stable observation after 2.12 s |
| C210 v3.0 | 1.4.1 Build 261028 Rel.60365n | v1, idle, schedule off | 18.65 s | 4.08 s | Accepted in 0.87 s, stable observation after 2.28 s |

- A read-only comparison preserved ONVIF positions and presets. Both cameras rejected the generic motor-capability query and advertised patrol component version 1. The [pytapo camera client](https://github.com/JurajNyiri/pytapo/blob/main/pytapo/__init__.py) documents separate `getPatrolAction`, `getPatrolSchedule`, `cruiseMove` and `cruiseStop` requests. Akealens accepts only fixed operations and maps horizontal and vertical to the two verified axes.
- For the movement checks, the operator temporarily disabled Motion tracking and verified readback. Only the intended axis changed in each full sweep. All four returned to the initial view on their own. Times measure from command acceptance to the last observed position change using periodic ONVIF samples. They are approximate single-run results.
- A separate stop trial left each device at an intermediate position. The table measures the stop request in an authenticated local camera session and two matching ONVIF samples. These figures exclude browser and login time. After each trial, the original views and Motion tracking were restored and verified. Camera presets and Akealens PTZ configuration were unchanged.

## Reproduction without cameras

From an isolated Linux checkout with the project's test dependencies installed, run

```sh
PYTHONPATH=source:tests python -m unittest test_camera_info test_tapo_transports test_camera_help test_i18n \
  test_admin_overview.AdminOverview.test_tapo_drafts_confirmation_and_sweep_are_independent \
  test_admin_overview.AdminOverview.test_camera_device_controls_follow_confirmed_parent_values
```

The neutral Chromium fixture was compared at 1440 × 960 and 390 × 844 in light and dark themes against 2b7b709. The complete device panel shrank from 2,581 to 850 CSS pixels on desktop and from 3,087 to 1,549 on the phone viewport. The layout check also covered 320 and 1024 CSS pixels, all eight languages and both themes. Measurements are specific to the fixture's available controls.
