"""Build-time fetch of a fixed official npm package; no runtime CDN dependency."""
import base64
import hashlib
import io
import tarfile
from pathlib import Path
from urllib.request import urlopen

VERSION = '1.6.19'
URL = 'https://registry.npmjs.org/hls.js'
INTEGRITY = 'sha512-A//aZeaAgM5rgUCbTURD4gkfyw5Uag2/4Jky7CfDOukL/DN+P5DjbgK2BYteyP3/KnCkPfkGVkbLxQG2T0AbUQ=='
with urlopen(f'{URL}/-/hls.js-{VERSION}.tgz', timeout=60) as response:
    content = response.read(32 * 1024 * 1024 + 1)
assert len(content) <= 32 * 1024 * 1024
if INTEGRITY != 'sha512-' + base64.b64encode(hashlib.sha512(content).digest()).decode('ascii'):
    raise ValueError('HLS.js archive failed integrity verification')
folder = Path('/app/akealens/static/vendor/hls')
folder.mkdir(parents=True, exist_ok=True)
with tarfile.open(fileobj=io.BytesIO(content), mode='r:gz') as archive:
    for name, dest in [('package/dist/hls.min.js', 'hls.min.js'), ('package/LICENSE', 'LICENSE')]:
        with archive.extractfile(name) as file:
            (folder / dest).write_bytes(file.read())
print('HLS.js', VERSION, 'installed')
