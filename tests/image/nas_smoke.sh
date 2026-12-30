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
docker run -d --name "$net" --network "$net" -e MIN_DIALECT -e MAX_DIALECT --entrypoint sh \
 ghcr.io/servercontainers/samba@sha256:38ca14f34f34cb27f6fa8d8d58bedeb709eb50bad8a443dc2cde0537f9f87ffe -ec '
mkdir -p /test
chown nobody /test
printf "[global]\nserver min protocol = $MIN_DIALECT\nserver max protocol = $MAX_DIALECT\nsmb encrypt = if_required\n[clips]\npath = /test\nread only = no\n" >/etc/samba/smb.conf
printf "lab-only\nlab-only\n" | smbpasswd -as nobody
exec smbd -F --no-process-group
' >/dev/null
sleep 2
export PYTHONPATH="source:tests:${PYTHONPATH:-}"
export LAB_SMB_SERVER="$net"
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
    assert operation(cfg,'missing',key=key) is False
    assert b''.join(download(cfg,key,src.stat().st_size,73,300001)) == src.read_bytes()[73:300074]
    operation(cfg,'remove',key=key)
    assert operation(cfg,'missing',key=key) is True
    operation(cfg,'upload',source=str(src),key=key+'.part',size=src.stat().st_size)
    assert operation(cfg,'missing',key=key) is False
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
    if expect == '3.1.1':
        import io, time
        from akealens.backup import is_encrypted
        scheduler = case.state['backup_scheduler']
        scheduler.configure(dict(cfg, backup_password='x', confirmation='x', keep='1'))
        for run in range(2):
            scheduler.request_run()
            scheduler.step(time.time())
            assert not scheduler.snapshot()['error'], scheduler.snapshot()['error']
            files = scheduler.record['issued']
            assert len(files) == 1
            if not run:
                first = files[0][0]
        assert files[0][0] != first
        import smbclient
        smbclient.register_session(cfg['host'], username=cfg['user'], password=cfg['password'], encrypt=True)
        share = '\\\\' + cfg['host'] + '\\clips'
        assert first not in smbclient.listdir(share)
        with smbclient.open_file(share + '\\' + files[0][0], 'rb') as saved:
            assert is_encrypted(io.BytesIO(saved.read(8)))
        scheduler.configure(dict(cfg, revision=scheduler.cfg['revision'], keep='1',
                                 disable_encryption='1', confirm_clear='1'))
        scheduler.request_run()
        scheduler.step(time.time())
        assert not scheduler.snapshot()['error'], scheduler.snapshot()['error']
        assert files[0][0] not in smbclient.listdir(share)
        clear = scheduler.record['issued'][0][0]
        with smbclient.open_file(share + '\\' + clear, 'rb') as saved:
            assert not is_encrypted(io.BytesIO(saved.read(8)))
        smbclient.reset_connection_cache()
        print('Automatic encrypted and clear backups and retention OK')
    nas.configure(dict(cfg,mode='primary',days=90,require_encryption='1' if details['encrypted'] else '0'), True)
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
    if expect == '3.1.1':
        server = os.environ['LAB_SMB_SERVER']
        assert server.startswith('akealens-smb-')
        paths = [path.with_name(path.name.replace('12-00', stamp)) for stamp in ('13-00','14-00')]
        path.parent.mkdir(parents=True,exist_ok=True)
        for item in paths:
            item.write_bytes(data)
            assert store_duration(index,item,current_key(item),media,None,media_identity(item.stat()))
            nas.enqueue(item)
        subprocess.run(['docker','stop','-t','2',server],check=True)
        started = time.time()
        assert not nas.step() and nas.last_error == 'nas_offline', nas.last_error
        assert nas.backoff >= started + 30
        assert nas.row(paths[0])['retry'] >= started + 15
        assert nas.row(paths[1])['attempts'] == 0
        assert all(item.read_bytes() == data and nas.row(item)['status']=='waiting' for item in paths)
        subprocess.run(['docker','start',server],check=True)
        time.sleep(max(3, nas.backoff - time.time() + .1))
        for item in paths:
            assert nas.step(), nas.last_error
            assert nas.row(item)['status']=='remote'
            target=case.root/item.name
            nas.stage(item,target,lambda:0)
            assert target.read_bytes()==data
        print('Stopped Samba, shared pause, two complete byte-identical recoveries')
finally:
    case.doCleanups()
PY
