"""Local camera fixtures rendered with the recorder's production muxer arguments."""
from pathlib import Path
import subprocess
from types import SimpleNamespace

from akealens_recorder import ffmpeg_cmd


def recording_segments(root, *, duration=7.5, segment=2, rate=20, keyframes=1,
                       resolution='160x120', audio=False, b_frames=0, numbered=False):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    source = root / 'camera.mp4'
    inputs = ['-f', 'lavfi', '-i', f'testsrc2=size={resolution}:rate={rate}:duration={duration}']
    if numbered:
        inputs[-1] += ",drawtext=text='%{n}':fontsize=16:x=2:y=2"
    if audio:
        # Slightly different audio duration ensures assertions use the video clock.
        inputs += ['-f', 'lavfi', '-i', f'sine=sample_rate=16000:duration={duration + .2}']
    gop = round(rate * keyframes)
    ffmpeg = ['ffmpeg', '-nostdin', '-v', 'error', '-y']
    subprocess.run(ffmpeg + inputs + ['-c:v', 'libx264', '-threads', '2', '-preset', 'veryfast',
                   '-g', str(gop), '-bf', str(b_frames), '-sc_threshold', '0',
                   '-b:v', '2400k', '-c:a', 'aac', str(source)], check=True, timeout=35)
    command = ffmpeg_cmd(SimpleNamespace(rtsp_url=lambda: str(source)), root, segment,
                         str(root / 'segment-%02d.mp4'))
    command = ffmpeg + ['-i', str(source)] + command[command.index('-c:v'):]
    # Keep the recorder's copy, audio and fMP4 settings. Use relative boundaries
    # and numbered filenames for an offline fixture without a real-time clock.
    for flag in ('-segment_atclocktime', '-strftime'):
        command[command.index(flag) + 1] = '0'
    subprocess.run(command, check=True, timeout=20)
    return source, sorted(root.glob('segment-*.mp4'))
