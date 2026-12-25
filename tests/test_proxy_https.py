"""Explicit peer trust; optional actual Waitress + Flask socket regression."""
import importlib.util
import http.client
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlencode
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.config import SettingsError
from akealens.http_config import waitress_proxy_options


class ProxyOptions(unittest.TestCase):
    def test_fail_closed(self):
        self.assertEqual(waitress_proxy_options({}, 1), {'clear_untrusted_proxy_headers': True})
        for invalid in ('*', '172.30.80.0/24', 'traefik', '0.0.0.0', '::', '224.0.0.1'):
            with self.subTest(invalid=invalid), self.assertRaises(SettingsError):
                waitress_proxy_options({'TRUSTED_PROXY_IP': invalid}, 1)
        for hops in (0, -1):
            with self.assertRaises(SettingsError):
                waitress_proxy_options({'TRUSTED_PROXY_IP': '172.30.80.10'}, hops)

    def test_exact_ip_and_headers(self):
        opts = waitress_proxy_options({'TRUSTED_PROXY_IP': '172.30.80.10'}, 1)
        self.assertEqual(opts['trusted_proxy'], '172.30.80.10')
        self.assertEqual(opts['trusted_proxy_count'], 1)
        self.assertEqual(opts['trusted_proxy_headers'], {'x-forwarded-for','x-forwarded-proto','x-forwarded-host'})
        self.assertTrue(opts['clear_untrusted_proxy_headers'])


@unittest.skipUnless(all(importlib.util.find_spec(x) for x in ('flask','waitress')), 'Flask/Waitress not installed')
class ProxyHTTP(unittest.TestCase):
    def test_real_http_and_untrusted_peer(self):
        from waitress import create_server
        from akealens.app import create_app
        from akealens.config import Settings
        from akealens.crypto import Vault
        from akealens.db import Database
        from akealens.auth_local import hash_password
        with tempfile.TemporaryDirectory() as d:
            db=Database(Path(d)/'tapo.db'); db.migrate()
            db.add_user('local','test','Test','admin',hash_password('test-password'))
            app=create_app(Settings(data_dir=Path(d),secret_key='test-only',encryption_key=Vault.generate_key(), public_url='https://nvr.test',trusted_proxy_hops=1),db)
            server=create_server(app,host='127.0.0.1',port=0,**waitress_proxy_options({'TRUSTED_PROXY_IP':'127.0.0.1'},1))
            worker=threading.Thread(target=server.run,daemon=True);worker.start()
            forwarded={'Host':'nvr.test','X-Forwarded-Proto':'https','X-Forwarded-Host':'nvr.test','X-Forwarded-For':'192.0.2.10'}
            def send(method,path,headers,source='127.0.0.1',body=None):
                conn=http.client.HTTPConnection('127.0.0.1',server.effective_port,timeout=5,source_address=(source,0))
                try:
                    conn.request(method,path,body=body,headers=headers)
                    response=conn.getresponse(); return response.status,response.getheaders(),response.read().decode()
                finally: conn.close()
            def login(headers,source):
                status,h,body=send('GET','/login',headers,source)
                self.assertEqual(status,200)
                cookie=next(v.split(';',1)[0] for k,v in h if k.lower()=='set-cookie' and v.startswith('session='))
                csrf=re.search(r'name="csrf_token" value="([^"]+)"',body).group(1)
                self.assertEqual('name="remember" value="1" disabled' in body,source!='127.0.0.1')
                data=urlencode({'username':'test','password':'test-password','csrf_token':csrf,'remember':'1'})
                status,h,_=send('POST','/login',{**headers,'Cookie':cookie,'Content-Type':'application/x-www-form-urlencoded'},source,data)
                self.assertEqual(status,302)
                cookie=next(v for k,v in h if k.lower()=='set-cookie' and v.startswith('session='))
                self.assertEqual('Expires=' in cookie,source=='127.0.0.1')
                self.assertIn('Secure',cookie)
                return cookie.split(';',1)[0]
            try:
                trusted=login(forwarded,'127.0.0.1')
                self.assertEqual(send('GET','/profile',{**forwarded,'Cookie':trusted})[0],200)
                login(forwarded,'127.0.0.2')
                self.assertEqual(send('GET','/profile',{**forwarded,'Cookie':trusted},'127.0.0.2')[0],302)
                self.assertIn('name="remember" value="1" disabled',send('GET','/login',{'Host':'nvr.test'})[2])
            finally:
                server.close();worker.join(timeout=5);db._conn.close()


if __name__=='__main__':unittest.main()
