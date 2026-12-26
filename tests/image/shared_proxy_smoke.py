"""Real HTTPS client for the disposable two-proxy Docker smoke fixture."""
import http.client
import json
import re
import ssl
import time
from pathlib import Path
from urllib.parse import urlencode

HOST = 'shared.example.test'
CA = ssl.create_default_context(cafile='/fixture/ca.crt')
GOOD = ssl.create_default_context(cafile='/fixture/ca.crt')
GOOD.load_cert_chain('/fixture/client.crt','/fixture/client.key')
WRONG = ssl.create_default_context(cafile='/fixture/ca.crt')
WRONG.load_cert_chain('/fixture/wrong.crt','/fixture/wrong.key')
LOCAL = Path('/fixture/local-token').read_text().strip()
REMOTE = Path('/fixture/proxy-token').read_text().strip()


def request(port,ctx,method,path,headers=None,body=None):
    c=http.client.HTTPSConnection(HOST,port,context=ctx,timeout=5)
    try:
        c.request(method,path,headers={'Host':HOST,**(headers or {})},body=body)
        r=c.getresponse()
        return r.status,r.getheaders(),r.read().decode()
    finally:
        c.close()


def rejected(ctx,headers=None):
    try:
        status,_,_=request(8443,ctx,'GET','/login',headers)
    except (ssl.SSLError, ConnectionError, http.client.HTTPException):
        return
    assert status in (400,401,403,421,404),status


for _ in range(40):
    failures = {}
    for port, context in ((443, CA), (8443, GOOD)):
        try:
            status = request(port, context, 'GET', '/login')[0]
            if status != 200:
                failures[port] = f'HTTP {status}'
        except ssl.SSLCertVerificationError as exc:
            raise AssertionError(f'TLS certificate rejected on port {port} ({exc.verify_message})') from exc
        except (OSError, http.client.HTTPException) as exc:
            failures[port] = type(exc).__name__
    if not failures:
        break
    time.sleep(1)
else:
    raise AssertionError(f'TLS readiness failed {failures}')


# Even a leaked or injected marker cannot bypass certificate validation.
rejected(CA,{'X-Akealens-Local-Authorization':LOCAL})
rejected(WRONG,{'X-Akealens-Remote-Authorization':REMOTE})
assert request(8443,GOOD,'GET','/api/access-mode')[0]==302
status,headers,body=request(443,CA,'GET','/login')
assert status==200
cookie=next(v.split(';',1)[0] for k,v in headers if k.lower()=='set-cookie' and v.startswith('session='))
csrf=re.search(r'name="csrf_token" value="([^"]+)"',body).group(1)
status,headers,_=request(443,CA,'POST','/login',{'Cookie':cookie,'Content-Type':'application/x-www-form-urlencoded'},
                        urlencode({'username':'fixture','password':'fixture-only-password','csrf_token':csrf}))
assert status==302
cookie=next(v.split(';',1)[0] for k,v in headers if k.lower()=='set-cookie' and v.startswith('session='))
# Fetch the rotated CSRF token from an authenticated form.
status,_,body=request(443,CA,'GET','/profile',{'Cookie':cookie})
assert status==200
csrf=re.search(r'name="csrf_token" value="([^"]+)"',body).group(1)
headers={'Cookie':cookie,'X-CSRF-Token':csrf}
# Router header overwrite and removal are both tested with genuine TLS.
status,_,body=request(443,CA,'GET','/api/access-mode',{**headers,'X-Akealens-Remote-Authorization':REMOTE})
assert status==200 and not json.loads(body)['remote']
assert request(443,CA,'POST','/api/turn/credentials',headers)[0]==403
status,_,body=request(8443,GOOD,'GET','/api/access-mode',{**headers,'X-Akealens-Local-Authorization':LOCAL})
assert status==200 and json.loads(body)['remote']
status,_,body=request(8443,GOOD,'POST','/api/turn/credentials',headers)
assert status==200 and json.loads(body)['iceTransportPolicy']=='relay'
assert request(8443,GOOD,'GET','/login',{'Host':'wrong.example.test'})[0] in (403,404,421)
# Direct HTTP with even valid ingress secret and forwarded headers is untrusted.
c=http.client.HTTPConnection('akealens',8080,timeout=5)
c.request('GET','/login',headers={'Host':HOST,'X-Forwarded-Proto':'https','X-Forwarded-Host':HOST,'X-Akealens-Local-Authorization':LOCAL})
assert c.getresponse().status==403
c.close()
assert not json.loads(request(443,CA,'GET','/api/access-mode',headers)[2])['remote']
print('Shared host: isolated TLS, client certificate rejection, spoofed headers, shared session and TURN gate passed')
