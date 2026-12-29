"""TURN security and configuration tests. No Docker or physical camera required."""
import base64
import hashlib
import hmac
import importlib.util
import json
import sys
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
from akealens.turn import TurnConfig, IssueLimiter, relay_offer, relay_answer, HEADER
from akealens.runtime_settings import RuntimeSettings, BY_KEY
from akealens.config import Settings
from akealens.gateway import Gateway

CFG=TurnConfig('remote.example.test','turn.example.test','172.30.85.2','172.30.85.3','a'*64,'b'*64)
RELAY='a=candidate:1 1 UDP 2122260223 172.30.85.3 49160 typ relay raddr 0.0.0.0 rport 0'
DIRECT='a=candidate:2 1 UDP 2122260223 192.168.1.100 8555 typ host'
PEER='a=candidate:3 1 udp 2122260223 172.30.85.2 8555 typ host'


def sdp(candidate=RELAY):
    return 'v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 102\r\nc=IN IP4 0.0.0.0\r\na=recvonly\r\n'+candidate+'\r\nm=audio 9 UDP/TLS/RTP/SAVPF 8\r\na=recvonly\r\n'


class TurnTests(unittest.TestCase):
    def test_credential_vector_and_scope(self):
        from dataclasses import replace
        same=replace(CFG,turn_host=CFG.external_host)
        self.assertEqual(same.credentials(7,600,1000,tls=True),same.credentials(7,600,1000))
        c=CFG.credentials(7,600,now=1000)
        self.assertEqual(c['expires'],1600)
        self.assertEqual(c['iceTransportPolicy'],'relay')
        server=c['iceServers'][0]
        self.assertEqual(server['username'],'1600:7')
        self.assertEqual(server['urls'],['turn:turn.example.test:443?transport=udp'])
        self.assertEqual(server['credential'],base64.b64encode(hmac.new(b'a'*64,b'1600:7',hashlib.sha1).digest()).decode())
        self.assertNotIn(CFG.secret,json.dumps(c));self.assertNotIn(CFG.proxy_token,json.dumps(c))
        self.assertNotIn(CFG.secret,repr(CFG));self.assertNotIn(CFG.proxy_token,repr(CFG))
        for ttl in (0,599,3601):
            with self.assertRaises(ValueError):CFG.credentials(7,ttl)

    def test_proxy_gate(self):
        self.assertTrue(CFG.authorized('remote.example.test:443','b'*64))
        self.assertFalse(CFG.authorized('internal.example.test','b'*64))
        self.assertFalse(CFG.authorized('remote.example.test.evil','b'*64))
        for marker in ('','b'*63,'a'*64,'é'*64,None):
            self.assertFalse(CFG.authorized('remote.example.test',marker))

    def test_relay_offer_and_answer(self):
        self.assertTrue(relay_offer(sdp(),CFG))
        for bad in ('',DIRECT,RELAY.replace('49160','49159'),RELAY.replace('49160','49224'),RELAY.replace('172.30.85.3','192.168.1.100'),RELAY.replace('UDP','TCP'),RELAY.replace('typ relay','typ host'),RELAY+'\r\n'+DIRECT,RELAY+'\r\na=remote-candidates:1 10.0.0.1 9'):
            self.assertFalse(relay_offer(sdp(bad),CFG),bad)
        self.assertFalse(relay_offer(sdp().replace('c=IN IP4 0.0.0.0','c=IN IP4 192.168.88.1'),CFG))
        a=relay_answer(sdp(DIRECT+'\r\n'+PEER+'\r\n'+PEER.replace('udp','tcp')),CFG)
        self.assertIn(PEER,a);self.assertNotIn(DIRECT,a);self.assertNotIn('1 tcp ',a)
        with self.assertRaises(ValueError):relay_answer(sdp(DIRECT),CFG)

    def test_default_off_and_ttl_limits(self):
        self.assertIsNone(TurnConfig.from_env({}))
        with tempfile.TemporaryDirectory() as tmp:
            settings=RuntimeSettings(Settings(data_dir=Path(tmp)),{})
            self.assertFalse(settings.turn_enabled);self.assertEqual(settings.turn_ttl_seconds,3600)
            self.assertEqual(RuntimeSettings(Settings(data_dir=Path(tmp)),{'TURN_TTL_SECONDS':'99999'}).turn_ttl_seconds,3600)
            settings.save({'turn_enabled':True,'turn_ttl_seconds':1200})
            self.assertEqual(RuntimeSettings(Settings(data_dir=Path(tmp)),{}).turn_ttl_seconds,1200)
            with self.assertRaises(ValueError):settings.save({'turn_ttl_seconds':6000})

    def test_rate_limits(self):
        l=IssueLimiter()
        for _ in range(30):self.assertTrue(l.allow(1,100))
        self.assertFalse(l.allow(1,100));self.assertTrue(l.allow(1,160))
        for uid in range(2,121):self.assertTrue(l.allow(uid,160))
        self.assertFalse(l.allow(121,160));self.assertTrue(l.allow(121,220))

    def test_gateway_candidates(self):
        with tempfile.TemporaryDirectory() as tmp, patch('akealens.gateway.threading.Thread'):
            for turn in (None,CFG):
                g=Gateway(turn=turn);g.enabled=True;g.lan_ip='192.168.1.100';g.config=Path(tmp)/'config.yaml';g.start()
                cfg=g.config.read_text()
                self.assertIn('192.168.1.100:8555',cfg)
                self.assertEqual('172.30.85.2:8555' in cfg,turn is not None)
                self.assertIn('ice_servers: []',cfg)
                self.assertNotIn(CFG.secret,cfg)

    def test_preflight_existing_files_and_hidden_docker_binding(self):
        spec=importlib.util.spec_from_file_location('prepare_turn',ROOT/'prepare-turn.py')
        mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); existing=root/'compose.override.yaml'
            existing.write_text('existing config')
            args=['prepare-turn.py','--external-host','remote.example.test','--turn-host','turn.example.test',
                  '--bind-ip','192.168.1.100']
            with patch.object(mod,'ROOT',root), patch.object(sys,'argv',args), patch.object(mod,'command') as cmd:
                with self.assertRaisesRegex(ValueError,'Existing Compose override'):
                    mod.main()
                cmd.assert_not_called()
            self.assertEqual(existing.read_text(),'existing config')
            self.assertFalse((root/'turn-private').exists())
        result=[{'NetworkSettings':{'Ports':{'3478/udp':[{'HostIp':'0.0.0.0','HostPort':'443'}]}}}]
        with patch.object(mod,'command',side_effect=['container-id',json.dumps(result)]):
            with self.assertRaisesRegex(ValueError,'UDP 443 is already published'):
                mod.check_published_udp()

    def test_compose_and_coturn_configuration(self):
        spec=importlib.util.spec_from_file_location('prepare_turn',ROOT/'prepare-turn.py')
        mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
        conf,overlay,proxy=mod.make_files(CFG.external_host,CFG.turn_host,'192.168.1.100','172.30.85.0/29',CFG.secret,CFG.proxy_token,'http://akealens:8080','/etc/traefik/ca.crt','resolver')
        args = ('192.168.1.100','172.30.85.0/29',CFG.secret,CFG.proxy_token,'http://akealens:8080','/ca.crt','')
        with self.assertRaises(ValueError):
            mod.make_files(CFG.external_host, CFG.external_host, *args, turn_tls=True)
        secure,services,routes=mod.make_files(CFG.external_host, CFG.turn_host, *args, turn_tls=True)
        router=routes['tcp']['routers']['akealens-turn']
        self.assertTrue(router['tls']['passthrough'])
        self.assertEqual(router['rule'],'HostSNI(`turn.example.test`)')
        self.assertEqual(services['services']['turn']['ports'],overlay['services']['turn']['ports'])
        self.assertIn('no-tcp-relay',secure.splitlines())
        self.assertIn('tls-listening-port=5349',secure.splitlines())
        self.assertNotIn('no-tls',secure.splitlines())
        turn=overlay['services']['turn'];app=overlay['services']['akealens']
        self.assertEqual(turn['ports'],['192.168.1.100:443:3478/udp'])
        self.assertEqual(turn['networks']['akealens_media']['ipv4_address'],CFG.relay_ip)
        self.assertEqual(app['networks']['akealens_media']['ipv4_address'],CFG.peer_ip)
        self.assertEqual(app['environment']['TURN_ENABLED'],'0')
        self.assertIn('allowed-peer-ip='+CFG.peer_ip,conf);self.assertIn('denied-peer-ip=0.0.0.0-255.255.255.255',conf)
        self.assertIn('no-tcp-relay',conf);self.assertNotIn('external-ip=',conf)
        self.assertIn('no-tcp',conf.splitlines());self.assertIn('no-tls',conf.splitlines())
        for unwanted in ('no-stun','no-dtls','no-cli','cli','dtls','no-auth','secure-stun'):
            self.assertNotIn(unwanted,conf.splitlines())
        self.assertEqual(turn['cap_drop'],['ALL']);self.assertEqual(turn['cap_add'],['NET_BIND_SERVICE'])
        self.assertEqual(turn['security_opt'],['no-new-privileges:true'])
        self.assertEqual(turn['user'],'65534:65534');self.assertTrue(turn['read_only'])
        self.assertIn('max-allocate-lifetime=600',conf);self.assertIn('total-quota=64',conf)
        for line in ('user-quota=0','max-bps=0','bps-capacity=0'):
            self.assertIn(line,conf.splitlines())
        import tempfile
        for quota in (4,12,15):
            with tempfile.TemporaryDirectory() as root:
                path = Path(root)/'turnserver.conf'
                old = conf.replace(mod.LIMITS,f'user-quota={quota}\ntotal-quota=24\nmax-bps=2000000\nbps-capacity=16000000')
                path.write_text(old)
                mod.upgrade_limits(path)
                mod.upgrade_limits(path)
                self.assertEqual(path.read_text(),old if quota==15 else conf)
                if quota!=15:
                    self.assertEqual(path.with_suffix('.conf.before-207').read_text(),old)
        self.assertIn('use-auth-secret',conf);self.assertNotIn(CFG.secret,json.dumps(overlay));self.assertNotIn(CFG.proxy_token,json.dumps(overlay))
        self.assertEqual(proxy['tls']['options']['akealens-remote-mtls']['clientAuth']['clientAuthType'],'RequireAndVerifyClientCert')
        self.assertEqual(proxy['http']['middlewares']['akealens-remote-marker']['headers']['customRequestHeaders'][HEADER],CFG.proxy_token)
        self.assertNotIn(CFG.secret,json.dumps(proxy))


@unittest.skipUnless(importlib.util.find_spec('flask'),'Flask not installed')
class TurnHTTP(unittest.TestCase):
    def test_credential_endpoint_authentication(self):
        from akealens.app import create_app
        from akealens.db import Database
        from akealens.crypto import Vault
        with tempfile.TemporaryDirectory() as d, patch('akealens.turn.TurnConfig.from_env',return_value=CFG):
            settings=RuntimeSettings(Settings(data_dir=Path(d),secret_key='test-only',encryption_key=Vault.generate_key(),public_url='https://internal.example.test'),{})
            db=Database(Path(d)/'tapo.db')
            self.addCleanup(db.close)
            db.migrate()
            uid=db.add_user('local','viewer','Viewer','user','hash')
            app=create_app(settings,db);app.testing=True
            cl=app.test_client();remote='https://remote.example.test';internal='https://internal.example.test'
            from session_fixture import authenticate_fixture
            hdr={HEADER:CFG.proxy_token,'X-CSRF-Token':'test'}
            path='/api/turn/credentials'
            with cl.session_transaction(base_url=remote) as sess:sess['csrf']='test'
            self.assertEqual(cl.post(path,base_url=remote,headers=hdr).status_code,401)
            with cl.session_transaction(base_url=remote) as sess:authenticate_fixture(db,sess,uid)
            self.assertEqual(cl.get('/login',base_url=remote).status_code,403)
            self.assertEqual(cl.get('/login',base_url='http://remote.example.test',headers=hdr).status_code,403)
            self.assertEqual(cl.post(path,base_url=remote,headers={'X-CSRF-Token':'test'}).status_code,403)
            self.assertEqual(cl.post(path,base_url=remote,headers={HEADER:CFG.proxy_token}).status_code,400)
            self.assertEqual(cl.post(path,base_url=remote,headers=hdr).status_code,503)
            settings.save({'turn_enabled':True})
            result=cl.post(path,base_url=remote,headers=hdr)
            self.assertEqual(result.status_code,200);self.assertEqual(result.json['iceTransportPolicy'],'relay');self.assertIn('no-store',result.headers['Cache-Control'])
            for enabled in (True,False):
                settings.save({'turn_tls_enabled':enabled})
                urls=cl.post(path,base_url=remote,headers=hdr).json['iceServers'][0]['urls']
                self.assertEqual(len(urls),1+enabled)
                if enabled:self.assertEqual(urls[1],'turns:turn.example.test:443?transport=tcp')
            with cl.session_transaction(base_url=internal) as sess:authenticate_fixture(db,sess,uid)
            self.assertEqual(cl.post(path,base_url=internal,headers=hdr).status_code,403)
            self.assertEqual(cl.get('/settings',base_url=remote,headers=hdr).status_code,403)
            self.assertEqual(cl.post('/settings/checks/turn',base_url=remote,headers=hdr).status_code,403)

    def test_setup_check_persistence_attestation_and_invalidation(self):
        import re
        from types import SimpleNamespace
        from akealens.app import create_app
        from akealens.db import Database
        from akealens.crypto import Vault
        from session_fixture import authenticate_fixture

        with tempfile.TemporaryDirectory() as d, patch('akealens.turn.TurnConfig.from_env', return_value=CFG), \
                patch('akealens.turn.socket', wraps=socket) as socket_module, \
                patch('akealens.turn_probe.probe', return_value={'listener':'ok', 'allocation':'ok', 'permission':'failed'}) as probe:
            from unittest.mock import MagicMock
            socket_factory = socket_module.socket = MagicMock()
            base = Settings(data_dir=Path(d), secret_key='test-only', encryption_key=Vault.generate_key())
            settings = RuntimeSettings(base, {})
            settings.save({'turn_enabled':True})
            path = Path(d) / 'tapo.db'
            db = Database(path)
            self.addCleanup(db.close)
            db.migrate()
            # The existing application_meta schema accepts these new keys.
            self.assertEqual(db.read_turn_checks(), {})
            uid = db.add_user('local','admin','Fixture administrator','admin','hash')
            viewer = db.add_user('local','viewer','Viewer','user','hash')

            def client_for(db, settings, uid):
                app = create_app(settings, db)
                app.testing = True
                state = app.extensions['akealens']
                state['gateway'] = SimpleNamespace(enabled=True, proc=SimpleNamespace(poll=lambda: None))
                client = app.test_client()
                with client.session_transaction() as session:
                    authenticate_fixture(db, session, uid)
                return client, state

            client, state = client_for(db, settings, uid)
            ordinary, _ = client_for(db, settings, viewer)
            from dataclasses import replace
            for cfg,disabled in [(CFG,False),(replace(CFG,turn_host=CFG.external_host),True),(None,True)]:
                state['turn']=cfg
                html=client.get('/settings?tab=remote').get_data(as_text=True)
                control=re.search(r'<input [^>]*id="turn_tls_enabled"[^>]*>',html)
                self.assertIsNotNone(control)
                if cfg:
                    self.assertIn('<code>' + cfg.turn_host + '</code>', html)
                self.assertEqual('disabled' in control.group(),disabled)
                form = dict(csrf_token='test',tab='remote',action='save')
                for field in BY_KEY.values():
                    if field.group == 'remote':
                        value = settings.snapshot()[field.key]
                        form[field.key] = str(int(value) if field.kind == 'bool' else value)
                for enabled in (True, False):
                    form['turn_tls_enabled'] = str(int(enabled))
                    client.post('/settings', data=form)
                    self.assertEqual(settings.turn_tls_enabled, enabled and not disabled)
            state['turn']=CFG
            local, external = '/settings/checks/turn', '/settings/checks/turn/external'
            form = {'csrf_token':'test'}
            page = '/settings/checks'

            def check(response, expected):
                html = response.get_data(as_text=True).split('<main', 1)[1]
                actual = dict(re.findall(r'data-turn-check="([^"]+)" data-state="([^"]+)"', html))
                self.assertEqual({key:actual[key] for key in expected}, expected)
                self.assertNotIn(CFG.secret, html)
                self.assertNotIn(CFG.proxy_token, html)
                return html

            html = check(client.get(page), {'listener':'untested','external':'untested','enabled':'ok'})
            form['revision'] = re.search(r'name="revision" value="([^"]+)"', html)[1]
            probe.assert_not_called()
            self.assertEqual(client.post(local).status_code, 400)
            self.assertEqual(ordinary.post(local, data=form).status_code, 403)
            self.assertEqual(ordinary.post(external, data={**form,'outcome':'failed'}).status_code, 403)
            self.assertEqual(client.post(external, data={'outcome':'failed'}).status_code, 400)
            self.assertEqual(client.post(external, data={**form,'outcome':'ok','external':'yes'}).status_code, 400)
            expected = {'listener':'ok', 'allocation':'ok', 'permission':'failed', 'external':'untested'}
            check(client.post(local, data=form, follow_redirects=True), expected)
            check(client.get(page), expected)
            probe.assert_called_once_with(CFG)
            self.assertEqual(client.post(local, data=form).status_code, 429)
            self.assertEqual(client.post(external, data={**form,'outcome':'ok','external':'yes','sd':'yes'}).status_code, 303)
            expected.update(external='ok')
            check(client.get(page), expected)
            stored = db.read_turn_checks()
            self.assertEqual(stored['manual']['actor_id'], uid)
            self.assertEqual(stored['manual']['media'], ['sd'])
            self.assertGreater(stored['automated']['at'], 0)
            self.assertEqual(stored['automated']['results']['permission'], 'failed')
            self.assertNotIn(CFG.secret, repr(stored))
            self.assertNotIn(CFG.proxy_token, repr(stored))

            # Reopen SQLite and reconstruct the app with the same saved settings.
            db = Database(path)
            self.addCleanup(db.close)
            db.migrate()
            settings = RuntimeSettings(base, {})
            client, state = client_for(db, settings, uid)
            html = check(client.get(page), expected)
            self.assertIn('Fixture administrator', html)
            self.assertEqual(db.read_turn_checks(), stored)
            state['gateway'].proc = None
            check(client.get(page), {'gateway':'failed','listener':'stale','external':'ok'})
            state['gateway'].proc = SimpleNamespace(poll=lambda: None)
            socket_factory.return_value.__enter__.return_value.bind.side_effect = OSError
            check(client.get(page), {'peer':'failed','listener':'stale','external':'ok'})
            socket_factory.return_value.__enter__.return_value.bind.side_effect = None

            probe.side_effect = RuntimeError('interrupted')
            with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                client.post(local, data=form)
            probe.side_effect = None
            check(client.get(page), {'listener':'stale','external':'ok'})
            reopened = Database(path)
            self.addCleanup(reopened.close)
            client, state = client_for(reopened, settings, uid)
            check(client.get(page), {'listener':'stale','external':'ok'})
            check(client.post(local, data=form, follow_redirects=True), expected)
            self.assertEqual(client.post(external, data={**form,'outcome':'failed'}).status_code, 303)
            check(client.get(page), {'external':'failed'})
            self.assertEqual(client.post(external, data={**form,'outcome':'reset'}).status_code, 303)
            check(client.get(page), {'external':'untested','listener':'ok'})
            self.assertEqual(client.post(external, data={**form,'outcome':'failed'}).status_code, 303)
            # Disable then re-enable using the same configuration. Old results remain stale.
            for enabled, status in ((False, 'optional'), (True, 'stale')):
                with state['turn_checks'].settings_change():
                    settings.save({'turn_enabled':enabled})
                check(client.get(page), {'external':status,'listener':status})
                self.assertEqual(client.post(external, data={**form,'outcome':'failed'}).status_code, 409)
            self.assertEqual(probe.call_count, 3)


if __name__=='__main__':unittest.main()
