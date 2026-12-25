"""List review candidates offline. Only --fetch downloads selected sources.

Run from a clean checkout of the candidate commit. Output is private review
material until provenance, completeness, patches and rights are checked.
"""
import argparse
import hashlib
import json
import re
import subprocess
import shutil
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen


def fetch(url, path, digest=None, algorithm='sha256'):
    path.parent.mkdir(exist_ok=True, parents=True)
    if not path.exists():
        tmp = path.with_suffix(path.suffix + '.part')
        with urlopen(url, timeout=120) as response, tmp.open('wb') as output:
            shutil.copyfileobj(response, output)
        tmp.replace(path)
    with path.open('rb') as f:
        if digest and hashlib.file_digest(f, algorithm).hexdigest() != digest:
            raise ValueError(f'Checksum failure for {path}')


def debian(name, version, folder):
    base = 'https://snapshot.debian.org'
    url = f'{base}/mr/package/{quote(name)}/{quote(version, safe="")}/srcfiles?fileinfo=1'
    with urlopen(url, timeout=60) as response:
        record = json.load(response)
    files = {}
    for entry in record['result']:
        key = entry['hash']
        filename = record['fileinfo'][key][0]['name']
        if Path(filename).name != filename or not re.fullmatch(r'[0-9a-f]{40}', key):
            raise ValueError(filename)
        files[filename] = key
    dsc, = [f for f in files if f.endswith('.dsc')]
    fetch(f'{base}/file/{files[dsc]}', folder/dsc, files[dsc], 'sha1')
    control = (folder/dsc).read_text()
    if f'Version: {version}\n' not in control or f'Source: {name}\n' not in control:
        raise ValueError(dsc)
    hashes = dict((n, h) for h, n in re.findall(r'^ ([0-9a-f]{64}) +\d+ +(\S+)$', control, re.M))
    if not hashes or set(hashes) != set(files) - {dsc}:
        raise ValueError(f'Incomplete Debian source {name}')
    for filename, sha in hashes.items():
        fetch(f'{base}/file/{files[filename]}', folder/filename, sha)


def candidates(report, selected=()):
    """Group binaries by exact source release. Unknown terms need review."""
    licenses = {}
    for line in (report/'licenses.tsv').read_text(encoding='utf8').splitlines():
        name, _, declared = line.split('\t', 2)
        licenses.setdefault(name.lower(), set()).add(declared)
    groups = {}
    for line in (report/'debian.tsv').read_text().splitlines():
        binary, _, source, version = line.split('\t')
        groups.setdefault(('debian', source, version), set()).add(binary.split(':')[0])
    for env in ('local', 'akealens-camera'):
        for item in json.loads((report/f'{env}.json').read_bytes())['installed']:
            meta = item['metadata']
            name = meta['name'].lower()
            groups.setdefault(('pypi', name, meta['version']), set()).add(name)
    for key, binaries in sorted(groups.items()):
        terms = set().union(*(licenses.get(b.lower(), {'NOASSERTION'}) for b in binaries))
        if any(re.search(r'GPL|MPL|EPL|CDDL|CPL|EUPL|OSL|GFDL', t, re.I) for t in terms):
            reason = 'copyleft'
        elif any('NOASSERTION' in t or 'LicenseRef-' in t or not t for t in terms):
            reason = 'unknown'
        elif key[1] in selected:
            reason = 'manual'
        else:
            continue
        yield (*key, reason, ','.join(sorted(binaries)))


def fetch_selected(rows, root, selected):
    missing = selected - {name for _, name, *_ in rows}
    if missing:
        raise ValueError(f'Unknown selection: {sorted(missing)}')
    for kind, name, version in sorted({row[:3] for row in rows if row[1] in selected}):
        if not re.fullmatch(r'[\w.+-]+', name) or not re.fullmatch(r'[\w.+:~-]+', version):
            raise ValueError(name)
        if {name, version} & {'.', '..'}:
            raise ValueError(name)
        if kind == 'debian':
            debian(name, version, root/'debian'/name/version.replace(':', '_'))
        else:
            with urlopen(f'https://pypi.org/pypi/{name}/{version}/json', timeout=60) as response:
                sdist, = [x for x in json.load(response)['urls'] if x['packagetype'] == 'sdist']
            fetch(sdist['url'], root/'pypi'/Path(sdist['filename']).name, sdist['digests']['sha256'])


def checksums(root):
    with (root/'SHA256SUMS').open('w', encoding='utf8', newline='\n') as sums:
        for path in sorted(root.rglob('*')):
            if path.is_file() and path != root/'SHA256SUMS':
                with path.open('rb') as f:
                    digest = hashlib.file_digest(f, 'sha256').hexdigest()
                print(f'{digest}  {path.relative_to(root).as_posix()}', file=sums)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('reports', type=Path, nargs='+')
    parser.add_argument('--fetch', nargs='+', metavar='SOURCE')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    rows = sorted({row for report in args.reports for row in candidates(report, args.fetch or ())})
    for row in rows:
        print(*row, sep='\t')
    if args.fetch:
        if not args.output:
            parser.error('Supply a new --output directory for selected source packages')
        root = args.output
        root.mkdir(parents=True)
        fetch_selected(rows, root, set(args.fetch))
        subprocess.run(['git', 'archive', '--format=tar.gz', '-o', root/'akealens.tar.gz', 'HEAD'], check=True)
        checksums(root)
