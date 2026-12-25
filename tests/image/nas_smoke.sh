#!/usr/bin/env bash
# Isolated ephemeral Samba. No host ports, bind mounts or real credentials.
set -euo pipefail
net="akealens-smb-$$"
export MIN_DIALECT=${1:-SMB2_02} MAX_DIALECT=${2:-SMB3_11} EXPECT=${3:-3.1.1}
docker network create --internal "$net" >/dev/null
cleanup(){
    docker rm -f "$net" >/dev/null 2>&1 || true
    docker network rm "$net" >/dev/null
}
trap cleanup EXIT
docker run --rm -d --name "$net" --network "$net" -e MIN_DIALECT -e MAX_DIALECT --entrypoint sh \
 ghcr.io/servercontainers/samba@sha256:38ca14f34f34cb27f6fa8d8d58bedeb709eb50bad8a443dc2cde0537f9f87ffe -ec '
mkdir -p /test
chown nobody /test
printf "[global]\nserver min protocol = $MIN_DIALECT\nserver max protocol = $MAX_DIALECT\nsmb encrypt = if_required\n[clips]\npath = /test\nread only = no\n" >/etc/samba/smb.conf
printf "lab-only\nlab-only\n" | smbpasswd -as nobody
exec smbd -F --no-process-group
' >/dev/null
sleep 2
export PYTHONPATH="source:tests:${PYTHONPATH:-}"
python - "$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$net")" <<'PY'
import os, sys, tempfile, hashlib
from pathlib import Path
from akealens.nas import operation, download
cfg = dict(host=sys.argv[1],share='clips',folder='',user='nobody',password='lab-only')
expect = os.environ['EXPECT']
cfg.update(require_encryption=False)
if expect == 'reject':
    try:
        operation(cfg, 'probe')
    except OSError:
        print('SMB1 rejected')
        sys.exit(0)
    raise AssertionError('SMB1 accepted')
details = operation(cfg,'probe')
print(details, flush=True)
assert details['dialect'] == expect
assert details['encrypted'] == expect.startswith('3')
assert details['signed'] != details['encrypted']
assert operation(cfg,'capacity')['free'] > 0
if not details['encrypted']:
    try:
        operation(dict(cfg, require_encryption=True),'probe')
    except OSError as exc:
        assert str(exc) == 'nas_encryption',str(exc)
    else:
        raise AssertionError('Required encryption bypassed')
try:
    operation(dict(cfg, password='incorrect'), 'probe')
except OSError as exc:
    assert str(exc) == 'nas_auth', str(exc)
else:
    raise AssertionError('bad credentials accepted')
with tempfile.TemporaryDirectory() as folder:
    src = Path(folder)/'test.mp4'
    src.write_bytes(b'abcde'*150001)
    key = 'test/camera-1/file.mp4'
    for _ in range(2):
        digest = operation(cfg,'upload',source=str(src),key=key,size=src.stat().st_size)
        assert digest == hashlib.sha256(src.read_bytes()).hexdigest()
    assert b''.join(download(cfg,key,src.stat().st_size,73,300001)) == src.read_bytes()[73:300074]
    operation(cfg,'remove',key=key)
    operation(cfg,'remove',key=key)
    print('SMB verify, recovery, range, removal OK')

import subprocess
from datetime import date, timedelta
from test_admin_overview import AdminOverview
from akealens.daily_export import Recording
from akealens.recordings import recording_identity
from recording_validation import validated_media, media_identity
from timeline_index import store_duration, current_key
case = AdminOverview()
case.setUp()
try:
    nas = case.state['nas']
    nas.configure(dict(cfg,mode='primary',days=90), True)
    day = (date.today()-timedelta(days=1)).isoformat()
    path = (Path(nas.settings.local_root)/str(case.admin_id)/f'camera-{case.cid}'/
            f'Tapo {day}'/f'Tapo {day} event 12-00-00.mp4')
    path.parent.mkdir(parents=True,exist_ok=True)
    subprocess.run(['ffmpeg','-loglevel','error','-f','lavfi','-i','testsrc2=size=320x240:rate=10',
                    '-t','4','-c:v','libx264','-threads','1',str(path)],check=True)
    data = path.read_bytes()
    index = nas.index(case.cid,case.admin_id)
    index.parent.mkdir(parents=True,exist_ok=True)
    media = validated_media(path,None)
    assert media.seconds and store_duration(index,path,current_key(path),media,None,media_identity(path.stat()))
    nas.enqueue(path)
    assert nas.step() and not path.exists(), nas.snapshot()
    timeline = case.admin.get(f'/api/timeline/{case.cid}?day={day}').get_json()
    assert timeline['events'], timeline
    with case.admin.get(timeline['events'][0]['url'],headers={'Range':'bytes=20-49'}) as result:
        assert result.status_code == 206 and result.data == data[20:50]
    staged = case.root/'staged.mp4'
    assert case.state['exports'].prepare(Recording.select(path),staged,day,index,lambda:None)
    assert staged.read_bytes() == data
    result = case.admin.post(f'/api/recordings/{case.cid}/{day}/{path.name}',
        json=dict(confirm=True,identity=recording_identity(path),action='purge'),headers={'X-CSRF-Token':'test'})
    assert result.status_code == 200 and nas.step() and not nas.row(path), result.data
    print('MP4 verified, moved, browsed, streamed, export staged and purged')
finally:
    case.doCleanups()
PY
