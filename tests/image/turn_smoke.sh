#!/usr/bin/env bash
# Test the exact generated coturn config and restricted container, without publishing WAN ports.
set -euo pipefail
cd "$(dirname "$0")/../.."
work=$(mktemp -d)
project="akealens-turn-test-$$"
compose() { docker compose -p "$project" -f "$work/compose.json" "$@"; }
cleanup() {
    compose down --timeout 3 >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT
python - "$work" <<'PY'
import importlib.util
import json
import secrets
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location('prepare_turn', 'prepare-turn.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
work = Path(sys.argv[1])
secret = secrets.token_hex(32)
conf, overlay, _ = m.make_files('camera-remote.example.com','turn.example.com','192.168.1.100',
                                '172.29.253.0/29',secret,'b'*64,'http://akealens:8080','/ca.crt','')
turn = overlay['services']['turn']
assert turn.pop('ports') == ['192.168.1.100:443:3478/udp']
turn.pop('container_name')
turn['restart'] = 'no'
turn['volumes'] = [str(work/'turnserver.conf')+':/etc/coturn/turnserver.conf:ro']
for name, content in [('secret',secret+'\n'),('turnserver.conf',conf)]:
    m.write_private(work/name,content,0o444)
overlay['services']['akealens'] = {
    'image':'akealens:smoke','pull_policy':'never',
    'command':['python','/fixture-test.py'],
    # Python runs the mounted script from /, not from the image's /app directory.
    'environment':{'PYTHONPATH':'/app'},
    'networks':{'akealens_media':{'ipv4_address':'172.29.253.2'}},
    'volumes':[str(work/'secret')+':/fixture/secret:ro',
               str(Path('tests/image/turn_smoke.py').resolve())+':/fixture-test.py:ro']
}
m.write_private(work/'compose.json',json.dumps(overlay))
PY
compose config --quiet
compose up -d turn
compose run --rm --no-deps akealens
# Test actual listeners, not image EXPOSE metadata (there should be no TCP listener).
sockets=$(compose exec -T turn netstat -lntu)
echo "$sockets"
echo "$sockets" | grep -Eq '^udp[[:space:]].*172\.29\.253\.3:3478[[:space:]]'
if echo "$sockets" | awk '/^tcp/ && $4 !~ /^127\.0\.0\.11:/ && $NF == "LISTEN" { found=1 } END { exit !found }'; then
    echo 'Unexpected TCP listener (including TLS and CLI)' >&2
    exit 1
fi
if echo "$sockets" | grep -Eq '^udp[[:space:]].*:5349[[:space:]]'; then
    echo 'Unexpected DTLS listener' >&2
    exit 1
fi
compose run --rm --no-deps -e QUOTA_TEST=1 akealens

# Recreate only this disposable fixture with a TLS listener. No host ports.
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=turn.example.com \
    -addext subjectAltName=DNS:turn.example.com -keyout "$work/privkey.pem" \
    -out "$work/fullchain.pem" 2>/dev/null
chmod 444 "$work/privkey.pem"
python - "$work" <<'PY'
import importlib.util, json, sys
from pathlib import Path
work = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location('prepare_turn','prepare-turn.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
conf, _, proxy = m.make_files('camera-remote.example.com','turn.example.com','192.168.1.100',
    '172.29.253.0/29',(work/'secret').read_text().strip(),'b'*64,'http://akealens:8080','/ca.crt','',turn_tls=True)
overlay = json.loads((work/'compose.json').read_text())
turn = overlay['services']['turn']
m.write_private(work/'routes.yaml', json.dumps({'tcp':proxy['tcp']}), 0o444)
overlay['services']['proxy'] = {
    'image':'traefik:v3.7.17',
    'command':['--entryPoints.websecure-external.address=:443/tcp','--providers.file.filename=/routes.yaml'],
    'volumes':[str(work/'routes.yaml')+':/routes.yaml:ro'],
    'networks':{'akealens_media':{'ipv4_address':'172.29.253.4'}}}
m.write_private(work/'secure.conf',conf,0o444)
turn['volumes'] = [str(work/'secure.conf')+':/etc/coturn/turnserver.conf:ro']
for name in ('privkey.pem','fullchain.pem'):
    turn['volumes'].append(str(work/name)+':/etc/coturn/tls/'+name+':ro')
overlay['services']['akealens']['volumes'].append(str(work/'fullchain.pem')+':/fixture/ca.pem:ro')
(work/'compose.json').write_text(json.dumps(overlay))
PY
compose up -d --force-recreate turn proxy
compose run --rm --no-deps -e TLS_TEST=1 akealens
sockets=$(compose exec -T turn netstat -lntu)
echo "$sockets"
echo "$sockets" | grep -Eq '^tcp[[:space:]].*:5349[[:space:]]'
if echo "$sockets" | grep -Eq '^tcp[[:space:]].*:3478[[:space:]]'; then exit 1; fi

# Optional Linux-host browser test. Use a private Docker address, never a published port.
if [[ ${WEBRTC_SMOKE:-0} == 1 ]]; then
    python - "$work" <<'PY'
import json
from pathlib import Path
import sys

work = Path(sys.argv[1])
config = dict(api={'listen':'172.29.253.2:1984'}, rtsp={'listen':'127.0.0.1:8554'},
              webrtc={'listen':'172.29.253.2:8555','candidates':['172.29.253.2:8555'],'ice_servers':[]},
              streams={'bench':'exec:ffmpeg -nostdin -loglevel error -re -stream_loop -1 -i '
                      '/app/benchmark-fixture.mp4 -map 0:v:0 -c copy -rtsp_transport tcp -f rtsp {output}'})
(work/'lab.json').write_text(json.dumps(config))
overlay = json.loads((work/'compose.json').read_text())
service = overlay['services']['akealens']
service['command'] = ['go2rtc','-config','/lab.json']
service['volumes'] = [str(work/'lab.json')+':/lab.json:ro']
(work/'compose.json').write_text(json.dumps(overlay))
PY
    compose up -d akealens
    compose exec -T akealens python -c '
import time, http.client
for _ in range(30):
    try:
        conn=http.client.HTTPConnection("172.29.253.2",1984,timeout=1)
        conn.connect()
        break
    except OSError:
        time.sleep(.5)
else:
    raise SystemExit("go2rtc not ready")'
    compose cp akealens:/app/akealens/static/vendor/hls/hls.min.js "$work/hls.min.js"
    timeout 210 python -u tests/image/webrtc_smoke.py "$work/hls.min.js" "$project" < "$work/secret"
fi
