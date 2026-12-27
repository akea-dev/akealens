#!/usr/bin/env bash
# Two real isolated Traefik TLS contexts, one trusted Docker IP; no published ports.
set -euo pipefail
cd "$(dirname "$0")/../.."
work=$(mktemp -d)
project="akealens-shared-test-$$"
compose() { docker compose -p "$project" -f "$work/compose.json" "$@"; }
cleanup() {
    compose down --timeout 3 -v >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT
umask 077
# Disposable test CA, server certificate and two client identities.
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=Fixture CA' -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' -keyout "$work/ca.key" -out "$work/ca.crt" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj '/CN=shared.example.test' -keyout "$work/server.key" -out "$work/server.csr" 2>/dev/null
printf 'subjectAltName=DNS:shared.example.test\nextendedKeyUsage=serverAuth\n' > "$work/server.ext"
openssl x509 -req -in "$work/server.csr" -CA "$work/ca.crt" -CAkey "$work/ca.key" -CAcreateserial -days 1 -extfile "$work/server.ext" -out "$work/server.crt" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj '/CN=Fixture client' -keyout "$work/client.key" -out "$work/client.csr" 2>/dev/null
printf 'extendedKeyUsage=clientAuth\n' > "$work/client.ext"
openssl x509 -req -in "$work/client.csr" -CA "$work/ca.crt" -CAkey "$work/ca.key" -CAserial "$work/ca.srl" -days 1 -extfile "$work/client.ext" -out "$work/client.crt" 2>/dev/null
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=Untrusted client' -keyout "$work/wrong.key" -out "$work/wrong.crt" 2>/dev/null
python - "$work" <<'PY'
import importlib.util, json, os, secrets, sys
from pathlib import Path
import base64
spec=importlib.util.spec_from_file_location('prepare_turn','prepare-turn.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
work=Path(sys.argv[1])
host='shared.example.test'
secret,remote_marker,local_marker=[secrets.token_hex(32) for _ in range(3)]
_,overlay,remote=m.make_files(host,'turn.example.test','192.168.1.100','172.29.252.0/29',
    secret,remote_marker,'http://akealens:8080','/fixture/ca.crt','',local_marker)
local=m.local_proxy_config(host,'http://akealens:8080',local_marker)
for name,cfg in [('lan',local),('wan',remote)]:
    cfg.setdefault('tls',{})['certificates']=[{'certFile':'/fixture/server.crt','keyFile':'/fixture/server.key'}]
    (work/(name+'.json')).write_text(json.dumps(cfg))
for name,value in [('secret',secret),('proxy-token',remote_marker),('local-token',local_marker)]:
    (work/name).write_text(value+'\n')
env=overlay['services']['akealens']['environment']
env.update(PUBLIC_URL='https://'+host,TRUSTED_PROXY_IP='172.29.252.4',TRUSTED_PROXY_HOPS='1',
           ENCRYPTION_KEY=base64.urlsafe_b64encode(bytes(32)).decode(),SECRET_KEY='fixture-only',
           ADMIN_USERNAME='fixture',ADMIN_PASSWORD='fixture-only-password',TURN_ENABLED='1',
           GO2RTC_LAN_IP='172.29.252.2')
# Explicit mounts; each proxy receives only its own dynamic config and the
# relevant TLS material, never the other ingress secret/config.
def mount(name,target):
    return str(work/name)+':'+target+':ro'
def proxy(mode,port,entry):
    files=[mount(mode+'.json','/dynamic.yaml'),mount('server.crt','/fixture/server.crt'),mount('server.key','/fixture/server.key')]
    if mode=='wan':files.append(mount('ca.crt','/fixture/ca.crt'))
    return {'image':os.getenv('TRAEFIK_TEST_IMAGE','traefik:v3.7.22'),
            'command':[f'--entrypoints.{entry}.address=:{port}','--providers.file.filename=/dynamic.yaml','--api.dashboard=false'],
            'volumes':files}
lan=proxy('lan',443,'websecure')
lan['networks']={'default':{'ipv4_address':'172.29.252.4','aliases':[host]}}
wan=proxy('wan',8443,'websecure-external');wan.update(network_mode='service:lan',depends_on=['lan'])
app={'image':'akealens:smoke','pull_policy':'never','environment':env,
     'networks':{'default':{'ipv4_address':'172.29.252.2'}},
     'volumes':[mount(name,'/run/akealens-turn/'+name) for name in ['secret','proxy-token','local-token']]}
probe={'image':'akealens:smoke','pull_policy':'never','command':['python','/probe.py'],
       'volumes':[mount(name,'/fixture/'+name) for name in ['ca.crt','client.crt','client.key','wrong.crt','wrong.key','proxy-token','local-token']]+
         [str(Path('tests/image/shared_proxy_smoke.py').resolve())+':/probe.py:ro']}
(work/'compose.json').write_text(json.dumps({'services':{'lan':lan,'wan':wan,'akealens':app,'probe':probe},
    'networks':{'default':{'ipam':{'config':[{'subnet':'172.29.252.0/29'}]}}}}))
PY
compose config --quiet
compose up -d akealens lan wan
compose run --rm --no-deps probe
