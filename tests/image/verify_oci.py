"""Bind the tested Docker configuration and layer content to the OCI descriptor."""
import hashlib
import json
import platform
from pathlib import Path

raw = Path('evidence/manifest.json').read_bytes()
manifest = json.loads(raw)
native = json.loads(Path('/tmp/native.json').read_bytes())
arch = {'x86_64': 'amd64', 'aarch64': 'arm64'}[platform.machine()]
assert native['Architecture'] == arch and native['Os'] == 'linux'
assert native['Id'] == manifest['config']['digest']
Path('evidence/digest').write_text('sha256:' + hashlib.sha256(raw).hexdigest() + '\n')
print(arch, native['Size'], Path('evidence/digest').read_text())
