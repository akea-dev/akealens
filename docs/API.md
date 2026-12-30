# API and trust boundaries

[All guides](README.md) · [Architecture](ARCHITECTURE.md) · [Home Assistant](HOME-ASSISTANT.md) · [Federation](FEDERATION.md)

This is a map of the integration paths in the 1.1.0 development tree. The [1.0.0 Home Assistant integration](https://github.com/akea-dev/akealens/tree/v1.0.0/custom_components/akealens) and [1.0.0 Federation guide](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/FEDERATION.md) describe the published feature set. Both generations use v1 paths. Check peer capabilities and use a matching component when upgrading.

| Caller | Boundary | Authorization |
| --- | --- | --- |
| Container health check | `GET /healthz` | Minimal HTTP/SQLite check. Returns 200 on success or 503 on a database error. It does not test cameras or media. |
| Web browser | Application pages and associated routes | Signed-in session, current role and camera grants. Browser writes require CSRF protection. |
| Home Assistant | `/api/ha/v1` | Dedicated bearer token, active administrator owner, selected local cameras and separate scopes |
| A paired recorder | `POST /api/federation/v1` | Private HTTPS, short-lived pairing flow, then authenticated peer requests within the confirmed scope |
| Camera | ONVIF notification receiver on TCP 8081 by default | Camera subscription and callback handled by the worker. Keep this listener on the private camera network. |

The browser routes belong to the matching version of the web UI. Use the [matching Home Assistant component](../custom_components/akealens) for supported automation. Keep go2rtc management and the internal RTSP listener on loopback. Do not expose them as integration endpoints.

## Home Assistant requests

[Grant access](HOME-ASSISTANT.md#connect-an-installation) to the minimum set of cameras and actions. The header is `Authorization: Bearer <integration-token>`. Keep the token out of URLs, dashboards, reports and shell history. Use a direct HTTPS origin with a trusted certificate. The [component client](../custom_components/akealens/api.py) does not follow redirects.

The following paths are relative to `/api/ha/v1`. Use the local numeric `{id}` returned for this installation. Federation cameras are excluded. Send POST bodies as JSON with `Content-Type: application/json`.

| Request | Grant | Data and result |
| --- | --- | --- |
| `GET /state` | Monitor | Returns installation status and authorized cameras. Media and PTZ fields depend on additional grants. The component polls once per installation every five seconds. |
| `GET /cameras/{id}/snapshot` | Media | JPEG from the recorder feed. A recent frame can be reused. |
| `GET /cameras/{id}/recordings?day=YYYY-MM-DD` | Media | Returns `day`, `days`, `timezone` and `clips`. Omit the date to discover available days. Each clip carries an opaque `id`. |
| `GET /cameras/{id}/recordings/{clip}` | Media | Use the returned clip ID unchanged. Supports byte ranges and requests compatible MP4 playback even for a native MOV. |
| `POST /cameras/{id}/webrtc` | Media | Browser SDP offer in `sdp`, answer in `sdp`. Receive-only. The browser also needs the [direct media route](HOME-ASSISTANT.md#live-video-and-audio). |
| `POST /cameras/{id}/trigger` | Control | Optional printable, non-blank `label` of up to 64 characters. Acceptance queues an event in the running recorder. Check publication separately. |
| `POST /cameras/{id}/mode` | Control | Change a camera's recording policy. See the version differences below. |
| `POST /cameras/{id}/ptz` | PTZ | One bounded movement with `direction` set to `left`, `right`, `up` or `down`. |
| `POST /cameras/{id}/position` | Action-specific PTZ scopes, 1.1.0 | String-valued fields. Request state before selecting a preset or making a change. |

### Recording mode compatibility

- **1.0.0** accepts `{"mode":"continuous"}` and `{"mode":"motion"}`. Writing back `motion` can replace a people-only or inherited setting. Avoid writing a status value back as a command.
- **1.1.0 development** adds `inherit`, `all_motion` and `person`. The legacy `motion` command keeps the current event policy or restores the prior one after continuous mode. The site-wide continuous policy takes precedence. Read `rule` for the saved choice (`inherit`, `all_motion`, `person` or `continuous`) and `effective_rule` for the active policy (`IsMotion`, `IsPeople` or `Continuous`). The fields use different names even when the policies agree.

### Position example for 1.1.0

With an appropriate PTZ grant, send `{"action":"state"}` to the position endpoint. A caller with Recall presets can then send `{"action":"recall","preset":"<key-from-state>"}`. The latter moves the physical camera. Preview images additionally require Media. Configuration changes and patrol commands require the current revision as a **string**. Re-read the state after a conflict and review what changed before proceeding.

The web role matrix and Home Assistant grants are independent. In particular, granting recording Control does not grant PTZ. The component exposes a subset of the protocol as entities. See the [server routes](../source/akealens/home_assistant.py), [recording policy adapter](../source/akealens/ha_monitor.py), [PTZ actions](../source/akealens/ptz_control.py) and [integration tests](../tests/test_home_assistant.py).

## Verify an automation

For a door sensor, first confirm that the camera appears in `GET /state`. Use a camera with an active recorder. With Control granted, the [Home Assistant trigger action](HOME-ASSISTANT.md) can send `{"label":"Front door opened"}` to the trigger route. A successful response confirms acceptance only. Allow for post-roll, file completion and indexing. With Media granted, check the recording list for the correct local day and play the resulting clip. If it is missing, [trace that event](TROUBLESHOOTING.md#follow-a-missing-event) before changing permissions or repeating the trigger.

## Federation requests

Use the [pairing workflow](FEDERATION.md#pair-two-installations). This is a recorder-to-recorder protocol. A browser session or Home Assistant token cannot stand in for a pairing.

1. The proxy forwards POST, body length, original scheme and Authorization to the [camera site's receiver](../source/akealens/federation_sites.py). The receiver requires HTTPS, JSON, a positive request length up to 120,000 bytes and API version 1. [Transport validation](../source/akealens/federation_transport.py) restricts peer destinations.
2. Identification and pairing use a temporary code. Updated sites confirm the pairing with a signed acknowledgement. Subsequent requests are signed, time-limited and checked for replay. Synchronize both clocks.
3. The controller checks the signed-in user's role. The camera site verifies the active pairing and [allowed scope](../source/akealens/federation_modes.py). Inventory, [live media](../source/akealens/federation_live.py), [PTZ](../source/akealens/federation_ptz.py), [archive](../source/akealens/federation_archive.py) and [recording changes](../source/akealens/federation_recordings.py) have separate checks.
4. Managed administration uses [defined camera operations](../source/akealens/managed_edge.py) and [site defaults](../source/akealens/managed_defaults.py). The camera site validates revisions and executes device operations. Check the original operation's result after a lost reply. Never repeat an uncertain restart, deletion or camera creation automatically.

## Handling errors

Check which interface issued the response. An HTTP 401 on the Home Assistant route indicates an invalid or inactive token. A 403 can indicate inadequate scope or, on Federation, an untrusted route or peer. A 409 can indicate stale state, incompatible versions or an unavailable camera. A 429 calls for backing off. On 503 check the relevant worker, media or private network path. Avoid retrying a command simply because a response was lost.

Keep diagnostic evidence private. For a public report, state the route family, build, role or scope, status, expected behavior and sanitized outcome. Omit headers, cookies, tokens, addresses, signed links, SDP, request bodies and media. [Report suspected vulnerabilities privately](../SECURITY.md).
