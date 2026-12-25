"""Isolated image fixture. Replace only RTSP input and ONVIF event delivery."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, '/app')
import akealens_motion
import akealens_recorder
from akealens.__main__ import main, _open
from akealens.crypto import Vault
from timeline_metadata import read_metadata

root = Path('/data/active-smoke')
assert Path(os.environ['DATA_DIR']) == root
if sys.argv[1:] == ['verify']:
    clips = list((root / 'videos').rglob('*.mp4'))
    assert len(clips) == 1, len(clips)
    meta = read_metadata(clips[0])
    assert meta['final'] and meta['segments'] and meta['stop_reason'] == 'shutdown'
    assert meta['interrupted']
    subprocess.run(['ffmpeg','-v','error','-xerror','-i',clips[0],'-f','null','-'],
                   check=True, timeout=20)
    print('Interrupted recording recovered once and decoded')
    sys.exit()

root.mkdir(exist_ok=True)
settings, db = _open(os.environ)
first = not db.all_cameras()
if first:
    vault = Vault(settings.encryption_key)
    cid = db.add_camera(0, 'test', '127.0.0.1', 554, 2020, 'stream1',
                        vault.encrypt('lab'), vault.encrypt('lab'))
    db.set_camera_status(cid, enabled=1)
db._conn.close()
original = akealens_recorder.ffmpeg_cmd


def video(*args):
    cmd = original(*args)
    return ['ffmpeg', '-nostdin', '-loglevel', 'error', '-re', '-f', 'lavfi', '-i',
            'color=size=128x96:rate=15', '-c:v', 'libx264', '-threads', '1',
            '-tune', 'zerolatency', '-g', '15'] + cmd[cmd.index('-c:a'):]


def motion(ctx, events, stop, report):
    if first:
        while not ctx.segment_spool.completed:
            if stop.wait(.2):
                return
        events.put((time.time(), 'IsMotion', True))
        journal = ctx.data_dir / 'motion-journal.json'
        while not stop.wait(.2):
            if journal.exists() and json.loads(journal.read_text()).get('active'):
                (root / 'motion-ready').touch()
                break
    stop.wait()


akealens_recorder.ffmpeg_cmd = video
akealens_motion.onvif_loop = motion
main(['run'])
