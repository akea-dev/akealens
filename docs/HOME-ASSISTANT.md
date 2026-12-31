# Home Assistant

[All guides](README.md) · [API routes](API.md#home-assistant-requests) · [Pi measurements and validation limits](HA-VALIDATION.md)

**Have a door sensor start a recording, or get an alert if the recorder goes offline.** Home Assistant can do either without opening a video stream. Akealens keeps recording if Home Assistant is unavailable. A trigger sent during an outage cannot be replayed later.

Start with **Monitor status and events** for one local camera. Confirm that its status appears in Home Assistant before adding access to recordings, movement or recording controls. [Choose permissions](#what-each-permission-provides) · [Try the door sensor example](#example-automation) · [Set up live video](#live-video-and-audio)

Home Assistant checks the Akealens web address every five seconds and requests images and recordings on demand. No direct camera connection, camera password, MQTT broker or cloud account is required for this integration. Live WebRTC also needs a path from the **viewing device** to the recorder on UDP 8555.

Use the component from **the same version** as the server. [1.0.0 Stable](https://github.com/akea-dev/akealens/tree/v1.0.0/custom_components/akealens) supports monitoring, media, recording controls and directional movement. The expanded selector and preset grants below are part of 1.1.0 RC1. Review the [legacy recording mode behavior](API.md#recording-mode-compatibility) before automating a mode change.

A manually disabled camera is unavailable for live sessions, controls and recording triggers. Existing recordings remain subject to media grants and retention. Reactivate it in Akealens after verifying the connection. Home Assistant does not provide Akealens talkback.

## Connect an installation

For the candidate, download the [Home Assistant ZIP](https://github.com/akea-dev/akealens/releases/download/v1.1.0-rc.1/akealens-v1.1.0-rc.1-home-assistant.zip) and its [checksum](https://github.com/akea-dev/akealens/releases/download/v1.1.0-rc.1/akealens-v1.1.0-rc.1-home-assistant.zip.sha256). Run `sha256sum -c akealens-v1.1.0-rc.1-home-assistant.zip.sha256` in the download directory. Extract it separately and use the component folder in step 2. The manifest version is `1.1.0`. Keep the previous folder for rollback and restart Home Assistant after replacing it.

Open **?** next to **Camera permissions** to check the requirements for live video and the effects of sharing media. The form shows changes to existing grants before you apply them. If no recent request is available, the **?** next to the last successful status request suggests what to check.

1. Sign in to Akealens as an administrator. Open **Settings → Home Assistant** in 1.0.0 or **Settings → Integrations → Home Assistant** in 1.1.0. Existing links to `/settings/home-assistant` still work. Select **Monitor status and events** to share a local camera and reveal its [optional permissions](#what-each-permission-provides). Select **Create token** and copy the token when it appears. It is displayed only once.
2. Copy the entire `custom_components/akealens` directory from [1.0.0 Stable](https://github.com/akea-dev/akealens/tree/v1.0.0/custom_components/akealens) or [1.1.0 RC1](https://github.com/akea-dev/akealens/tree/v1.1.0-rc.1/custom_components/akealens) into your Home Assistant configuration directory. Match the running server version. The resulting file should be `/config/custom_components/akealens/manifest.json` on a standard container installation. Restart Home Assistant after installing or updating these files.
3. In Home Assistant go to **Settings → Devices & services → Add integration → Akealens**. Enter the server's base URL, such as `https://nvr.example.net`, and the dedicated token. Use the actual destination URL. Requests do not follow redirects.
4. Home Assistant creates the recorder device and discovers all authorized cameras. Changes to camera grants appear on later polls. Repeat with another base URL and token for each independent Akealens site. Federation cameras are not re-exported.
5. Check the recorder connection sensor. Trigger motion in view of the camera and check for a detection. If you added **View live images and recordings**, play an existing recording before troubleshooting a live card. These use different network paths.

### Protect or replace the token

Use HTTPS with a certificate trusted by the Home Assistant host. Plain HTTP sends the token and media in clear text and is appropriate only within a trusted, isolated network or protected tunnel. A reverse proxy must forward the Authorization header and support Range requests. Do not publish camera, gateway or recorder ports.

Akealens stores a digest of one active integration token per installation. Home Assistant stores the actual bearer token in its config entry. Protect its configuration and backups. Never put the token in a dashboard, URL, notification, automation or debug report. Treat Home Assistant and anyone with access to its devices, playback and automations as trusted within the granted scopes. The grant represents Home Assistant as a whole. It does not map individual Home Assistant users to Akealens accounts.

To change permissions, review the before and after values for each shared camera. Clearing **Monitor** revokes every permission for that camera. Use **Revoke access** to stop sharing all cameras and invalidate the token. Cancelling the review leaves the old permissions and token in place. If another administrator saved changes in the meantime, check the updated form and review again. The integration never deletes recordings.

Saving as another administrator transfers ownership and replaces the token, even with unchanged permissions. To replace a lost or disclosed token as the current owner, select **Replace token**. After either change, use **Reconfigure** or the authentication repair in Home Assistant. Revocation applies on the server. Disabling the owner, removing administrator access or changing the owner's authentication version invalidates the grant. After an Akealens restore, create a new grant and add the restored server again if its identity changed.

The integrations page shows the last successful status request since restart or token replacement. Akealens waits for normal Home Assistant requests and keeps the time in memory. After 30 seconds without a request, check connectivity, the Home Assistant integration and credentials. A recent request alone cannot establish video or audio availability.

## What each permission provides

| Grant | Home Assistant entities and actions |
| --- | --- |
| Monitor status and events | Server connectivity, storage issues, recording loss for selected cameras, camera connection, recorder connection, recording state, motion and person sensors where available. |
| Change recording mode and trigger recordings (Control) | Recording trigger button, `akealens.trigger_recording` with an optional label and a recording mode selector. Choose an inherited, all-motion, person-only or continuous rule. Site-wide 24/7 takes priority. |
| View live images and recordings (Media) | Camera entity, snapshots, live video with audio, recording events, `akealens.find_recording` and **Media → Akealens → camera → day → recording**. |
| Pan and tilt (PTZ) | Pan left, pan right, tilt up and tilt down buttons for cameras with supported movement controls. Each press requests one bounded movement. Continuous movement includes an explicit Stop. |
| Recall presets | Adds a selector for the camera's named views. Choosing one recalls it. The selector has no persistent current value because the camera can move independently. |
| Manage presets, Update home, Patrol, PTZ settings | Separate API grants for position management. Enable only those needed by the client. |

In 1.1.0 the updated integration discovers presets without requiring recording control or directional movement. An automation never teaches a new last position. The API accepts JSON string values at `POST /api/ha/v1/cameras/{id}/position`. Request `{"action":"state"}` to obtain the current revision and permitted preset keys. Use `{"action":"recall","preset":"<key>"}` to recall a view. Previews require media permission as well as recall. Management requests must include the current revision as a string. See [camera controls](PTZ.md) for grant combinations and device limitations.

**Recording rules** ([#96](https://github.com/akea-dev/akealens/issues/96)). In 1.0.0 Stable and 1.0.0 RC1, writing back `motion` could replace person-only or inherited settings. Check existing overrides after upgrading. In 1.1.0 the legacy command preserves the current event rule or resumes the previous one after continuous recording. Without a saved rule it resumes inheritance. For new automations, choose an explicit selector value (`all_motion`, `person`, `inherit` or `continuous`). Use `akealens.trigger_recording` for a single event without changing the rule.

Use `button.press` to move the camera from a dashboard or automation. For example, target `button.gate_pan_left`. Grant PTZ only for supported cameras. The camera and the account configured in Akealens must support movement. Recording control alone does not allow movement. Home Assistant read-only users cannot press the buttons.

Use the server connection sensor for an outage alert. Other entities can become unavailable when the server is offline. The recording loss sensor uses confirmed findings from [Recording Integrity](TROUBLESHOOTING.md#recording-integrity). When monitoring is off, a clear sensor cannot establish that the footage is complete. Motion and person detection can occur even when a recording is not saved. A camera that does not provide person detections cannot generate them through the integration.

## Live video and audio

Open the camera entity in Home Assistant or use a picture entity card with `camera_view: live`. Use the player's speaker button to mute and unmute. Some browsers require a user gesture before playing sound.

1. The browser sends an offer through Home Assistant. The integration authenticates to Akealens using the media grant. The browser can receive video and sound but cannot transmit microphone audio through this integration.
2. Akealens uses its [existing recorder feed](LIVE-STREAMING.md) and returns a WebRTC answer containing the configured LAN address. It strips client-supplied addresses. The browser initiates ICE connectivity checks to that address on UDP 8555.
3. Encrypted media flows from Akealens directly to the browser. The Home Assistant component handles signalling and never opens a camera connection. Video uses the configured recording profile at its original resolution and frame rate without re-encoding. The WebRTC player synchronizes audio and video. Playback depends on the camera sending compatible codecs, the browser decoder and network conditions. Each viewer adds network traffic.

Enable the Akealens video gateway and configure its LAN IPv4 address. On a separate VLAN or VPN, allow UDP 8555 from viewing devices to that address. Keep the private gateway API and RTSP ports closed. A web reverse proxy alone does not carry WebRTC media. The integration does not set up TURN or open public ports.

When native streaming is unavailable, Home Assistant can request still images and a low-rate JPEG preview, about one frame per second while viewed. These also require the recorder feed and gateway. If the browser cannot reach the advertised address, a live card may fail to connect. Check the route and firewall or use the snapshot view. Recordings use the authenticated Home Assistant web connection with byte ranges for seeking. Browser playback requests MP4. Native MOV can require [audio conversion](RECORDING.md#verify-the-actual-format). Each request requires media access.

**Need to speak through the camera?** The integration receives audio only. Use [talkback in Akealens](LIVE-STREAMING.md#speak-through-the-camera), which opens a separate microphone connection and checks the user's permission.

## Example automation

Change the entity IDs to the ones created by your installation. The contact asks Akealens to record when the door opens, even if the camera has yet to report motion. This needs **Control**. Omit the second action if you only want a recording. The image notification also needs **Media** and a configured mobile app.

```yaml
alias: Record the gate when the front door opens
triggers:
  - trigger: state
    entity_id: binary_sensor.front_door
    to: "on"
actions:
  - action: akealens.trigger_recording
    target:
      entity_id: button.gate_trigger_recording
    data:
      label: Front door
  - action: notify.mobile_app_my_phone
    data:
      title: Front door
      message: The front door opened.
      data:
        image: /api/camera_proxy/camera.gate
```

The image is fetched through the authenticated Home Assistant camera proxy and reflects the time of the request. If an exact snapshot at trigger time is required, use the Home Assistant `camera.snapshot` action with a protected destination approved for writes. Consider where the image and notification will be stored.

The recorder applies its existing pre-roll and post-roll when available. The label is saved with the recording. Use a nonblank, printable label of up to 64 characters. Overlapping triggers can share a single recording. Commands require an active recorder, are rate-limited and are never queued for replay after a network outage. A successful trigger is an acknowledgement of the request. Wait for publication before trying to play the recording.

### Events and playback

Use an **Event** trigger in the automation editor. Both events include `entry_id`, numeric `camera_id`, `camera` and `timestamp` (Unix seconds).

- `akealens_detection` reports the most recent new detection of each type, `motion` or `person`.
- `akealens_recording` includes `day`, `label` and `media_content_id` for a newly reported recording with media access. Use the ID directly with a compatible media player.

```yaml
alias: Play the new door recording
triggers:
  - trigger: event
    event_type: akealens_recording
    event_data:
      camera: Gate
      label: Front door
actions:
  - action: media_player.play_media
    target:
      entity_id: media_player.hall_display
    data:
      media_content_id: "{{ trigger.event.data.media_content_id }}"
      media_content_type: video/mp4
```

Use `entry_id` and `camera_id` when camera names can collide. Initial connection and reconnection establish a baseline without emitting historical events. Multiple changes between polls can be combined. For a specific trigger label in a shared recording, use the lookup action after publication.

```yaml
- action: akealens.find_recording
  target:
    entity_id: camera.gate
  data:
    label: Front door
  response_variable: recordings
- condition: template
  value_template: "{{ recordings['camera.gate'].found }}"
- action: media_player.play_media
  target:
    entity_id: media_player.hall_display
  data:
    media_content_id: "{{ recordings['camera.gate'].media_content_id }}"
    media_content_type: video/mp4
```

Lookup returns the latest match on the selected day, including its title and start time. The optional `day` uses `YYYY-MM-DD` in the camera site's time zone and defaults to today there. Check the returned start time if an older recording on the same day could have the same label. A media ID is an internal reference, not a public link. Let Home Assistant resolve it at playback time.

## Integration verification

[The standalone smoke test](../tests/home_assistant/smoke.py) runs Home Assistant Core with a temporary configuration, a loopback HTTP API fixture and a loopback HA server on port 18129. Run `python tests/home_assistant/smoke.py` from the repository root in an isolated Home Assistant environment with Core dependencies installed. Tested with Home Assistant Core 2026.12.3 on Python 3.14.11. The test covers config flow, invalid credentials, duplicate detection, sensors, events, actions, a snapshot, Media Browser resolution, authenticated byte-range playback, grant removal, reconnect behavior and unload. This fixture does not measure physical camera timing, decode actual video or test phone delivery.

The [live browser test](../tests/home_assistant/live.py) also requires Linux user and network namespaces, `ip`, FFmpeg with libx264, go2rtc, Playwright and Chromium. In the same environment run `GO2RTC=/absolute/path/to/go2rtc bash tests/home_assistant/live.sh`. A private network namespace isolates the temporary Home Assistant instance, gateway and viewer. The test uses a synthetic 640×360 H.264 stream at 15 fps with a PCMA test tone. It checks actual playback in the Home Assistant camera dialog, decoded audio, mute and unmute, PTZ denial for a read-only user and entity availability after revocation. It uses the Akealens SDP filters and an API fixture. It does not measure physical camera latency or lip sync.
