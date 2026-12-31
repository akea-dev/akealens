"""Run with Home Assistant Core in an isolated environment. No camera or LAN required."""

import asyncio
import shutil
import tempfile
from pathlib import Path

from datetime import timedelta

from aiohttp import ClientSession, web
from homeassistant.components.http.auth import async_sign_path
from homeassistant import bootstrap, runner
from homeassistant.components import media_source
from homeassistant.components.camera import StreamType, WebRTCAnswer, get_camera_from_entity_id
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError

CAMERA = {
    "id": 4, "name": "Gate", "media": True, "control": True, "online": True,
    "motion": True, "motion_at": 15, "recording": False, "person": False,
    "recorder_ok": True, "mode": "motion", "webrtc": True, "ptz": False,
}
OFFER = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=recvonly\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n"
ANSWER = OFFER.replace("recvonly", "sendonly")
CLIP = ".clip-4.signed"
LABEL = "Front door"
commands = []
position_requests = []


async def api(request):
    if request.headers.get("Authorization") != "Bearer private-token":
        raise web.HTTPUnauthorized
    endpoint = request.match_info["endpoint"]
    if endpoint == "state":
        return web.json_response({
            "id": "server-1", "name": "Basel", "storage_issue": False, "recording_loss": False,
            "cameras": [CAMERA],
        })
    if endpoint == "cameras/4/recordings":
        return web.json_response({"days": ["2026-12-01"], "clips": [{
            "id": CLIP, "title": "Recording", "start": 1, "triggers": [[15, LABEL]],
        }]})
    if endpoint == "cameras/4/snapshot":
        return web.Response(content_type="image/jpeg", body=b"JPEG")
    if endpoint == "cameras/4/webrtc":
        assert request.method == "POST" and await request.json() == {"sdp": OFFER}
        return web.json_response({"sdp": ANSWER})
    if endpoint == f"cameras/4/recordings/{CLIP}":
        assert request.headers["Range"] == "bytes=0-1"
        return web.Response(content_type="video/mp4", status=206, body=b"MP",
                            headers={"Content-Range": "bytes 0-1/3"})
    if endpoint == "cameras/4/position" and request.method == "POST":
        position_requests.append(await request.json())
        if not CAMERA.get("ptz_recall"):
            raise web.HTTPForbidden
        return web.json_response({"ok": True})
    if request.method == "POST":
        commands.append((endpoint, await request.json()))
        return web.json_response({})
    raise web.HTTPNotFound


async def check_presets(hass, entry):
    entity = "select.gate_camera_preset"

    async def refresh():
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

    async def recall(name):
        await hass.services.async_call(
            "select", "select_option", {"entity_id": entity, "option": name}, blocking=True,
        )

    # A move grant and visible preset names alone do not grant recall.
    assert hass.states.get(entity) is None
    CAMERA.update(ptz_recall=False, presets={"a1": "Driveway", "b2": "Garden"})
    await refresh()
    assert hass.states.get(entity) is None
    CAMERA.update(ptz=False, ptz_recall=True)
    await refresh()
    assert hass.states.get("button.gate_pan_left").state == "unavailable"
    assert hass.states.get("select.gate_recording_mode").state == "unavailable"
    assert hass.states.get(entity).attributes["options"] == ["Driveway", "Garden"]
    await recall("Garden")
    assert position_requests == [{"action": "recall", "preset": "b2"}]
    assert hass.states.get(entity).state == "unknown"

    # A revoke can reach the server before the next coordinator poll.
    CAMERA["ptz_recall"] = False
    try:
        await recall("Driveway")
    except HomeAssistantError:
        pass
    else:
        raise AssertionError("Server denied recall but Home Assistant reported success")
    assert position_requests[-1] == {"action": "recall", "preset": "a1"}
    await refresh()
    assert hass.states.get(entity).state == "unavailable"
    try:
        await recall("Garden")
    except HomeAssistantError:
        pass
    assert len(position_requests) == 2

    # A new grant must use the current mapping, even when a name was reused.
    CAMERA.update(ptz_recall=True, presets={"c3": "Garden"})
    await refresh()
    assert hass.states.get(entity).attributes["options"] == ["Garden"]
    await recall("Garden")
    assert position_requests[-1] == {"action": "recall", "preset": "c3"}
    CAMERA.pop("ptz_recall")
    CAMERA.pop("presets")
    await refresh()
    assert hass.states.get(entity).state == "unavailable"
    assert len(position_requests) == 3


async def check(hass, url):
    events = []
    recordings = []
    hass.bus.async_listen("akealens_recording", lambda event: recordings.append(event.data))
    hass.bus.async_listen("akealens_detection", lambda event: events.append(event.data))
    flow = await hass.config_entries.flow.async_init("akealens", context={"source": "user"})
    invalid = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"url": url, "token": "invalid"},
    )
    assert invalid["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"url": url, "token": "private-token"},
    )
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    assert not events
    CAMERA["motion_at"] = 20
    CAMERA["latest"] = {"epoch": 20, "id": CLIP, "day": "2026-12-01", "label": LABEL}
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(events) == 1 and events[0]["type"] == "motion"
    assert hass.states.get("binary_sensor.gate_motion").state == "on"
    await hass.services.async_call(
        "akealens", "trigger_recording", {"entity_id": "button.gate_trigger_recording", "label": LABEL},
        blocking=True,
    )
    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.gate_recording_mode", "option": "continuous"},
        blocking=True,
    )
    assert commands == [
        ("cameras/4/trigger", {"label": LABEL}), ("cameras/4/mode", {"mode": "continuous"}),
    ]
    for rule in ("inherit", "person", "all_motion"):
        CAMERA.update(rule=rule)
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        select = "select.gate_recording_mode"
        assert hass.states.get(select).state == rule
        await hass.services.async_call("select", "select_option",
            {"entity_id": select, "option": rule}, blocking=True)
        assert commands[-1] == ("cameras/4/mode", {"mode": rule})
    preview = get_camera_from_entity_id(hass, "camera.gate")
    assert preview.camera_capabilities.frontend_stream_types == {StreamType.WEB_RTC}
    assert not preview.camera_capabilities.two_way_audio
    messages = []
    await preview.async_handle_async_webrtc_offer(OFFER, "session", messages.append)
    assert messages == [WebRTCAnswer(ANSWER)]
    await preview.async_on_webrtc_candidate("session", None)
    preview.close_webrtc_session("session")
    assert hass.states.get("button.gate_pan_left") is None
    CAMERA.update(ptz=True, control=False, webrtc=False)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert not preview.camera_capabilities.frontend_stream_types
    assert await preview.async_camera_image() == b"JPEG"
    try:
        await preview.async_handle_async_webrtc_offer(OFFER, "session", messages.append)
    except HomeAssistantError:
        pass
    else:
        raise AssertionError("Stream advertised while disabled")
    for entity in ("pan_left", "pan_right", "tilt_up", "tilt_down"):
        await hass.services.async_call("button", "press", {"entity_id": "button.gate_" + entity}, blocking=True)
        assert commands[-1] == ("cameras/4/ptz", {"direction": entity.split("_")[1]})
    try:
        await hass.services.async_call(
            "akealens", "trigger_recording", {"entity_id": "button.gate_pan_left"}, blocking=True,
        )
    except HomeAssistantError:
        pass
    else:
        raise AssertionError("Recording action accepted on a movement button")
    await check_presets(hass, entry)
    found = await hass.services.async_call(
        "akealens", "find_recording", {"entity_id": "camera.gate", "label": LABEL},
        blocking=True, return_response=True,
    )
    root = await media_source.async_browse_media(hass, "media-source://akealens")
    camera = await media_source.async_browse_media(hass, root.children[0].media_content_id)
    day = await media_source.async_browse_media(hass, camera.children[0].media_content_id)
    media_id = day.children[0].media_content_id
    assert len(recordings) == 1 and recordings[0]["media_content_id"] == media_id
    assert found["camera.gate"]["media_content_id"] == media_id
    for invalid in ("..", "wrong/camera", "query?token", "clip#other"):
        try:
            await media_source.async_resolve_media(hass, media_id.removesuffix(CLIP) + invalid, None)
        except media_source.Unresolvable:
            continue
        raise AssertionError("Invalid media ID accepted")
    resolved = await media_source.async_resolve_media(hass, media_id, None)
    assert resolved.url.endswith("/4/" + CLIP) and "private-token" not in resolved.url
    signed = async_sign_path(hass, resolved.url, timedelta(minutes=1), use_content_user=True)
    local = "http://127.0.0.1:18129"
    async with ClientSession() as client:
        async with client.get(local + resolved.url) as response:
            assert response.status == 401
        async with client.get(local + signed, headers={"Range": "bytes=0-1"}) as response:
            assert response.status == 206 and await response.read() == b"MP"
        picture = hass.states.get("camera.gate").attributes["entity_picture"]
        async with client.get(local + picture) as response:
            assert response.status == 200 and await response.read() == b"JPEG"
        CAMERA.update(media=False, control=False, ptz=False)
        await entry.runtime_data.async_refresh()
        assert hass.states.get("camera.gate").state == "unavailable"
        assert hass.states.get("button.gate_trigger_recording").state == "unavailable"
        assert hass.states.get("button.gate_pan_left").state == "unavailable"
        async with client.get(local + signed) as response:
            assert response.status == 404
    CAMERA.update(media=True, control=True)
    entry.runtime_data.last_update_success = False
    CAMERA["motion_at"] = 30
    CAMERA["latest"]["epoch"] = 30
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(events) == len(recordings) == 1 and len(commands) == 9
    duplicate = await hass.config_entries.flow.async_init(
        "akealens", context={"source": "user"}, data={"url": url, "token": "private-token"},
    )
    assert duplicate["reason"] == "already_configured"
    revised = await hass.config_entries.flow.async_init(
        "akealens", context={"source": "reconfigure", "entry_id": entry.entry_id},
        data={"url": url, "token": "private-token"},
    )
    assert revised["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)
    print("Akealens Home Assistant smoke test passed")


async def main(folder):
    app = web.Application()
    app.router.add_route("*", "/api/ha/v1/{endpoint:.*}", api)
    server = web.AppRunner(app)
    await server.setup()
    await web.TCPSite(server, "127.0.0.1", 0).start()
    url = f"http://127.0.0.1:{server.addresses[0][1]}"
    hass = await bootstrap.async_setup_hass(runner.RuntimeConfig(folder, skip_pip=True))
    try:
        await hass.async_start()
        await check(hass, url)
    finally:
        await hass.async_stop(force=True)
        await server.cleanup()


def setup(folder):
    path = Path(folder)
    shutil.copytree(Path(__file__).resolve().parents[2] / "custom_components" / "akealens",
                    path / "custom_components" / "akealens", ignore=shutil.ignore_patterns("__pycache__"))
    (path / "configuration.yaml").write_text(
        "homeassistant:\n  name: Test\n  latitude: 0\n  longitude: 0\n  elevation: 0\n"
        "  time_zone: UTC\n  country: CH\nhttp:\n  server_host: 127.0.0.1\n"
        "  server_port: 18129\nwebsocket_api:\nmedia_source:\n"
    )


async def run():
    folder = tempfile.TemporaryDirectory()
    try:
        await asyncio.to_thread(setup, folder.name)
        await main(folder.name)
    finally:
        await asyncio.to_thread(folder.cleanup)


if __name__ == "__main__":
    asyncio.run(run(), loop_factory=runner.create_event_loop)
