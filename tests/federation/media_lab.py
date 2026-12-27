"""Two private go2rtc processes and a Chromium viewer. No cameras required."""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from aiohttp import ClientSession, web
from playwright.async_api import async_playwright

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "source"))
from akealens.federation import gateway_answer, gateway_offer

EDGE = "http://127.0.0.1:21984"
BASE = "http://127.0.0.1:21985"


class Speaker:
    """An RTSP fixture advertising a PCMA backchannel over interleaved TCP."""

    def __init__(self):
        self.packets = 0

    async def client(self, reader, writer):
        try:
            while first := await reader.read(1):
                if first == b"$":
                    frame = await reader.readexactly(3)
                    buf = await reader.readexactly(int.from_bytes(frame[1:], "big"))
                    if frame[0] == 0 and len(buf) > 12 and buf[1] & 127 == 8:
                        self.packets += 1
                    continue
                lines = (
                    (first + await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
                )
                seq = next(l for l in lines if l.lower().startswith("cseq:"))
                header = [
                    seq,
                    "Session: test",
                    "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN",
                ]
                data = ""
                if lines[0].startswith("DESCRIBE"):
                    header.append("Content-Type: application/sdp")
                    data = (
                        "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=speaker\r\nt=0 0\r\n"
                        "m=audio 0 RTP/AVP 8\r\na=rtpmap:8 PCMA/8000\r\na=sendonly\r\na=control:trackID=0\r\n"
                    )
                if lines[0].startswith("SETUP"):
                    header.append("Transport: RTP/AVP/TCP;unicast;interleaved=0-1")
                header.append(f"Content-Length: {len(data)}")
                writer.write(
                    (
                        "RTSP/1.0 200 OK\r\n" + "\r\n".join(header) + "\r\n\r\n" + data
                    ).encode()
                )
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()


async def main():
    assert os.readlink("/proc/self/ns/net") != os.environ["LAB_PARENT"]
    procs = []
    tmp = tempfile.TemporaryDirectory()
    async with ClientSession() as session:

        async def api(site, path, *, data=None, **params):
            method = "POST" if data else "GET"
            async with session.request(
                method,
                site + "/api/" + path,
                params=params,
                headers={"Content-Type": "application/sdp"},
                data=data,
            ) as r:
                body = await r.text()
                if r.status >= 400:
                    raise RuntimeError((site, path, r.status, body[:100]))
                return body

        async def exchange(offer, talk=False):
            sdp = gateway_offer(offer, talk=talk)
            answer = await api(
                EDGE, "webrtc", src="speaker" if talk else "fixture", data=sdp
            )
            return gateway_answer(answer, "10.55.0.1", 21555)

        async def whep(request):
            return web.Response(
                text=await exchange(await request.text()),
                content_type="application/sdp",
            )

        async def ws(request):
            sock = web.WebSocketResponse()
            await sock.prepare(request)
            offer = await sock.receive_json()
            assert offer["type"] == "webrtc/offer"
            answer = await exchange(offer["value"], True)
            await sock.send_json({"type": "webrtc/answer", "value": answer})
            async for _ in sock:
                pass
            return sock

        app = web.Application()
        app.router.add_post("/live", whep)
        app.router.add_get("/duplex", ws)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 21986).start()
        sink = Speaker()
        server = await asyncio.start_server(sink.client, "127.0.0.1", 21559)

        async def signal(req):
            return await api(BASE, "webrtc", src=req["source"], data=req["offer"])

        async def spawn(*args):
            proc = await asyncio.create_subprocess_exec(*args, cwd=tmp.name)
            procs.append(proc)

        try:
            for n, streams in enumerate(
                [
                    {"fixture": None, "speaker": "rtsp://127.0.0.1:21559/speaker"},
                    {
                        "live": "webrtc:http://127.0.0.1:21986/live",
                        "duplex": "webrtc:ws://127.0.0.1:21986/duplex",
                    },
                ]
            ):
                cfg = {
                    "api": {"listen": f"127.0.0.1:{21984 + n}"},
                    "rtsp": {"listen": f"127.0.0.1:{21554 + n * 10}"},
                    "webrtc": {
                        "listen": f"10.55.0.1:{21555 + n}",
                        "candidates": [f"10.55.0.1:{21555 + n}"],
                        "ice_servers": [],
                    },
                    "streams": streams,
                    "log": {"level": "warn"},
                }
                file = Path(tmp.name) / f"g{n}.yaml"
                file.write_text(json.dumps(cfg))
                await spawn(os.environ["GO2RTC"], "-config", str(file))
            await asyncio.sleep(0.5)
            await spawn(
                "ffmpeg",
                "-nostdin",
                "-loglevel",
                "error",
                "-re",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=640x360:rate=15",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=8000:cl=mono",
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-pix_fmt",
                "yuv420p",
                "-preset",
                "ultrafast",
                "-profile:v",
                "baseline",
                "-g",
                "15",
                "-tune",
                "zerolatency",
                "-c:a",
                "pcm_alaw",
                "-f",
                "rtsp",
                "-rtsp_transport",
                "tcp",
                "rtsp://127.0.0.1:21554/fixture",
            )
            await asyncio.sleep(1)
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(
                    args=["--autoplay-policy=no-user-gesture-required"]
                )
                page = await browser.new_page()
                await page.expose_function("signal", signal)

                for source in sys.argv[1:] or ["live", "duplex"]:
                    if source == "duplex":
                        result = await page.evaluate(
                            (HERE / "viewer.js").read_text(),
                            {"source": source, "talk": True, "seconds": 3},
                        )
                        print("sender", result)
                        assert result["state"] == "connected"
                        assert sink.packets > 5
                        print("speaker PCMA packets", sink.packets)
                        continue
                    for i in range(2):
                        result = await page.evaluate(
                            (HERE / "viewer.js").read_text(),
                            {"id": str(i), "source": source, "seconds": 2},
                        )
                        print(source, i, result)
                        assert result["width"] and result["state"] == "connected"
                        assert {
                            row["codec"].lower()
                            for row in result["tracks"]
                            if row["packets"] > 0
                        } >= {"video/h264", "audio/pcma"}
                    info = json.loads(await api(BASE, "streams", src=source))
                    print(
                        "upstreams",
                        len(info["producers"]),
                        "viewers",
                        len(info["consumers"]),
                    )
                    assert len(info["producers"]) == 1 and len(info["consumers"]) == 2
                    await page.evaluate("Object.values(peers).forEach(pc=>pc.close())")
                    await asyncio.sleep(2)
                    idle = json.loads(await api(BASE, "streams", src=source))
                    assert not idle.get("consumers") and not any(
                        x.get("recv") for x in idle.get("producers") or []
                    )
                await browser.close()
        finally:
            for proc in reversed(procs):
                if proc.returncode is None:
                    proc.terminate()
                    await proc.wait()
            server.close()
            await runner.cleanup()
            tmp.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
