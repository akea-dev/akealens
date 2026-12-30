# Local Tapo camera settings in 1.1.0

[All guides](README.md) · [Device examples](TOUR.md#manage-cameras-at-the-right-site) · [Camera compatibility](../COMPATIBILITY.md#development-checks) · [Home and presets](PTZ.md)

**Choose where to make the change.** Only the controls reported by the camera and supported by this development build are available. Model, hardware revision, firmware and the account used for the check can all matter.

| Goal | Where to start |
| --- | --- |
| Keep only clips involving a person | [Recording rules](RECORDING.md). Verify the camera sends motion and person events before relying on the filter. |
| Change what the camera detects or how loud the speaker is | **Cameras → Camera features → Device information**. Changes affect the device and can affect the Tapo app and other recorders. |
| Visit saved views in a particular order | [Akealens patrol](PTZ.md#patrols-events-and-visibility). A [Tapo sweep](#two-different-patrol-functions) moves along one axis. |

Sign in as administrator and select the camera. For the first local check, open **Diagnostics → System Health → Cameras**, choose the camera, expand **Diagnostics & tests** and use **Test API authentication**. This is separate from the video connection test. For a [managed camera](FEDERATION.md#choosing-the-login-for-a-managed-camera), first save the intended credentials at the camera site.

Under **Camera features → Device information**, use **Read live values** after changing settings in the Tapo app. Opening a camera or switching tabs only reads stored observations. Refreshing queries the device without moving it or changing settings.

## Editing settings

- Check the account type and verification time. Expand the model and firmware line for connection details. A check older than 30 days needs a refresh. A failed or unreadable check cannot establish that a feature is off.
- For a [managed camera](FEDERATION.md#choosing-the-login-for-a-managed-camera), assign credentials under **Connection** and read the desired account on the camera site. A write uses the active account and the exact check shown in the editor. If a different account was checked in the meantime, read again before saving. An authentication rejection identifies the attempted account type. Respect any retry delay before testing it again.
- Change the desired controls, then select **Apply to camera** once. The camera and other clients see these changes. Turning a detector off can prevent event recordings, so the form requests confirmation. A hidden selector cannot change sensitivity. For baby crying detection, Akealens sends the known device level with a toggle to preserve it. The recording rule in Akealens does not change.
- The editor rechecks changed fields against their previous device values before writing. A concurrent change stops the batch. The camera may accept one setting and reject another. Akealens verifies readback and stops at the first failure. Check the values shown alongside your draft before retrying. Refreshing preserves unsaved fields that the camera still offers.
- Muting the microphone hides input volume and noise reduction. Day mode hides night vision choices. The **?** controls explain dependencies and the camera's sensitivity scale.

## Sound, alarms and detectors

**Record audio on camera** controls the camera's own recording option. It leaves the Akealens recording policy, audio conversion and browser player's sound setting unchanged. Muting the microphone can affect audio available to other listeners and recorders. The camera speaker setting controls output at the camera. Check actual recordings on each device before relying on audio capture.

Alarm modes, individual alarm sources, notifications and rich notifications have separate controls when the camera reports them. Turning the master alarm off retains its mode. Saving can enable real alarms for subsequent events and can affect other users. Akealens never requests a test alarm. The notification switches cannot confirm phone delivery or eligibility for Tapo services.

A dedicated detector response for the camera and its primary channel is required for each pet or vehicle switch. A tracking option or alarm source alone provides no such evidence. A sensitivity selector requires a valid reported level. Unavailable switches stay out of the editor. A rejection may indicate a firmware or request difference.

On a C200 V5 running 1.5.7 Build 260918, disabling baby crying detection without a sensitivity field returned a successful device acknowledgement but changed Medium to Low. A fresh read confirmed the change. Akealens now includes the selected or freshly read Low, Medium or High value in the same device command and verifies both fields. Unknown levels stay omitted. This observation does not establish the same behaviour on other builds or for other detectors.

## Maintenance

Scheduled restarts and automatic firmware updates use the camera's local clock. Review the camera name and effective settings before confirming. Fixed day codes and random windows are displayed as device values. Akealens only offers timing choices explicitly listed by the camera and preserves the existing times and windows on switch changes. Incomplete windows stay read-only. Enabling automatic updates allows future installations by the camera. A normal firmware state does not establish that firmware is current. Reading or saving settings never asks for an update search or installation.

**Restart camera now** requires a reading less than two minutes old and a separate confirmation. Cancel sends nothing. A restart interrupts live view, event delivery and recording. Akealens records dispatch before sending the command and never retries it automatically. If the result is uncertain, check the camera and Diagnostics before considering another restart.

Use the recovery check to review the recorder's observations. It requires an observed disconnection, reconnection, fresh video, completed segments, an event subscription and a new archive result. Event-triggered recording also needs an event notification. A quiet camera may need a real event before this can be established. Missing evidence after ten minutes leaves recovery unresolved. Check Diagnostics and inspect recordings around the gap. The recovery check cannot prove uninterrupted coverage or repair missing footage.

## Two different patrol functions

[TP-Link's Pan & Tilt FAQ, question 3](https://www.tp-link.com/us/support/faq/4650/) describes a single horizontal or vertical pass in the Tapo app for the C200 and C210. Some other camera models offer a route through marked positions. This comparison uses TP-Link's published app instructions. The physical checks below exercised the local camera API.

**Tapo Patrol** starts one sweep after confirmation. The recorded field of view changes during movement. **Stop sweep** interrupts it and can leave the camera facing another direction. It does not restore Home. Use Live View to inspect the result. Akealens never probes support by moving the motor.

The local API exposes a patrol action and a separate schedule switch on both tested builds. Both are **read only** in Akealens. The action remained `idle` even during a real single sweep. It cannot indicate whether that sweep is still moving or has finished. The camera's acceptance of a command also cannot verify its physical result. Native marked positions and schedule contents are neither imported nor edited. The [Akealens patrol](PTZ.md) has its own presets and order.

Single sweeps require a supported build and the patrol component, a verified idle schedule with its switch off, and Motion tracking confirmed off. Check any automatic Home return, active or scheduled Akealens patrol and cross-camera trigger first. These can interrupt a native sweep. No feature is turned off automatically. A stale reading or an unrecognised firmware build withholds movement controls. Explicitly unsupported features are hidden. Ambiguous replies leave the status unknown.

## Physical verification

Private Raspberry Pi 4 lab with two cameras on 30 December 2026. The local camera adapter ran on the private camera network. The browser and HTTP permission tests used isolated fixtures. No firmware or camera app was modified.

| Device | Firmware | Native patrol | Horizontal | Vertical | Stop during horizontal sweep |
|---|---|---|---:|---:|---|
| C200 v5.0 | 1.5.7 Build 260918 Rel.63858n | v1, idle, schedule off | 18.48 s | 4.11 s | Accepted in 0.83 s, stable observation after 2.12 s |
| C210 v3.0 | 1.4.1 Build 261028 Rel.60365n | v1, idle, schedule off | 18.65 s | 4.08 s | Accepted in 0.87 s, stable observation after 2.28 s |

- A read-only comparison preserved ONVIF positions and presets. Both cameras rejected the generic motor-capability query and advertised patrol component version 1. The [pytapo camera client](https://github.com/JurajNyiri/pytapo/blob/main/pytapo/__init__.py) documents separate `getPatrolAction`, `getPatrolSchedule`, `cruiseMove` and `cruiseStop` requests. Akealens accepts only fixed operations and maps horizontal and vertical to the two verified axes.
- For the movement checks, the operator temporarily disabled Motion tracking and verified readback. Only the intended axis changed in each full sweep. All four returned to the initial view on their own. Times measure from command acceptance to the last observed position change using periodic ONVIF samples. They are approximate single-run results.
- A separate stop trial left each device at an intermediate position. The table measures the stop request in an authenticated local camera session and two matching ONVIF samples. These figures exclude browser and login time. After each trial, the original views and Motion tracking were restored and verified. Camera presets and Akealens PTZ configuration were unchanged.

## Additional device control checks

Both firmware builds in the table were tested through authenticated local TPAP calls. The isolated worker read the audio blocks without the extra inner method field and obtained the alarm and its capabilities through `getAlertConfig`. The existing inner `method: set` worked for each microphone and speaker volume change. On each camera the operator reduced each level by one step, independently read back the result, restored the original level and verified it again. The final audio, alarm, notification and maintenance settings matched the initial readings. ONVIF positions and presets also matched.

Both cameras reported the clock and maintenance schedules. Neither supplied tested writable day or window choices. Both rejected the separate direct and primary-channel pet and vehicle queries. These results apply to these builds. Alarm, notification, camera recording, detector and maintenance writes, immediate restarts, uncertain replies, positive detector support and recovery states were covered with simulations. There was no physical restart, firmware change or alarm test in this check.

## Reproduction without cameras

From an isolated Linux checkout with the project's test dependencies installed, run

```sh
PYTHONPATH=source:tests python -m unittest test_camera_info test_tapo_transports test_camera_help test_i18n test_tapo_controls test_managed_credentials \
  test_admin_overview.AdminOverview.test_tapo_drafts_confirmation_and_sweep_are_independent \
  test_admin_overview.AdminOverview.test_camera_device_controls_follow_confirmed_parent_values
```

The neutral Chromium fixture was compared at 1440 × 960 and 390 × 844 in light and dark themes against 2b7b709. The complete device panel shrank from 2,581 to 850 CSS pixels on desktop and from 3,087 to 1,549 on the phone viewport. The layout check also covered 320 and 1024 CSS pixels, all eight languages and both themes. Measurements are specific to the fixture's available controls.
