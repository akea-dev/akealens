"""Shared-host ingress classification, configuration and authenticated HTTP."""
import importlib.util
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'source'))
from akealens.turn import TurnConfig, HEADER, LOCAL_HEADER
from test_turn import CFG

SHARED = replace(CFG, local_token='c'*64)


def prepare_module():
    spec = importlib.util.spec_from_file_location('prepare_turn', ROOT / 'prepare-turn.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SharedHostConfig(unittest.TestCase):
    def test_opt_in_and_independent_markers(self):
        SHARED.validate_deployment('https://remote.example.test')
        CFG.validate_deployment('https://internal.example.test')
        for cfg,url in [(CFG,'https://remote.example.test'), (SHARED,'https://internal.example.test'),
                        (SHARED,'http://remote.example.test'), (SHARED,'https://remote.example.test:8443'),
                        (SHARED,'https://remote.example.test/other')]:
            with self.assertRaises(ValueError):cfg.validate_deployment(url)
        with tempfile.TemporaryDirectory() as d:
            d=Path(d)
            for name,value in [('secret',CFG.secret),('remote',CFG.proxy_token),('local',SHARED.local_token)]:
                (d/name).write_text(value)
            env={'AKEALENS_REMOTE_HOST':CFG.external_host,'AKEALENS_TURN_HOST':CFG.turn_host,
                 'AKEALENS_TURN_PEER_IP':CFG.peer_ip,'AKEALENS_TURN_RELAY_IP':CFG.relay_ip,
                 'AKEALENS_TURN_SECRET_FILE':str(d/'secret'),'AKEALENS_REMOTE_TOKEN_FILE':str(d/'remote'),
                 'AKEALENS_LOCAL_TOKEN_FILE':str(d/'local')}
            self.assertEqual(TurnConfig.from_env(env),SHARED)
            env['AKEALENS_LOCAL_TOKEN_FILE']=str(d/'remote')
            with self.assertRaises(ValueError):TurnConfig.from_env(env)

    def test_fail_closed_ingress(self):
        host=CFG.external_host
        self.assertEqual(SHARED.ingress(host,True,'',SHARED.local_token),'local')
        self.assertEqual(SHARED.ingress(host,True,CFG.proxy_token,''),'remote')
        for r,l in [('', ''), ('bad',''), ('','bad'), (CFG.proxy_token,SHARED.local_token),
                    (CFG.proxy_token,'bad'), ('bad',SHARED.local_token), ('','é'*64)]:
            self.assertIsNone(SHARED.ingress(host,True,r,l))
        for host in ('wrong.example.test',CFG.external_host+'.evil',CFG.external_host+':8443'):
            self.assertIsNone(SHARED.ingress(host,True,CFG.proxy_token,''))
            self.assertIsNone(SHARED.ingress(host,True,'',SHARED.local_token))
        self.assertIsNone(SHARED.ingress(CFG.external_host,False,'',SHARED.local_token))

    def test_generated_separate_proxy_configs(self):
        mod = prepare_module()
        _,overlay,remote=mod.make_files(CFG.external_host,CFG.turn_host,'192.168.1.100','172.30.85.0/29',CFG.secret,CFG.proxy_token,'http://akealens:8080','/ca.crt','',SHARED.local_token)
        local=mod.local_proxy_config(CFG.external_host,'http://akealens:8080',SHARED.local_token)
        self.assertEqual(overlay['services']['akealens']['environment']['AKEALENS_LOCAL_TOKEN_FILE'],'/run/akealens-turn/local-token')
        self.assertEqual(remote['http']['middlewares']['akealens-remote-marker']['headers']['customRequestHeaders'],{HEADER:CFG.proxy_token,LOCAL_HEADER:''})
        self.assertEqual(local['http']['middlewares']['akealens-local-marker']['headers']['customRequestHeaders'],{HEADER:'',LOCAL_HEADER:SHARED.local_token})
        self.assertEqual(remote['tls']['options']['default']['clientAuth']['clientAuthType'],'RequireAndVerifyClientCert')
        self.assertNotIn('tls',local)

    def test_generator_single_proxy_and_single_dns_name(self):
        mod = prepare_module()
        base = {'services': {'akealens': {'networks':{'proxy':{}}, 'volumes':[],
                                          'environment':{'PUBLIC_URL':'https://'+CFG.external_host,
                                                         'TRUSTED_PROXY_HOPS':'1','TRUSTED_PROXY_IP':'172.30.80.10'}}}}
        for same_name, single_proxy in ((True, True), (False, True), (True, False), (False, False)):
            with self.subTest(same_name=same_name, single_proxy=single_proxy), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                (root / 'compose.yaml').touch()
                args = ['prepare-turn.py', '--shared-host', '--external-host', CFG.external_host, '--bind-ip', '192.168.1.100']
                args += ['--turn-use-https-host'] if same_name else ['--turn-host', CFG.turn_host]
                if single_proxy:
                    args += ['--single-traefik', '--wan-tcp-port', '9443']
                host = CFG.external_host if same_name else CFG.turn_host

                def config(*files):
                    if len(files) == 1:
                        return base
                    generated = json.loads((root / 'compose.override.yaml').read_text())
                    service = generated['services']['akealens']
                    service['networks']['proxy'] = {}
                    service['environment'].update(base['services']['akealens']['environment'])
                    return generated

                def command(*args):
                    if args[:4] == ('ip','-j','-4','addr'):
                        return '[{"addr_info":[{"local":"192.168.1.100"}]}]'
                    if args[0] == 'ss':
                        return ''
                    raise AssertionError(args)

                with patch.object(mod,'ROOT',root), patch.object(mod, 'config', side_effect=config), \
                        patch.object(mod, 'check_subnet'), patch.object(mod, 'check_published_udp'), \
                        patch.object(mod, 'command', side_effect=command), patch.object(sys,'argv',args), \
                        patch('builtins.print'):
                    mod.main()
                private = root / 'turn-private'
                env = json.loads((root/'compose.override.yaml').read_text())['services']['akealens']['environment']
                self.assertEqual(env['AKEALENS_TURN_HOST'], host)
                self.assertIn(f'realm={host}', (private/'turnserver.conf').read_text().splitlines())
                self.assertEqual(env['TURN_ENABLED'], '0')
                for tag, name in [('TURN_SECRET','secret'), ('REMOTE_TOKEN','proxy-token'), ('LOCAL_TOKEN','local-token')]:
                    env[f'AKEALENS_{tag}_FILE'] = str(private / name)
                runtime = TurnConfig.from_env(env)
                runtime.validate_deployment('https://'+CFG.external_host)
                self.assertEqual(runtime.credentials(1, 600)['iceServers'][0]['urls'],
                                 [f'turn:{host}:443?transport=udp'])
                if single_proxy:
                    static = json.loads((private/'traefik-static-fragment.yaml').read_text())
                    dynamic = json.loads((private/'traefik-shared.yaml').read_text())
                    self.assertTrue(static['core']['strictTLSOptions'])
                    self.assertEqual(static['entryPoints']['websecure']['address'], '192.168.1.100:443/tcp')
                    self.assertEqual(static['entryPoints']['websecure-external']['address'], '192.168.1.100:9443/tcp')
                    routers, options = dynamic['http']['routers'], dynamic['tls']['options']
                    self.assertEqual(routers['akealens-local']['entryPoints'], ['websecure'])
                    self.assertEqual(routers['akealens-remote']['entryPoints'], ['websecure-external'])
                    self.assertEqual(routers['akealens-remote']['tls'], routers['akealens-remote-tls-guard']['tls'])
                    self.assertNotIn('default', options)
                    self.assertTrue(options['akealens-local-tls']['sniStrict'])
                    self.assertNotIn('clientAuth', options['akealens-local-tls'])
                    self.assertEqual(options['akealens-remote-mtls']['clientAuth']['clientAuthType'], 'RequireAndVerifyClientCert')
                    tags = dynamic['http']['middlewares']
                    self.assertEqual(tags['akealens-remote-marker']['headers']['customRequestHeaders'],
                                     {HEADER:runtime.proxy_token, LOCAL_HEADER:''})
                    self.assertEqual(tags['akealens-local-marker']['headers']['customRequestHeaders'],
                                     {HEADER:'', LOCAL_HEADER:runtime.local_token})
                else:
                    self.assertTrue((private/'traefik-local.yaml').is_file())
                    self.assertTrue((private/'traefik-remote.yaml').is_file())
                    self.assertFalse((private/'traefik-shared.yaml').exists())

    def test_udp_preflight_rejects_docker_http3_publication(self):
        mod = prepare_module()
        published = [{'NetworkSettings':{'Ports':{'443/udp':[{'HostPort':'443'}]}}}]
        with patch.object(mod,'command',side_effect=['fixture',json.dumps(published)]):
            with self.assertRaisesRegex(ValueError, 'HTTP/3'):
                mod.check_published_udp()
        published[0]['NetworkSettings']['Ports'] = {'443/tcp':[{'HostPort':'443'}]}
        with patch.object(mod,'command',side_effect=['fixture',json.dumps(published)]):
            mod.check_published_udp()


@unittest.skipUnless(importlib.util.find_spec('flask'),'Flask required')
class SharedHostHTTP(unittest.TestCase):
    def test_same_cookie_mode_switch_and_credential_gate(self):
        from akealens.app import create_app
        from akealens.config import Settings
        from akealens.crypto import Vault
        from akealens.db import Database
        from akealens.runtime_settings import RuntimeSettings
        from session_fixture import authenticate_fixture
        with tempfile.TemporaryDirectory() as d,patch('akealens.turn.TurnConfig.from_env',return_value=replace(SHARED, turn_host=SHARED.external_host)):
            settings=RuntimeSettings(Settings(data_dir=Path(d),secret_key='test',encryption_key=Vault.generate_key(),public_url='https://'+CFG.external_host),{})
            settings.save({'turn_enabled':True})
            db=Database(Path(d)/'tapo.db')
            self.addCleanup(db.close)
            db.migrate()
            uid=db.add_user('local','test','Test','user','hash')
            app=create_app(settings,db);app.testing=True
            client=app.test_client();host='https://'+CFG.external_host
            remote={HEADER:CFG.proxy_token,'X-CSRF-Token':'test'}
            local={LOCAL_HEADER:SHARED.local_token,'X-CSRF-Token':'test'}
            self.assertEqual(client.get('/login',base_url=host,headers=local).status_code,200)
            self.assertEqual(client.get('/login',base_url=host,headers=remote).status_code,200)
            self.assertEqual(client.get('/api/access-mode',base_url=host,headers=remote).status_code,302)
            for headers in ({},{HEADER:'bad'},{LOCAL_HEADER:'bad'},{**remote,**local}):
                self.assertEqual(client.get('/login',base_url=host,headers=headers).status_code,403)
            self.assertEqual(client.get('/login',base_url='https://wrong.example.test',headers=remote).status_code,403)
            self.assertEqual(client.get('/login',base_url='http://'+CFG.external_host,headers=local).status_code,403)
            self.assertEqual(client.get('/healthz').status_code,200)
            with client.session_transaction(base_url=host) as session:authenticate_fixture(db,session,uid)
            self.assertFalse(client.get('/api/access-mode',base_url=host,headers=local).json['remote'])
            self.assertEqual(client.post('/api/turn/credentials',base_url=host,headers=local).status_code,403)
            access=client.get('/api/access-mode',base_url=host,headers=remote)
            self.assertTrue(access.json['remote'])
            self.assertTrue(access.cache_control.no_store and access.cache_control.private)
            self.assertEqual(client.post('/api/turn/credentials',base_url=host,headers={HEADER:CFG.proxy_token}).status_code,400)
            result=client.post('/api/turn/credentials',base_url=host,headers=remote)
            self.assertEqual(result.status_code,200)
            self.assertTrue(result.cache_control.no_store and result.cache_control.private)
            self.assertEqual(result.json['iceTransportPolicy'],'relay')
            self.assertEqual(result.json['iceServers'][0]['urls'], [f'turn:{SHARED.external_host}:443?transport=udp'])
            self.assertFalse(client.get('/api/access-mode',base_url=host,headers=local).json['remote'])
