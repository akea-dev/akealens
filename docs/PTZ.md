# Camera controls in 1.1.0

[All guides](README.md) · [Desktop and mobile examples](TOUR.md) · [Supported models](../COMPATIBILITY.md#development-checks) · [Tapo device settings](TAPO-DEVICE.md)

**Want to check the gate and then watch the garden again?** On a supported pan/tilt camera, make the garden your fixed Home and save the gate as a preset. Anyone with **PTZ Control** can then recall that view. Saving the positions requires **PTZ Management**. The published 1.0.0 player offers [directional controls](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/LIVE-STREAMING.md) only.

1. Open **Live & Archive**, select the camera and press the four-arrow button. Aim at the garden and select **Set home**. Check the camera's view before confirming.
2. Open **PTZ settings** and check **Return after inactivity in seconds**. Choose a delay of at least five seconds for automatic return and save. The default for a new camera with supported absolute positioning is 60 seconds.
3. Point the camera at the gate. Choose **Set preset** and save it as *Gate*. Use the house button to return, then recall *Gate* and allow the timer to run. Check the picture against a fixed landmark. [Native tracking](#tapo-motion-tracking) can delay the return.

The controls replace the timeline. Close the panel or press Escape to return. The player keeps its current media, camera, sound and quality. Opening the panel requests the stored state and any permitted previews. It sends no command to the camera.

## Moving and inspecting the view

- Tap the inner ring for a fine step or the outer ring for a larger step. The single and double arrows also select the requested speed when held. Camera firmware may round speeds or treat them alike. The centre house returns to the saved Home position when one is available.
- Use the circular controller button to hide or show the rings. The translucent triangles along the video edges remain available for larger steps and holds. The middle of the picture stays free for playback and dragging.
- With a control focused, use the arrow keys. Shift plus an arrow selects a fine adjustment on the visible rings. Tab to a particular sector and use Space or Enter to operate it directly.
- Hold a direction for 300 ms to start one continuous movement. Release to finish. **Stop** in the panel header cancels a hold. Losing focus, pointer capture, visibility or movement access also cancels it, as does changing fullscreen mode, exiting PTZ or switching cameras. Cancellation does not teach a new last position.
- During a hold, the browser renews the same command about every 250 ms. Each renewal waits for the previous response. The server ends the hold after 850 ms without a renewal. Late renewals cannot start movement. ONVIF uses a one-second device timeout and a final Stop. A camera that ignores its own timeout cannot be stopped over a broken connection.
- A tap uses relative translation when the camera advertises the generic relative space. Otherwise it uses a short timed velocity command. Holds use velocity. Both movement types apply the mounting preference once, at the site that owns the camera. Federation sends the direction of the arrow.
- For Tapo C200 and C210, verify that the **Invert PTZ controls (180°)** setting matches the mounting and the camera's own 180° image rotation before holding a direction. A current device check takes precedence for velocity correction. Refresh device information after changing native rotation if it differs from the mounting.
- Without current rotation data, the first velocity command identifies the camera through ONVIF. No Tapo login is needed. For the two tested models, Akealens assumes rotation follows mounting. Other models keep their generic velocity mapping. The owner caches the model match for 15 minutes, separately for each ONVIF endpoint and credentials. If identification fails, velocity is blocked for 30 seconds before another attempt. Check ONVIF access at the camera site. Generic relative taps remain available.
- For diagnostics, open **Camera features → PTZ settings → Check position**. The values use the normalised ONVIF pan and tilt range. Akealens requires two stable samples and verifies the destination after absolute moves. Missing coordinates or an unstable result leave the saved target unchanged. Check connectivity and tracking before retrying.
- Digital zoom works in live video and recordings. Drag the magnified picture to reposition it. Press the multiplier to reset. On cameras without movement permissions, use the magnifier. Native video-only fullscreen on some mobile browsers cannot display HTML controls. Exit native fullscreen to use the panel.

Only one command runs per camera at a time. A second operator can control another camera. If a command is busy, wait for the camera to settle. If someone else saved settings, reopen the editor before editing again. Invert the controls in the camera settings for a camera mounted upside down.

## Saved positions and home

Frame the view in Live View. **Set home** shows the current mode and asks for confirmation before saving the verified position as a fixed Home. This switches the camera to **Fixed position** and leaves the named presets intact. **Set preset** saves a named view. Enter a unique name for a new preset or choose an existing entry to replace its position. Each camera can store up to 12 positions.

Select a preset thumbnail to recall it. If the recorder feed is available, saving a preset can capture a small JPEG. These local previews are excluded from configuration backups. A view without a thumbnail can still be recalled. Akealens leaves the device's own preset list alone.

Use **⋮** next to a preset in Live View or the camera's PTZ settings to rename or delete it. A rename preserves the position, thumbnail and all references. The menu identifies links that block deletion. First change the Home mode, remove the patrol stop or clear the event target as applicable and save those changes. Earlier preset-only grants still allow these menus independently of movement or patrol rights.

| Home mode | When the target changes |
| --- | --- |
| Camera managed | Cameras with no saved PTZ setup keep this mode on upgrade. Akealens stores no active home target and makes no automatic return. Ordinary moves can still affect the firmware's own tracking return point. |
| Last authorized position | A deliberate manual adjustment by a user with the home grant updates the target after confirmation. Select the temporary option to leave it unchanged. Movement-only users always move temporarily. |
| Fixed position | Default for new cameras with generic ONVIF absolute positioning. Use **Set home** to replace the saved view. Later movements leave it unchanged. |
| Preset | Select a named position. Replacing the linked view also requires the home grant. Switch modes before removing the linked entry and remove references in patrols or triggers first. |

### First activation and automatic return

Aim the camera before its first successful connection test. At activation the recording site checks the ONVIF profile and looks for two matching stationary position reports. This read-only check uses the services advertised in the connection test. It requires no Tapo account. The defaults for a new supported camera are **Fixed position**, **60 seconds** of inactivity and **Return after reconnection** enabled.

If you set Home manually for the first time and the camera has no saved return settings, **Set home** applies the same defaults when you have permission to manage PTZ settings. The camera site saves the position and defaults together for all operators. Moving the camera with PTZ Control restarts the timer and leaves the fixed target unchanged. Setting Home again preserves saved choices, including a zero timer or disabled return after reconnection. To change either setting, edit the fields and choose **Save**.

If the position cannot be confirmed, recording can still start. The PTZ panel and editor show that Home needs to be set. A user with **PTZ Management** can point the camera at the desired scene and choose **Set home**. A move, another connection test or a restart cannot fill in that missing target. Non-PTZ devices and profiles that explicitly lack generic absolute positioning keep camera-managed behaviour. Existing modes, including zero delay and disabled reconnect return, survive an upgrade.

The camera site runs the timer even if the operator closes the viewer or the Federation connection ends. Each step, completed hold or preset recall restarts it at command completion. Reconnection uses the recorder's existing ONVIF offline-to-online signal. A normal subscription renewal does nothing. The owner allows at least five seconds for PTZ to recover, respects active controls and waits for known tracking activity to clear. A failed position check can retry after 3, 10 and 30 seconds. A move with an uncertain result is never automatically resent. No idle camera polling is needed.

Position data is bound to the camera connection and credentials. Review the setup after replacing a camera or changing credentials. Switching modes retains inactive targets. For managed modes choose an inactivity delay of 5 to 86,400 seconds or zero to disable timed return. Akealens retains the target across restarts. It does not replay pending manual moves or missed triggers at startup.

Manual movement cancels a running patrol, restarts the return timer and takes priority over other automation for 15 seconds. An earlier configured return still runs at its deadline. A new home or configuration cancels a stale return. Preset recall, automated movement, tracking, digital zoom and Home Assistant direction commands never teach a new last position.

## Tapo motion tracking

**Akealens Home and the camera’s own return point can differ.** On the [tested C210 v3.0](https://github.com/akea-dev/akealens/issues/84#issuecomment-8229213531), native tracking returned to the most recently selected view after a manual pan through ONVIF or the Tapo app. That test had Akealens automatic movement turned off. The same comparison is still open on the C200 v5.0. Moving the camera in another app does not start the Akealens inactivity timer.

In **Camera features → PTZ settings**, the tracking section shows the last device result and its check time. **Refresh** requests live values after changes in the Tapo app. An unknown, outdated or unsupported result is distinct from a confirmed **Off**. Opening the editor only reads the stored observation.

If tracking is confirmed on, the editor explains possible delays to the selected patrol and Home return, or missed triggers while the camera follows a subject. **Keep enabled** leaves the camera unchanged. An administrator can choose **Disable motion tracking** and confirm the device write. Akealens checks the returned value. A failed readback leaves the result unconfirmed. This setting affects the physical camera and other clients. Recording triggers and detector sensitivities stay independent.

Refresh after changes in the Tapo app. A recent verified tracking setting and the recorder's motion and person signals inform the safety check. With tracking on, active or recent events defer automated movement and position saves. If the setting is unknown, observed person activity is used. A stable position check adds protection before automatic moves. These signals cannot prove that vendor tracking has stopped. For a predictable fixed view disable native tracking and check it again on the device.

## Patrols, events and visibility

Under **Camera features → PTZ settings**, select positions in the order to visit them. **Patrol sequence** numbers each stop. Selecting C, A and B gives C → A → B → C. Remove A using its chip or checkbox and reselect it to obtain C → B → A → C. Save to persist the sequence. The underlying preset list and the Live View thumbnails keep their own order. The route is managed by Akealens independently of native Tapo Patrol.

Choose a dwell interval of 10 to 3,600 seconds. Start or stop the route from Live View. A daily start time uses server local time. A local motion or person event from a different camera can recall a saved position. Set a home and delay if the camera should return afterwards. Cyclic trigger chains are rejected. Schedules and event rules are saved camera configuration. They can run without the editor's login session. Remove the rule to disable it.

The timeline marks recent movements with **PTZ**. Nearby marks are grouped visually. The last 256 successful movement commands per camera are held in memory until application restart. Real detections remain eligible for recording, including those coincident with a camera movement.

## Grants

Under **Security → Roles**, in a Federation share or when pairing sites, use the **PTZ Control** and **PTZ Management** checkboxes for each camera. Leave both clear for Off. Selecting Management also selects Control. Clearing Control clears both. Both require Live. Only the rights allowed at both sites apply.

| Level | Permitted actions |
| --- | --- |
| Off | No PTZ operations |
| PTZ Control | Move, stop a hold, check position, return Home, view and recall presets, start and stop an existing patrol |
| PTZ Management | All Control actions plus Home updates, preset creation, replacement, renaming and deletion, routes, schedules, automatic return and event rules |

Control moves remain temporary even in last-authorised mode. A deliberate move can update that target only with Home permission and verified feedback. Linked presets retain their protections and event rules require visibility of the source camera. PTZ Management gives no general camera, Tapo, account or archive administration.

New cameras default to **PTZ Control** for the built-in User role. This does not enable a disabled camera or give it capabilities it lacks. A remote camera also needs Live and a corresponding site grant. Existing cameras retain their previous defaults, including basic movement and return Home where applicable. An explicit role selection takes precedence.

Red PTZ cells with a dash mark an earlier combination or a grant the other site currently limits. Hover over a cell or open **?** beside it to review the saved rights and any site limits. For example, a legacy `ptz_manage` grant covers preset editing only. Saving another setting and using bulk controls preserve these combinations. To replace one, select the desired checkbox in that camera's row or choose **×** for Off, then save. To remove Live from a protected row, first clear its PTZ grant.

In the rights matrix, use the PTZ column checkboxes to apply each permission across eligible cameras. Selecting all cameras, a site or a camera grants no PTZ rights. The camera overview counts each active account at its assigned level. Storage, backup and Federation preserve the granular actions. Control includes `ptz`, `ptz_recall` and `ptz_patrol`. Management adds `ptz_home`, `ptz_manage` and `ptz_settings`.

## Editing a local or shared camera

With Live access and full PTZ Management, open **Live & Archive → Camera controls → PTZ settings**. This opens the same editor as **Camera features** without requiring a camera administrator. Check the selected camera and site in the heading. Use **Set preset** to save the current position or replace a selected view. The three-dot menu renames or deletes an entry. These operations and **Set home** take effect immediately after confirmation. Save the form to apply the Home mode, return timing, route, schedule and event changes. If another operator saves first, reopen the editor before trying again.

Starting a route at a set time uses the time zone displayed beside the schedule. It belongs to the camera site. Only cameras at that site with Live access on both sides can provide an event. The camera site rejects circular dependencies. If a source is hidden, unrelated edits preserve its rule and its target position is protected. The camera site runs scheduled patrols, event rules and returns independently during a Federation outage.

An Akealens patrol visits selected presets. A camera's own sweep, image rotation and motion tracking are separate device settings. An authorised administrator can follow **Camera features** to manage supported features. PTZ Management alone shows stored tracking status and does not permit changing those device settings.

[Federation](FEDERATION.md) checks the controller and camera site. Upgrade both for the full editor. A 1.0 edge can still accept a normal tap and rejects fine taps and holds before movement. On updated peers the controller renews an explicitly started remote patrol every five seconds while the viewer session and role allow it. Without a renewal the camera site ends that patrol after eight seconds. An expired session or withdrawn camera-site grant can stop it sooner. Older peers may rely on the original session expiry. Stop a manual patrol before logging out when using mixed versions. [Home Assistant](HOME-ASSISTANT.md) uses separate scopes, including a recall-only selector.

## Hardware limits and verification

In [physical Home checks on 1.1.0 development build 73ee64a](https://github.com/akea-dev/akealens/issues/200#issuecomment-8229064095), both cameras confirmed their saved coordinates about 62 seconds after the last step with a 60-second delay. At 192 × 108, the C200 landmark had moved six pixels horizontally while the C210 landmark matched. A separate reconnect test used a simulated offline-to-online notification and real movement. Leave room around the edges when framing an important area.

See [#84](https://github.com/akea-dev/akealens/issues/84) for firmware-specific trials. The C200 and C210 in the lab reported UNKNOWN move status at rest. Repeated coordinates and target comparison were more useful than this flag alone. A fractional timeout was rejected. A one-second timeout and explicit stop were tested separately from connection loss.

Four directional zones avoid guessing an absolute location from a pixel. The current cameras do not provide a verified mapping from pixels to a destination across fields of view, zoom and mounting orientations. Panorama navigation, tap-to-centre and user-defined physical travel limits are therefore deferred. The application checks coordinate bounds and cannot enforce physical privacy boundaries. Keep physical privacy zones configured on the camera where supported.

Regression tests cover the controller and ONVIF readback in `tests/test_ptz_controls.py`, the browser in `tests/test_browser_mock.py`, the Tapo worker in `tests/test_camera_info.py` and remote access in `tests/test_federation_sites.py` and `tests/test_home_assistant.py`. Automated fixtures do not verify physical tracking with a moving subject or optical alignment.

For [#172](https://github.com/akea-dev/akealens/issues/172), `tests/ptz_ui.py` exercises the player with simulated media and PTZ responses, including touch cancellation, keyboard holds, delayed responses and role changes. `tests/test_ptz_editor.py` uses authenticated local HTTP and SQLite for preset edits and patrol persistence with simulated tracking responses. Set `PTZ_CAPTURE_DIR` to an existing private directory when running the browser and editor tests to capture synthetic light and dark examples. Timings on physical cameras depend on the device, network and firmware.
