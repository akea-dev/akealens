"""Separate automatic release blockers from findings requiring a release decision."""
from collections import Counter
import json
from pathlib import Path
import sys


def evaluate(results, catalog):
    entries = catalog['vulnerabilities']
    known = {row['cveID'] for row in entries}
    if not known or len(known) != catalog['count'] or not catalog['catalogVersion']:
        raise ValueError('Incomplete KEV catalog')
    classes = {r.get('Class') for r in results}
    if not {'os-pkgs', 'lang-pkgs'} <= classes or not any(r.get('Licenses') for r in results):
        raise ValueError('Missing OS, language or license scan')
    blocked = Counter()
    findings = []
    for result in results:
        if result.get('Secrets'):
            blocked['secret'] += len(result['Secrets'])
        for license in result.get('Licenses', []):
            if license['Severity'] == 'CRITICAL':
                blocked['critical license'] += 1
        for item in result.get('Vulnerabilities', []):
            severity, identifier = item['Severity'], item['VulnerabilityID']
            reason = ''
            if identifier in known:
                reason = 'known exploitation'
            elif severity == 'CRITICAL' and item.get('FixedVersion'):
                reason = 'critical with fix'
            if reason:
                blocked[reason] += 1
            findings.append(dict(id=identifier, package=item['PkgName'], installed=item['InstalledVersion'],
                                 fixed=item.get('FixedVersion'), severity=severity,
                                 target=result['Target'], action=reason or (
                                     'review' if severity in ('CRITICAL', 'HIGH') else 'track')))
    return findings, blocked


def main(root, kev):
    packages = json.loads((root/'sbom.spdx.json').read_bytes())['packages']
    names = {p['name'].lower() for p in packages}
    if not {'ffmpeg', 'python-kasa', 'flask', 'github.com/alexxit/go2rtc'} <= names:
        sys.exit('Missing required component in SBOM')
    if {'playwright', 'pytest', 'selenium'} & names:
        sys.exit('Unexpected development dependencies')
    results = json.loads((root/'trivy.json').read_bytes())['Results']
    catalog = json.loads(kev.read_bytes())
    findings, blocked = evaluate(results, catalog)
    # Never upload raw scanner output, which could contain secret values.
    report = dict(catalog=catalog['catalogVersion'], blockers=blocked, findings=findings)
    (root/'risk.json').write_text(json.dumps(report, sort_keys=True, indent=2) + '\n')
    print('CISA KEV', catalog['catalogVersion'])
    print('Package findings', dict(Counter(v['severity'] for v in findings)))
    print('Distinct high/critical IDs', len({v['id'] for v in findings
                                            if v['severity'] in ('HIGH', 'CRITICAL')}))
    previous = set(Path(__file__).with_name('beta10-review.txt').read_text().splitlines())
    current = {v['id'] for v in findings if v['severity'] in ('HIGH', 'CRITICAL')}
    print('New high/critical IDs since Beta 10', sorted(current - previous))
    print('No longer high/critical since Beta 10', sorted(previous - current))
    print('Automatic blockers', dict(blocked))
    if blocked:
        sys.exit('Release blocked')
    print('Manual risk and distribution approval required before promotion.')


if __name__ == '__main__':
    main(Path(sys.argv[1]), Path(sys.argv[2]))
