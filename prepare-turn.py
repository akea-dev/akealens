#!/usr/bin/env python3
"""Prepare optional TURN for the existing Akealens Compose stack.

Writes a new Compose override and private configuration; never starts containers,
changes router rules, edits the original Compose/ENV, or prints secrets.
"""
import argparse
import ipaddress
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'source'))
from akealens.turn import hostname, private_ip, MIN_PORT, MAX_PORT, HEADER, LOCAL_HEADER

IMAGE = 'coturn/coturn:4.19.2-r0-alpine'


LIMITS = '''user-quota=0
total-quota=64
max-bps=0
bps-capacity=0'''


def upgrade_limits(path):
    # Only replace a complete generated block. Custom or duplicate directives
    # require manual review, including commented/whitespace variants.
    if path.is_symlink() or not path.is_file():
        raise ValueError('Expected regular managed TURN configuration')
    text = path.read_text(encoding='utf-8')
    keys = tuple(line.split('=')[0] for line in LIMITS.splitlines())
    settings = [line for line in text.splitlines() if line.lstrip().startswith(keys)]
    previous = '''user-quota=12
total-quota=24
max-bps=2000000
bps-capacity=16000000'''
    if settings == LIMITS.splitlines():
        return 'Already current'
    if settings == previous.replace('user-quota=12', 'user-quota=4').splitlines():
        previous = previous.replace('user-quota=12', 'user-quota=4')
    if settings != previous.splitlines() or '\n'+previous+'\n' not in text:
        return 'Custom limits retained. Review manually.'
    backup = path.with_suffix('.conf.before-207')
    write_private(backup, text)
    staged = path.with_suffix('.conf.next')
    write_private(staged, text.replace(previous, LIMITS), path.stat().st_mode & 0o777)
    os.replace(staged, path)
    return 'Updated limits. Recreate TURN during scheduled maintenance.'


def write_private(path, text, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
        os.chmod(path, mode)
    except BaseException:
        # O_EXCL succeeded: this is our new file, not an existing config.
        path.unlink(missing_ok=True)
        raise


def command(*args):
    # docker compose config contains the user's ENV secrets. Never echo it or its stderr.
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False, timeout=20)
    if result.returncode:
        raise RuntimeError(f'Command failed: {args[0]} {args[1]}; ensure Docker Compose v2, Docker daemon and iproute2 are available; inspect locally without sharing secrets')
    return result.stdout


def config(*files):
    args = ['docker','compose']
    for f in files:
        args.extend(['-f',f])
    return json.loads(command(*args,'config','--format','json'))


def make_files(external, turn_host, bind, subnet, secret, marker, backend, ca, resolver, local_marker=None, *, turn_tls=False):
    network = ipaddress.IPv4Network(subnet)
    if network.prefixlen != 29 or not any(network.subnet_of(ipaddress.IPv4Network(n)) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
        raise ValueError('Use a free RFC1918 /29 subnet')
    peer, relay = str(network.network_address + 2), str(network.network_address + 3)
    # No public relay range, TCP relay or public IP rewriting. Anonymous STUN Binding
    # is needed for browser ICE; TURN allocations still require authentication.
    # coturn 4.19 defaults to DTLS and CLI disabled (do not opt in).
    conf = f'''listening-port=3478
listening-ip={relay}
relay-ip={relay}
min-port={MIN_PORT}
max-port={MAX_PORT}
realm={turn_host}
fingerprint
use-auth-secret
static-auth-secret={secret}
no-tcp
no-tls
no-tcp-relay
no-multicast-peers
no-dynamic-ip-list
no-software-attribute
allowed-peer-ip={peer}
denied-peer-ip=0.0.0.0-255.255.255.255
denied-peer-ip=::-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff
max-allocate-lifetime=600
{LIMITS}
relay-threads=1
pidfile=/tmp/turnserver.pid
userdb=/tmp/turndb
log-file=stdout
'''
    overlay = {'services': {
        'akealens': {'networks': {'akealens_media': {'ipv4_address': peer}},
                     'environment': {'AKEALENS_REMOTE_HOST': external, 'AKEALENS_TURN_HOST': turn_host,
                                     'AKEALENS_TURN_PEER_IP': peer, 'AKEALENS_TURN_RELAY_IP': relay,
                                     'AKEALENS_TURN_PORT': '443', 'AKEALENS_TURN_SECRET_FILE':'/run/akealens-turn/secret',
                                     'AKEALENS_REMOTE_TOKEN_FILE':'/run/akealens-turn/proxy-token',
                                     'TURN_ENABLED':'0'},
                     'volumes': ['./turn-private/secret:/run/akealens-turn/secret:ro', './turn-private/proxy-token:/run/akealens-turn/proxy-token:ro']},
        'turn': {'image': IMAGE, 'container_name': 'akealens-turn', 'restart':'unless-stopped', 'init':True,
                 'command':['-c','/etc/coturn/turnserver.conf'],
                 'ports':[f'{bind}:443:3478/udp'],
                 'networks':{'akealens_media':{'ipv4_address':relay}},
                 'volumes':['./turn-private/turnserver.conf:/etc/coturn/turnserver.conf:ro'],
                 'security_opt':['no-new-privileges:true'], 'cap_drop':['ALL'], 'cap_add':['NET_BIND_SERVICE'],
                 'user':'65534:65534', 'read_only':True,
                 'tmpfs':['/tmp:size=16m,mode=1777','/var/lib/coturn:size=8m,mode=1777'],
                 'mem_limit':'128m', 'pids_limit':64}},
        'networks':{'akealens_media':{'driver':'bridge','enable_ipv6':False,'ipam':{'config':[{'subnet':str(network)}]}}}}
    tls = {'options':'akealens-remote-mtls@file'}
    if resolver:
        tls['certResolver'] = resolver
    traefik = {'http': {'routers':{'akealens-remote':{'rule':f'Host(`{external}`)', 'entryPoints':['websecure-external'],
                                'service':'akealens-remote','middlewares':['akealens-remote-marker'],'tls':tls}},
                        'middlewares':{'akealens-remote-marker':{'headers':{'customRequestHeaders':{HEADER:marker}}}},
                        'services':{'akealens-remote':{'loadBalancer':{'passHostHeader':True,'servers':[{'url':backend}]}}}},
               'tls':{'options':{'akealens-remote-mtls':{'minVersion':'VersionTLS12','sniStrict':True,
                                    'clientAuth':{'caFiles':[ca],'clientAuthType':'RequireAndVerifyClientCert'}}}}}
    if local_marker:
        overlay['services']['akealens']['environment']['AKEALENS_LOCAL_TOKEN_FILE'] = '/run/akealens-turn/local-token'
        overlay['services']['akealens']['volumes'].append('./turn-private/local-token:/run/akealens-turn/local-token:ro')
        traefik['http']['middlewares']['akealens-remote-marker']['headers']['customRequestHeaders'][LOCAL_HEADER] = ''
        # On the separate WAN Traefik process, even a missing TLS option must
        # require a certificate. LAN and WAN MUST NOT load the same file.
        traefik['tls']['options']['default'] = traefik['tls']['options']['akealens-remote-mtls'].copy()
    if turn_tls:
        if turn_host == external:
            raise ValueError('TURN TLS requires a separate TURN hostname')
        # Keep no-tcp (plaintext listener) and no-tcp-relay (peer side).
        conf = conf.replace('no-tls\n', 'tls-listening-port=5349\n'
                            'cert=/etc/coturn/tls/fullchain.pem\npkey=/etc/coturn/tls/privkey.pem\n')
        overlay['services']['turn']['volumes'].append('./turn-private/tls:/etc/coturn/tls:ro')
        traefik['tcp'] = {
            'routers': {'akealens-turn': {'rule': f'HostSNI(`{turn_host}`)',
                        'entryPoints': ['websecure-external'], 'service': 'akealens-turn',
                        'tls': {'passthrough': True}}},
            'services': {'akealens-turn': {'loadBalancer': {'servers': [{'address': f'{relay}:5349'}]}}},
        }
    return conf, overlay, traefik


def local_proxy_config(host, backend, marker, resolver=''):
    tls = {}
    if resolver:
        tls['certResolver'] = resolver
    return {'http': {'routers': {'akealens-local': {'rule': f'Host(`{host}`)', 'entryPoints':['websecure'],
                'service':'akealens-local', 'middlewares':['akealens-local-marker'], 'tls':tls}},
             'middlewares': {'akealens-local-marker': {'headers': {'customRequestHeaders': {
                LOCAL_HEADER: marker, HEADER: ''}}}},
             'services': {'akealens-local': {'loadBalancer': {'passHostHeader': True, 'servers': [{'url':backend}]}}}}}


def single_proxy_configs(external, bind, wan_port, remote, local):
    """Generate a dedicated WAN entrypoint on an otherwise shared proxy."""
    if not 1024 <= wan_port <= 65535:
        raise ValueError('Use a dedicated WAN TCP port between 1024 and 65535')
    remote['tls']['options'].pop('default')
    remote['tls']['options']['akealens-local-tls'] = {'minVersion':'VersionTLS12', 'sniStrict':True}
    local['http']['routers']['akealens-local']['tls']['options'] = 'akealens-local-tls@file'
    wan = remote['http']['routers']['akealens-remote']
    # Independently pin the hostname to mTLS. Under strict TLS options, a
    # missing TLS option reference on the primary router then creates a conflict
    # and disables the route, rather than falling back to the global default.
    remote['http']['routers']['akealens-remote-tls-guard'] = {
        'rule': wan['rule'], 'entryPoints': ['websecure-external'], 'priority': 1,
        'service': 'noop@internal', 'tls': {'options':'akealens-remote-mtls@file'},
    }
    for key, entries in local['http'].items():
        remote['http'][key].update(entries)
    static = {'core': {'strictTLSOptions': True}, 'entryPoints': {
        'websecure': {'address': f'{bind}:443/tcp', 'asDefault': True},
        'websecure-external': {'address': f'{bind}:{wan_port}/tcp', 'asDefault': False},
    }}
    return static, remote


def check_subnet(network):
    ids = command('docker','network','ls','-q').split()
    if ids:
        for net in json.loads(command('docker','network','inspect',*ids)):
            for entry in net.get('IPAM',{}).get('Config',[]) or []:
                if not entry.get('Subnet'): continue
                other = ipaddress.ip_network(entry['Subnet'], strict=False)
                if other.version == 4 and network.overlaps(other):
                    raise ValueError('TURN subnet overlaps an existing Docker network')
    for route in json.loads(command('ip','-j','-4','route','show','table','all')):
        dst = route.get('dst','default')
        if dst != 'default':
            other = ipaddress.ip_network(dst, strict=False)
            if network.overlaps(other):
                raise ValueError('TURN subnet overlaps a host route')


def check_published_udp():
    # Docker can publish ports without a userland-proxy socket visible in ss.
    ids = command('docker','ps','-q').split()
    if not ids:
        return
    for container in json.loads(command('docker','inspect',*ids)):
        for port, bindings in (container.get('NetworkSettings',{}).get('Ports') or {}).items():
            if port.endswith('/udp') and any(b.get('HostPort') == '443' for b in bindings or []):
                raise ValueError('UDP 443 is already published by another Docker container; check HTTP/3')


def main():
    if sys.argv[1:] == ['--upgrade-limits']:
        print(upgrade_limits(ROOT/'turn-private'/'turnserver.conf'))
        return
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--external-host', required=True, help='Public HTTPS hostname for mTLS')
    p.add_argument('--shared-host', action='store_true', help='Opt in to isolated LAN/WAN TLS proxies with the same hostname')
    host = p.add_mutually_exclusive_group(required=True)
    host.add_argument('--turn-host', help='Public DNS hostname for TURN (DNS-only A record)')
    host.add_argument('--turn-use-https-host', action='store_true', help='Reuse the shared HTTPS hostname for UDP TURN')
    p.add_argument('--turn-tls', action='store_true', help='Prepare TLS passthrough for a distinct --turn-host')
    p.add_argument('--single-traefik', action='store_true', help='With --shared-host, use one Traefik with dedicated LAN and WAN entrypoints')
    p.add_argument('--wan-tcp-port', type=int, default=None, help='Dedicated Traefik WAN entrypoint port (default: 8443)')
    p.add_argument('--bind-ip', required=True, help='Host LAN IPv4 address for UDP 443')
    p.add_argument('--subnet', default='172.30.85.0/29')
    p.add_argument('--client-ca', default='/etc/traefik/certs/akealens-client-ca.crt', help='CA file path INSIDE Traefik')
    p.add_argument('--cert-resolver', default='', help='Existing Traefik ACME resolver; omit if server certificate already configured')
    args = p.parse_args()
    if (args.turn_use_https_host or args.single_traefik) and not args.shared_host:
        p.error('--turn-use-https-host and --single-traefik require --shared-host')
    if args.wan_tcp_port is not None and not args.single_traefik:
        p.error('--wan-tcp-port requires --single-traefik')
    external = hostname(args.external_host)
    turn_host = external if args.turn_use_https_host else hostname(args.turn_host)
    bind = private_ip(args.bind_ip)
    network = ipaddress.IPv4Network(args.subnet)
    if any((ROOT/f).exists() for f in ('compose.override.yaml','compose.override.yml','docker-compose.override.yml','docker-compose.override.yaml','turn-private')):
        raise ValueError('Existing Compose override or TURN configuration; no files changed')
    if not (ROOT/'compose.yaml').is_file():
        raise ValueError('Run from the migrated Akealens directory with compose.yaml')
    base = config('compose.yaml')
    service = base.get('services',{}).get('akealens')
    if not service or 'turn' in base['services'] or 'proxy' not in service.get('networks',{}):
        raise ValueError('Expected migrated akealens service on external proxy network')
    if base.get('networks',{}).get('akealens_media'):
        raise ValueError('Existing akealens_media network in Compose')
    env = service.get('environment',{})
    url = urlsplit(env.get('PUBLIC_URL',''))
    if url.scheme != 'https' or not url.hostname or (url.hostname.lower().rstrip('.') == external) != args.shared_host:
        raise ValueError('PUBLIC_URL must be HTTPS; it must match --external-host only with --shared-host')
    if args.shared_host and (url.port not in (None, 443) or url.username or url.password or url.path not in ('', '/') or url.query or url.fragment):
        raise ValueError('Shared hostname requires a plain HTTPS site URL on port 443')
    if str(env.get('TRUSTED_PROXY_HOPS','')) != '1':
        raise ValueError('Expected exactly one trusted reverse proxy (TRUSTED_PROXY_HOPS=1); review configuration')
    try:
        proxy_ip = ipaddress.ip_address(env.get('TRUSTED_PROXY_IP',''))
        if proxy_ip.is_unspecified or proxy_ip.is_multicast or proxy_ip.is_loopback or '%' in str(proxy_ip):
            raise ValueError()
    except ValueError:
        raise ValueError('Set TRUSTED_PROXY_IP to the reserved IP of your immediate reverse proxy in akealens.env') from None
    if any(k.startswith('AKEALENS_REMOTE_') or k.startswith('AKEALENS_TURN_') or k.startswith('AKEALENS_LOCAL_') for k in env):
        raise ValueError('TURN already configured in base service; no files changed')
    port = int(env.get('PORT','8080'))
    if not 1 <= port <= 65535:
        raise ValueError('Invalid application port')
    addresses = [a['local'] for link in json.loads(command('ip','-j','-4','addr','show')) for a in link.get('addr_info',[]) if 'local' in a]
    if bind not in addresses:
        raise ValueError('Bind IP is not configured on this host')
    # UDP/443 is distinct from TCP/443; HTTP/3 and other UDP listeners would collide.
    for line in command('ss','-H','-lun').splitlines():
        if any(x.endswith(':443') for x in line.split()):
            raise ValueError('UDP 443 already in use; check HTTP/3 and other Docker services')
    check_published_udp()
    check_subnet(network)
    secret, marker = secrets.token_hex(32), secrets.token_hex(32)
    local_marker = secrets.token_hex(32) if args.shared_host else None
    conf, override, traefik = make_files(external,turn_host,bind,str(network),secret,marker,f'http://akealens:{port}',args.client_ca,args.cert_resolver,local_marker,turn_tls=args.turn_tls)
    local = local_proxy_config(external, f'http://akealens:{port}', local_marker, args.cert_resolver) if local_marker else None
    if args.single_traefik:
        static, dynamic = single_proxy_configs(external, bind, args.wan_tcp_port if args.wan_tcp_port is not None else 8443, traefik, local)
        proxy_files = {'traefik-static-fragment.yaml': static, 'traefik-shared.yaml': dynamic}
    else:
        proxy_files = {'traefik-remote.yaml': traefik}
        if local:
            proxy_files['traefik-local.yaml'] = local
    private = ROOT/'turn-private'; override_path = ROOT/'compose.override.yaml'
    private.mkdir(mode=0o700)
    wrote_override = False
    try:
        # Files are world-readable inside each container for non-root service users,
        # while the parent directory is mode 0700 on the host. Never export this directory.
        write_private(private/'secret',secret+'\n',0o444)
        write_private(private/'proxy-token',marker+'\n',0o444)
        write_private(private/'turnserver.conf',conf,0o444)
        for name, contents in proxy_files.items():
            write_private(private/name, json.dumps(contents, indent=2)+'\n')
        if local_marker:
            write_private(private/'local-token',local_marker+'\n',0o444)
        write_private(override_path,json.dumps(override,indent=2)+'\n')
        wrote_override = True
        merged = config('compose.yaml','compose.override.yaml')
        updated = merged['services']['akealens']
        if set(updated['networks']) != set(service['networks'])|{'akealens_media'}:
            raise ValueError('Unexpected Compose network merge')
        # Inherit the recording tmpfs from the base Compose file, including custom sizes.
        for key in ('ports','command','build','image','container_name','tmpfs','security_opt','cap_drop'):
            if updated.get(key) != service.get(key):
                raise ValueError('Unexpected change to existing service: '+key)
        if not all(x in updated.get('volumes',[]) for x in service.get('volumes',[])):
            raise ValueError('Existing persistent volume changed')
        if not all(updated.get('environment',{}).get(k)==v for k,v in env.items() if k!='TURN_ENABLED'):
            raise ValueError('Existing environment changed')
    except BaseException:
        if wrote_override: override_path.unlink()
        shutil.rmtree(private)
        raise
    if args.turn_tls:
        print('Provide turn-private/tls/fullchain.pem and privkey.pem readable by UID 65534. Verify private proxy routing before enabling TURN TLS in Settings.')
    print('Prepared compose.override.yaml and turn-private/ (no services started).')
    print('TURN defaults to disabled; verify saved application settings before opening WAN access.')
    if args.single_traefik:
        print('Single Traefik: merge the static fragment into your proxy configuration and load traefik-shared.yaml with the file provider.')
    elif local_marker:
        print('Shared hostname: load LAN and WAN files into isolated TLS proxy instances, never one shared Traefik configuration.')
    print('No WAN forwarding or Traefik changes made.')
    print('Read TURN-SETUP.md before starting or exposing anything. Never share turn-private/.')

if __name__ == '__main__':
    try: main()
    except subprocess.TimeoutExpired:
        sys.exit('Preparation stopped: a preflight command timed out; check Docker and retry')
    except (ValueError,RuntimeError,OSError,KeyError) as err:
        sys.exit(f'Preparation stopped: {err}')
