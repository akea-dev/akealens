"""Loopback-only test: hold RTSP/TCP output for four seconds, then release it."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from run import camera, akealens_recorder


def forward(src, dst, burst=False):
    started = time.monotonic()
    try:
        while chunk := src.recv(65536):
            if burst and time.monotonic()-started > 6:
                time.sleep(4)
                burst = False
            dst.sendall(chunk)
    except OSError:
        pass


def bridge(listener, port, burst):
    with listener.accept()[0] as client, socket.create_connection(('127.0.0.1', port)) as server:
        threading.Thread(target=forward, args=(server, client, burst), daemon=True).start()
        forward(client, server)


def measure(native, loss=False):
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        with patch.dict(os.environ, RTSP_TEST_STABLE_CLOCK='1', RTSP_TEST_DROP='1' if loss else '0'):
            _, port = camera(stack, 0)
        listener = stack.enter_context(socket.socket())
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        threading.Thread(target=bridge, args=(listener, port, not loss), daemon=True).start()
        ctx = SimpleNamespace(name='camera-1', rtsp_url=lambda:
                              f'rtsp://127.0.0.1:{listener.getsockname()[1]}/stream1')
        with patch.dict(os.environ, RECORDER_SOURCE_CLOCK=ctx.name if native else ''):
            cmd = akealens_recorder.ffmpeg_cmd(ctx, root, 20, str(root/'%Y%m%d_%H%M%SZ.mp4'))
        cmd[cmd.index('-segment_atclocktime')+1] = '0'
        cmd[cmd.index('-c:v'):cmd.index('-c:v')] = ['-t', '13']
        subprocess.run(cmd, check=True, timeout=28, stderr=subprocess.PIPE)
        path, = root.glob('*.mp4')
        out = subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
                                       'packet=stream_index,pts_time', '-of', 'json', path])
        packets = json.loads(out)['packets']
        video, audio = [[float(p['pts_time']) for p in packets if p['stream_index'] == k] for k in (0, 1)]
        gap = max(b-a for a, b in zip(video, video[1:]))
        print('source', native, 'loss', loss, 'frames', len(video), 'max gap', gap,
              'end skew', abs(audio[-1]-video[-1]), flush=True)
        if native:
            assert abs(audio[-1]-video[-1]) < .3
            assert all(b > a for a, b in zip(video, video[1:]))
            if loss:
                assert gap >= .9 and 176 <= len(video) <= 183
            else:
                assert gap < .15 and 193 <= len(video) <= 197
        else:
            assert gap > 3


if __name__ == '__main__':
    measure(False)
    measure(True)
    measure(True, True)
