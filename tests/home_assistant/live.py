"""Exercise native camera streaming in the authenticated HA frontend, in a private netns."""

import asyncio
import json
import os
import sys
from pathlib import Path
import tempfile
import time

from aiohttp import ClientSession, web
from homeassistant import bootstrap, runner
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_READ_ONLY
from playwright.async_api import async_playwright

from smoke import CAMERA, api, commands, setup

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'source'))
from akealens.federation import local_offer, gateway_answer

ORIGIN = "http://127.0.0.1:18129"


def configure(folder):
    setup(folder)
    config = Path(folder)
    (config / ".storage").mkdir(exist_ok=True)
    (config / ".storage/onboarding").write_text(json.dumps({
        "version": 4, "minor_version": 1, "key": "onboarding",
        "data": {"done": ["user", "core_config", "analytics", "integration"]},
    }))
    gateway = config / "gateway.yaml"
    gateway.write_text(json.dumps({
        "api": {"listen": "127.0.0.1:21984"},
        "rtsp": {"listen": "127.0.0.1:21554"},
        "webrtc": {"listen": "10.55.0.1:21555", "candidates": ["10.55.0.1:21555"], "ice_servers": []},
        "streams": {"fixture": None}, "log": {"level": "warn"},
    }))


async def offer(request):
    if request.headers.get("Authorization") != "Bearer private-token" or not CAMERA["media"]:
        raise web.HTTPForbidden
    sdp = (await request.json())["sdp"]
    assert sdp.index("m=audio") < sdp.index("m=video") and sdp.count("a=recvonly") == 2
    async with ClientSession() as client:
        async with client.post("http://127.0.0.1:21984/api/webrtc?src=fixture",
                               data=local_offer(sdp), headers={"Content-Type": "application/sdp"}) as response:
            response.raise_for_status()
            return web.json_response({"sdp": gateway_answer(await response.text(), "10.55.0.1", 21555)})


async def browser_check(hass, entry):
    await hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
    viewer = await hass.auth.async_create_user("Viewer", group_ids=[GROUP_ID_READ_ONLY])
    token = await hass.auth.async_create_refresh_token(viewer, client_id=ORIGIN + "/")
    tokens = {
        "hassUrl": ORIGIN, "clientId": ORIGIN + "/", "access_token": hass.auth.async_create_access_token(token),
        "token_type": "Bearer", "expires_in": 1800, "expires": int(time.time() * 1000) + 1800000,
    }

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        page = await browser.new_page()
        page.set_default_timeout(15000)
        await page.add_init_script("localStorage.setItem('hassTokens', " + json.dumps(json.dumps(tokens)) + ");")
        await page.goto(ORIGIN)
        try:
            await page.wait_for_function("!!document.querySelector('home-assistant')?.hass?.states?.['camera.gate']")
            await page.evaluate("""() => document.querySelector('home-assistant').dispatchEvent(
                new CustomEvent('hass-more-info', {detail:{entityId:'camera.gate'}, bubbles:true, composed:true})
            )""")
            video = page.locator("video").last
            await video.wait_for(state="attached")

            for _ in range(100):
                if await video.evaluate("node => node.videoWidth > 0"):
                    break
                await asyncio.sleep(0.1)
            assert await video.evaluate("node => node.videoWidth === 640 && node.videoHeight === 360")
            assert await video.evaluate("n => n.srcObject.getAudioTracks().some(t=>t.readyState==='live')")
            # Sample decoded audio without requesting a microphone or routing the analyser to a speaker.
            amplitude = await video.evaluate("""async video => {
                const context = new AudioContext();
                const analyser = context.createAnalyser();
                const source = context.createMediaStreamSource(video.srcObject);
                source.connect(analyser);
                await context.resume();
                await new Promise(resolve => setTimeout(resolve, 400));
                const samples = new Float32Array(analyser.fftSize);
                analyser.getFloatTimeDomainData(samples);
                await context.close();
                return Math.max(...samples);
            }""")
            assert amplitude > 0.01, amplitude
            # Exercise the real HA player buttons, including autoplay-muted clients.
            if await video.evaluate("n => n.muted"):
                await page.get_by_role("button", name="Unmute", exact=True).first.click()
            await page.get_by_role("button", name="Mute", exact=True).first.click()
            assert await video.evaluate("n => n.muted")
            first = await video.evaluate("n=>n.getVideoPlaybackQuality().totalVideoFrames")
            await asyncio.sleep(2)
            frames = await video.evaluate("n=>n.getVideoPlaybackQuality().totalVideoFrames") - first
            await page.get_by_role("button", name="Unmute", exact=True).first.click()
            assert not await video.evaluate("n=>n.muted")
            assert 19 <= frames <= 42, frames
            print(f"HA WebRTC 640x360, {frames} frames in 2s, audio {amplitude:.2f} + mute/unmute OK")
            denied = await page.evaluate("""async () => {
                const hass = document.querySelector('home-assistant').hass;
                if (hass.user.is_admin || !hass.states['button.gate_pan_left']) return false;
                try {
                    await hass.callWS({type:'call_service', domain:'button', service:'press',
                        service_data:{entity_id:'button.gate_pan_left'}});
                } catch (err) { return err.message; }
                return false;
            }""")
            assert denied and "unauthorized" in denied.lower() and not commands, denied
            CAMERA.update(media=False, ptz=False)
            await entry.runtime_data.async_refresh()
            await page.wait_for_function("""() =>
                ['camera.gate', 'button.gate_pan_left'].every(id =>
                    document.querySelector('home-assistant').hass.states[id].state === 'unavailable')""")
            print("HA read-only PTZ denial and Akealens revocation OK")
        finally:
            await browser.close()


async def run():
    assert os.readlink("/proc/self/ns/net") != os.environ["LAB_PARENT"]
    folder = tempfile.TemporaryDirectory()
    processes = []
    server = None
    hass = None
    try:
        await asyncio.to_thread(configure, folder.name)
        processes.append(await asyncio.create_subprocess_exec(
            os.environ["GO2RTC"], "-config", "gateway.yaml", cwd=folder.name))
        await asyncio.sleep(0.5)
        processes.append(await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error", "-re", "-f", "lavfi",
            "-i", "testsrc2=size=640x360:rate=15", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=8000",
            "-c:v", "libx264", "-threads", "2", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            "-profile:v", "baseline", "-g", "15", "-tune", "zerolatency", "-c:a", "pcm_alaw",
            "-f", "rtsp", "-rtsp_transport", "tcp", "rtsp://127.0.0.1:21554/fixture"))
        CAMERA.update(ptz=True)
        app = web.Application()
        app.router.add_post("/api/ha/v1/cameras/4/webrtc", offer)
        app.router.add_route("*", "/api/ha/v1/{endpoint:.*}", api)
        server = web.AppRunner(app)
        await server.setup()
        await web.TCPSite(server, "127.0.0.1", 0).start()
        url = f"http://127.0.0.1:{server.addresses[0][1]}"
        hass = await bootstrap.async_setup_hass(runner.RuntimeConfig(folder.name, skip_pip=True))
        await hass.async_start()

        result = await hass.config_entries.flow.async_init(
            "akealens", context={"source": "user"}, data={"url": url, "token": "private-token"})
        await hass.async_block_till_done()

        await browser_check(hass, result["result"])
    finally:
        if hass:
            await hass.async_stop(force=True)
        if server:
            await server.cleanup()
        for process in reversed(processes):
            if process.returncode is None:
                process.terminate()
                await process.wait()
        await asyncio.to_thread(folder.cleanup)


if __name__ == "__main__":
    asyncio.run(run(), loop_factory=runner.create_event_loop)
