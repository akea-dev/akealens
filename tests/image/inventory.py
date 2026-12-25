"""Supplement package detection with the application and unpackaged assets."""
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
path = root / 'sbom.spdx.json'
doc = json.loads(path.read_text())
assert len(doc['packages']) > 1
assets = [
    ('Akealens', Path('RELEASE_TAG').read_text().strip(), 'GPL-3.0-only', 'https://github.com/akea-dev/akealens'),
    ('hls.js', '1.6.19', 'Apache-2.0', 'https://registry.npmjs.org/hls.js/-/hls.js-1.6.19.tgz'),
    ('Material-Icons-Outlined', 'NOASSERTION', 'Apache-2.0', 'NOASSERTION'),
    ('pytapo-adapted', '3.4.43', 'MIT', 'https://github.com/JurajNyiri/pytapo/tree/3.4.43'),
    ('Tapo-Uploader-adapted', 'NOASSERTION', 'MIT', 'https://github.com/LuigiElleBalotta/tapo-uploader'),
    ('tapo-v4-protocol', 'NOASSERTION', 'MIT', 'https://github.com/freeKC/tapo-v4-protocol'),
    ('CPython', (root/'python-version.txt').read_text().split()[1], 'Python-2.0', 'https://www.python.org/ftp/python/'),
]
for name, version, license_id, url in assets:
    identifier = 'SPDXRef-Unpackaged-' + name
    doc['packages'].append(dict(name=name, versionInfo=version, SPDXID=identifier,
                                downloadLocation=url, filesAnalyzed=False, licenseDeclared=license_id,
                                licenseConcluded='NOASSERTION', copyrightText='NOASSERTION'))
    doc['relationships'].append(dict(spdxElementId=doc['SPDXID'], relationshipType='DESCRIBES',
                                     relatedSpdxElement=identifier))
path.write_text(json.dumps(doc) + '\n')
# Keep a review queue. Scanner declarations can include licenses of unused files.
with (root/'licenses.tsv').open('w') as f:
    for p in doc['packages']:
        print(p['name'], p.get('versionInfo', ''), p.get('licenseDeclared', 'NOASSERTION'), sep='\t', file=f)
