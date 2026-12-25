"""Local RTSP/TCP VFR experiment. No camera access, audio or external services."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "source"))
from akealens_recorder import ffmpeg_cmd
from mp4_coverage import segment_profile


def ticks(mode, duration):
    """Milliseconds on the camera clock. The transition starts at 8 s."""
    t = 0
    while t < duration * 1000:
        yield t
        if mode == "switch":
            t += min(12000 - t % 12000, 40 if t % 12000 < 6000 else 60)
            continue
        if mode == "stable":
            step = 40
        elif mode == "cycle":
            step = 60 if (t // 30000) % 2 else 40
        elif t < 3000:
            step = 40
        elif t < 6000:
            step = {0: 40, 40: 60, 100: 50, 150: 38, 188: 62}[t % 250]
        elif t < 8000:
            step = min(60, 8000 - t)
        elif mode == "burst4" and t == 8180:
            step = 2048
        elif mode == "sparse" and t < 10000:
            step = 500
        elif t >= 12000 and mode == "reverse":
            step = 40
        else:
            step = 60
        t += step


def split(data):
    return [v for v in re.split(b"\x00\x00\x00?\x01", data) if v]


def digest(nal):
    return sha256(nal.rstrip(b"\0")).digest()


def encode(mode, duration):
    axis = list(ticks(mode, duration))
    raw = bytearray()
    for i, t in enumerate(axis):
        if mode == "switch":
            t %= 12000
        y = (
            (i % 180 + 32)
            if mode in ("cycle", "stable")
            else (
                180
                if t < 3000 or (mode == "reverse" and t >= 12000)
                else 40 + (i * 71 % 180)
                if t < 6000
                else 16
                if t < 8000
                else 78
            )
        )
        plane = bytearray([y]) * (128 * 96)
        if mode not in ("stable", "cycle") and 7800 <= t < 8150:
            for k in range(0, len(plane), 32):
                plane[k : k + 32] = sha256(str((i, k)).encode()).digest()
        x = i % 116
        for row in range(32, 48):
            plane[row * 128 + x : row * 128 + x + 12] = bytes([235]) * 12
        raw.extend(plane)
        raw.extend(bytes([128 if t >= 8000 else 110]) * 6144)
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "yuv420p",
        "-s",
        "128x96",
        "-r",
        "25",
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-threads",
        "1",
        "-preset",
        "ultrafast",
        "-x264-params",
        "aud=1:repeat-headers=1:scenecut=0:bframes=0:slice-max-size=1100",
        "-g",
        "85" if mode == "gop" else "50",
        "-f",
        "h264",
        "-",
    ]
    units = []
    for nal in split(subprocess.check_output(cmd, input=raw)):
        if nal[0] & 31 == 9:
            units.append([])
        units[-1].append(nal)
    assert len(units) == len(axis)
    return list(zip(axis, units))


def serve(sock, frames, mode, ms):
    """One client. Interleaved H.264 single-NAL packets and explicit 90 kHz RTP clock."""
    with sock.accept()[0] as conn, conn.makefile("rb") as f:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        while True:
            line = f.readline()
            if not line:
                raise EOFError
            headers = {}
            while h := f.readline().strip():
                name, value = h.decode().split(":", 1)
                headers[name.lower()] = value.strip()
            body = extra = ""
            if line.startswith(b"OPTIONS"):
                extra = "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n"
            elif line.startswith(b"DESCRIBE"):
                extra = "Content-Type: application/sdp\r\n"
                body = (
                    "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=test\r\nt=0 0\r\n"
                    "m=video 0 RTP/AVP 96\r\nc=IN IP4 127.0.0.1\r\n"
                    "a=rtpmap:96 H264/90000\r\na=fmtp:96 packetization-mode=1\r\n"
                    "a=control:trackID=0\r\n"
                )
            elif line.startswith(b"SETUP"):
                extra = "Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n"
            conn.sendall(
                (
                    f"RTSP/1.0 200 OK\r\nCSeq: {headers['cseq']}\r\n"
                    f"Session: 1234;timeout=300\r\n{extra}Content-Length: {len(body)}\r\n\r\n{body}"
                ).encode()
            )
            if line.startswith(b"PLAY"):
                break
        start = time.monotonic()
        seq = 0
        sent = []
        try:
            for t, unit in frames:
                if mode == "loss" and 8000 <= t < 8000 + ms:
                    continue
                due = max(t, 8000 + ms) if mode == "delay" and t >= 8000 else t
                time.sleep(max(0, start + due / 1000 - time.monotonic()))
                stamp = t + (
                    dict(reset=-8000, jump=ms).get(mode, 0) if t >= 8000 else 0
                )
                for i, nal in enumerate(unit):
                    if mode == "corrupt" and t == 8000 and nal[0] & 31 in (1, 5):
                        nal = nal[:2]
                    header = struct.pack(
                        "!BBHII",
                        128,
                        96 + 128 * (i == len(unit) - 1),
                        seq % 65536,
                        stamp * 90,
                        1234,
                    )
                    conn.sendall(
                        b"$\0" + struct.pack("!H", len(nal) + 12) + header + nal
                    )
                    seq += 1
                sent.append(time.monotonic() - start)
        except OSError:
            pass
        time.sleep(0.15)
        return sent


def measure(case):
    mode, ms, native, duration = case
    frames = encode(mode, duration)
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        sock = stack.enter_context(socket.socket())
        sock.settimeout(10)
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        pool = stack.enter_context(ThreadPoolExecutor(1))
        task = pool.submit(serve, sock, frames, mode, ms)
        ctx = SimpleNamespace(
            name="test",
            rtsp_url=lambda: f"rtsp://127.0.0.1:{sock.getsockname()[1]}/test",
        )
        cmd = ffmpeg_cmd(ctx, root, 5)
        cmd[cmd.index("-use_wallclock_as_timestamps") + 1] = "0" if native else "1"
        cmd[-1:-1] = ["-segment_list", "pipe:1", "-segment_list_type", "csv"]
        cmd[cmd.index("-loglevel") + 1] = "info"
        cmd[1:1] = ["-debug_ts", "-nostats"]
        result = subprocess.run(cmd, capture_output=True, timeout=duration + 25)
        sent = task.result()
        paths = sorted(root.glob("*.mp4"))
        profiles = [segment_profile(p) for p in paths]
        stored = []
        bad = decoded = 0
        for p in paths:
            data = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    p,
                    "-c",
                    "copy",
                    "-bsf:v",
                    "h264_mp4toannexb",
                    "-f",
                    "h264",
                    "-",
                ],
                capture_output=True,
            )
            stored.extend(digest(n) for n in split(data.stdout) if n[0] & 31 in (1, 5))
            probe = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v",
                    "-count_frames",
                    "-show_entries",
                    "stream=nb_read_frames",
                    "-of",
                    "json",
                    p,
                ],
                capture_output=True,
            )
            for stream in json.loads(probe.stdout or b"{}").get("streams", []):
                decoded += int(stream.get("nb_read_frames", 0))
            bad += bool(probe.stderr or probe.returncode)
        expected = [
            digest(n)
            for t, u in frames
            if not (mode == "loss" and 8000 <= t < 8000 + ms)
            for n in u
            if n[0] & 31 in (1, 5)
        ]
        csv = [line.split(",") for line in result.stdout.decode().splitlines()]
        gaps = [
            float(b[1]) - float(a[1]) - p.duration
            for a, b, p in zip(csv, csv[1:], profiles)
            if p
        ]
        row = dict(
            mode=mode,
            ms=ms,
            native=native,
            generated=len(frames),
            sent=len(sent),
            demux=len(re.findall(rb"demuxer -> .*?type:video", result.stderr)),
            decoded=decoded,
            stored=sum(p.samples for p in profiles if p),
            same_vcl=stored == expected,
            send_gap=round(max((b - a for a, b in zip(sent, sent[1:])), default=0), 3),
            longest=round(max((p.longest for p in profiles if p), default=0), 4),
            media=round(sum(p.duration for p in profiles if p), 3),
            join_gap=round(max(gaps, default=0), 4),
            files=len(paths),
            bad=bad,
            status=result.returncode,
            error=" | ".join(
                s
                for s in result.stderr.decode().splitlines()
                if "timed out" in s or "Invalid" in s
            )[-120:],
        )
        print(json.dumps(row), flush=True)
        return row


if __name__ == "__main__":
    cases = [
        (m, 2000, n, 16)
        for m in (
            "sparse",
            "delay",
            "loss",
            "jump",
            "reset",
            "corrupt",
            "gop",
            "reverse",
        )
        for n in (False, True)
    ]
    if "pair" in sys.argv:
        cases = [(m, 0, False, 150) for m in ("stable", "cycle", "switch")]
    elif "matrix" in sys.argv:
        cases = [
            (m, d, False, 14 + d / 1000)
            for d in (100, 250, 500, 1000, 2000, 3000, 5000, 10000, 15000, 30000)
            for m in ("delay", "loss")
        ]
    elif "incident" in sys.argv:
        cases = [
            (m, 2028 if m == "delay" else 2048, n, 16)
            for m in ("burst4", "delay")
            for n in (False, True)
        ]
    elif "quick" in sys.argv:
        cases = cases[:2]
    with patch.dict(os.environ, TZ="UTC"), ThreadPoolExecutor(4) as pool:
        rows = list(pool.map(measure, cases))
    for r in rows:
        assert r["sent"] and r["stored"], r
        if r["mode"] in (
            "stable",
            "cycle",
            "switch",
            "burst4",
            "sparse",
            "gop",
            "reverse",
        ):
            assert (
                r["generated"] == r["sent"] == r["demux"] == r["stored"] == r["decoded"]
            ), r
            assert r["same_vcl"] and not r["bad"] and r["status"] == 0, r
        if r["mode"] in ("delay", "loss") and r["ms"] < 15000:
            assert r["same_vcl"] and r["sent"] == r["stored"] == r["decoded"], r
            assert (r["generated"] > r["sent"]) == (r["mode"] == "loss"), r
