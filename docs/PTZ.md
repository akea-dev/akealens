# Camera controls in 1.1.0

Open **Live View**, select a camera and press the four-arrow button. The controls replace the timeline. Close the panel or press Escape to return. The player keeps its current media, camera, sound and quality. Opening the panel requests the stored state and any permitted previews. It sends no command to the camera.

## Moving and inspecting the view

- Tap the directional pad or a translucent triangle near the edge of the picture. The touch targets extend beyond each triangle. The centre stays free for playback and dragging. With the controls focused, the arrow keys work too. Enable **Fine steps** for smaller adjustments.
- Hold a direction to repeat bounded commands. Release to stop. The centre of the pad shows **Stop** during a hold. Loss of focus, pointer capture, visibility or fullscreen cancels the hold. A camera handling continuous movement receives a one-second timeout and an explicit Stop. A device that ignores its own timeout cannot be stopped over a broken connection.
- The house in the centre appears when Akealens has a home target. It requests an immediate return. Without a target, the centre is empty at rest.
- **Check position** reads the ONVIF pan and tilt coordinates. The values use the normalised ONVIF position range. Akealens requires two stable samples and verifies the destination after absolute moves. Missing coordinates or an unstable result leave the saved target unchanged. Check connectivity and tracking before retrying.
- Digital zoom works in live video and recordings. Drag the magnified picture to reposition it. Press the multiplier to reset. On cameras without movement permissions, use the magnifier. Native video-only fullscreen on some mobile browsers cannot display HTML controls. Exit native fullscreen to use the panel.

Only one command runs per camera at a time. A second operator can control another camera. If a command is busy, wait for the camera to settle. If someone else saved settings, reopen the editor before editing again. Invert the controls in the camera settings for a camera mounted upside down.

## Saved positions and home

Open **PTZ settings** in the camera's features or from the control panel. Frame the view, enter a unique name and save it. Select an existing entry to replace or delete it. Each camera can store up to 12 positions. Missing preview images do not prevent recall. An explicit save can capture a small JPEG from the shared recorder feed. These local previews are excluded from configuration backups. Akealens leaves the device's own preset list alone.

| Home mode | When the target changes |
| --- | --- |
| Camera managed | Default for new installations and upgrades. Akealens stores no active home target and makes no automatic return. Ordinary moves can still affect the firmware's own tracking return point. |
| Last authorized position | A deliberate manual adjustment by a user with the home grant updates the target after confirmation. Select the temporary option to leave it unchanged. Movement-only users always move temporarily. |
| Fixed position | Save the current view as a fixed position and select this mode. Later movements leave it unchanged. |
| Preset | Select a named position. Replacing the linked view also requires the home grant. Switch modes before removing the linked entry and remove references in patrols or triggers first. |

Position data is bound to the camera connection and credentials. Review the setup after replacing a camera or changing credentials. Switching modes retains inactive targets. For managed modes choose an inactivity delay of 5 to 86,400 seconds or zero to disable timed return. An optional return after reconnection requires an observed offline to online transition. Akealens retains the target across restarts. It does not replay pending manual moves or missed triggers at startup.

Manual movement cancels a running patrol, restarts the return timer and takes priority over other automation for 15 seconds. An earlier configured return still runs at its deadline. A new home or configuration cancels a stale return. Preset recall, automated movement, tracking, digital zoom and Home Assistant direction commands never teach a new last position.

## Tapo motion tracking

In **Camera features**, open the Tapo settings and choose **Read live values** to refresh device settings after upgrading. If the camera returns a supported tracking state, select on or off under **Motion tracking** and apply it. Akealens verifies the returned value. An unavailable control or failed readback is not confirmation of a change. This operation affects the physical camera and its other clients. Recording triggers and detector sensitivities stay independent.

Refresh after changes in the Tapo app. A recent verified tracking setting and the recorder's motion and person signals inform the safety check. With tracking on, active or recent events defer automated movement and position saves. If the setting is unknown, observed person activity is used. A stable position check adds protection before automatic moves. These signals cannot prove that vendor tracking has stopped. For a predictable fixed view disable native tracking and check it again on the device.

## Patrols, events and visibility

Choose saved positions in the displayed order and a dwell interval of 10 to 3,600 seconds. Start or stop the route from the panel. A daily start time uses server local time. A local motion or person event from a different camera can recall a saved position. Set a home and delay if the camera should return afterwards. Cyclic trigger chains are rejected. Schedules and event rules are saved camera configuration. They can run without the editor's login session. Remove the rule to disable it.

The timeline marks recent movements with **PTZ**. Nearby marks are grouped visually. The last 256 successful movement commands per camera are held in memory until application restart. Real detections remain eligible for recording, including those coincident with a camera movement.

## Grants

The five additional local grants default to administrators. Assign them explicitly per camera. Local and federated controls require live access. Existing movement permissions do not acquire any of the new grants.

| Grant | Permitted action |
| --- | --- |
| PTZ control | Move, stop a hold, check position or request a return |
| Update home | Save a fixed target or allow a confirmed manual move to update last position |
| Recall presets | View and recall saved entries |
| Manage presets | Create, replace and remove entries, subject to home and route protection |
| Patrol | Start and stop an existing route |
| PTZ settings | Configure timing and automation. Changing the home mode or target also requires update home. Routes require patrol and recall. Event rules require recall and visibility of the source camera. |

[Federation](FEDERATION.md) checks the controller and the camera site. Configure cross-camera events locally at the camera site. The camera site checks its current share and the supplied session expiry for an explicitly started remote patrol. Early controller logout is not pushed to an already running remote patrol. Stop it before logging out or revoke the share on the camera site. [Home Assistant](HOME-ASSISTANT.md) uses separate scopes, including a recall-only selector.

## Hardware limits and verification

See [#84](https://github.com/akea-dev/akealens/issues/84) for firmware-specific trials. The C200 and C210 in the lab reported UNKNOWN move status at rest. Repeated coordinates and target comparison were more useful than this flag alone. A fractional timeout was rejected. A one-second timeout and explicit stop were tested separately from connection loss.

Four directional zones avoid guessing an absolute location from a pixel. The current cameras do not provide a verified mapping from pixels to a destination across fields of view, zoom and mounting orientations. Panorama navigation, tap-to-centre and user-defined physical travel limits are therefore deferred. The application checks coordinate bounds and cannot enforce physical privacy boundaries. Keep physical privacy zones configured on the camera where supported.

Regression tests cover the controller and ONVIF readback in `tests/test_ptz_controls.py`, the browser in `tests/test_browser_mock.py`, the Tapo worker in `tests/test_camera_info.py` and remote access in `tests/test_federation_sites.py` and `tests/test_home_assistant.py`. Automated fixtures do not verify physical tracking with a moving subject or optical alignment.
