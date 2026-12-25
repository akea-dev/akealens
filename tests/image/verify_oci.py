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
# Containerd-backed Docker can report the index ID after a public pull.
if native['Id'] != manifest['config']['digest']:
    import os
    import subprocess
    image = os.environ['IMAGE']
    index = json.loads(subprocess.check_output(['docker', 'buildx', 'imagetools', 'inspect', '--raw', image]))
    child, = [m for m in index['manifests'] if m['platform']['architecture'] == arch]
    assert child['digest'] == 'sha256:' + hashlib.sha256(raw).hexdigest()
    assert any(ref.endswith('@' + native['Id']) for ref in native['RepoDigests'])
Path('evidence/digest').write_text('sha256:' + hashlib.sha256(raw).hexdigest() + '\n')
print(arch, native['Size'], Path('evidence/digest').read_text())
