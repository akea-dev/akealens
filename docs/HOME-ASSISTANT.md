# Home Assistant

Akealens can share selected local cameras with Home Assistant over the existing web port. Recording runs independently. Home Assistant polls one endpoint per installation every five seconds and requests images and recordings on demand. It needs network access to the Akealens web address. No camera credentials, direct camera connections, MQTT broker, extra ports or cloud account are required.

## Connect an installation

1. In Akealens, sign in as an administrator and open **Settings → Home Assistant**. Select **Monitor** for each local camera you wish to share. Add **Control** and **Media** independently where needed. Create the token and copy it now. It is displayed only once.
2. From the matching Akealens release, copy the entire [`custom_components/akealens`](../custom_components/akealens) directory into the Home Assistant configuration directory. The resulting file should be `/config/custom_components/akealens/manifest.json` on a standard container installation. Restart Home Assistant after installing or updating these files.
3. In Home Assistant go to **Settings → Devices & services → Add integration → Akealens**. Enter the server's base URL, such as `https://nvr.example.net`, and the dedicated token. Use the actual destination URL. Requests do not follow redirects.
4. Home Assistant creates the recorder device and discovers all authorized cameras. Changes to camera grants appear on later polls. Repeat with another base URL and token for each independent Akealens site. Federation cameras are not re-exported.

Use HTTPS with a certificate trusted by the Home Assistant host. Plain HTTP sends the token and media in clear text and is appropriate only within a trusted, isolated network or protected tunnel. A reverse proxy must forward the Authorization header and support Range requests. Do not publish camera, gateway or recorder ports.

Akealens stores a digest of one active integration token per installation. Home Assistant stores the actual bearer token in its config entry. Protect its configuration and backups. Never put the token in a dashboard, URL, notification, automation or debug report. Treat Home Assistant and anyone with access to its devices, playback and automations as trusted within the granted scopes. The grant represents Home Assistant as a whole. It does not map individual Home Assistant users to Akealens accounts.

To replace a lost or disclosed token, rotate it in Akealens and use **Reconfigure** or the authentication repair in Home Assistant. Revocation takes effect at the server. A change to the owning administrator's authentication version also invalidates the grant. After an Akealens restore, create a new grant and add the restored server again if its identity changed.

## What each permission provides

| Grant | Home Assistant entities and actions |
| --- | --- |
| Monitor | Server connectivity, storage issues, recording loss for selected cameras, camera connection, recorder connection, recording state, motion and person sensors where available. |
| Control | Recording trigger button, `akealens.trigger_recording` with an optional label and a recording mode selector for motion or continuous recording. The site-wide continuous policy takes precedence. |
| Media | Camera entity, snapshots, on-demand live preview, recording events, `akealens.find_recording` and **Media → Akealens → camera → day → recording**. |

A camera card can request fresh JPEGs through Home Assistant. The preview uses approximately one frame per second while viewed, subject to camera keyframe timing and server load. It requires the Akealens video gateway. This implementation does not offer audio, talkback, PTZ, privacy controls or full-rate HA streaming. Keep frequently refreshed dashboard cards to a minimum on small hosts. MP4 playback streams via Home Assistant with byte ranges for seeking, without re-encoding. A media reference requires an authorized, available camera at playback time.

Use the server connection sensor for an outage alert. Other entities can become unavailable when the server is offline. Recording loss uses the recorder's confirmed loss evidence. Motion and person detection can occur even when a recording is not saved. A camera that does not provide person detections cannot generate them through the integration.

## Example automation

Change the entity IDs to the ones created by your installation. In this example a contact asks Akealens to record even when camera motion has not fired.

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

The image is fetched through the authenticated Home Assistant camera proxy and reflects the time of the request. The notification example needs the companion app and media access. If an exact snapshot at trigger time is required, use the Home Assistant `camera.snapshot` action with a protected destination approved for writes. Consider where the image and notification will be stored.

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
