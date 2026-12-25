"""Release blockers. Human review of notices and corresponding source is separate."""
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
packages = json.loads((root/'sbom.spdx.json').read_text())['packages']
names = {p['name'].lower() for p in packages}
assert {'ffmpeg', 'python-kasa', 'flask'} <= names
assert not {'playwright', 'pytest', 'selenium'} & names
results = json.loads((root/'trivy.json').read_text())['Results']
assert any(r.get('Class') == 'os-pkgs' for r in results)
assert any(r.get('Class') == 'lang-pkgs' for r in results)
assert any(r.get('Licenses') for r in results)
from collections import Counter
vulns = [v for result in results for v in result.get('Vulnerabilities', [])]
print('Package findings', dict(Counter(v['Severity'] for v in vulns)))
print('Distinct high/critical IDs', len({v['VulnerabilityID'] for v in vulns
                                         if v['Severity'] in ('HIGH', 'CRITICAL')}))
# Copyleft triggers the separate corresponding-source review, not a blanket ban.
blocked = []
for result in results:
    for group in ('Vulnerabilities', 'Licenses', 'Secrets'):
        for item in result.get(group, []):
            if (group == 'Secrets' or (group == 'Vulnerabilities' and item.get('Severity') in ('HIGH', 'CRITICAL'))
                    or (group == 'Licenses' and item.get('Severity') == 'CRITICAL')):
                blocked.append((group, item.get('PkgName'), item.get('VulnerabilityID') or item.get('Name')))
if blocked:
    print('Blocked findings', dict(Counter(b[0] for b in blocked)))
    sys.exit('Release review required')
