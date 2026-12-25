"""Collect matching source inputs from native image reports without executing packages.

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


def collect(report, root):
    for env in ('local', 'akealens-camera'):
        for item in json.loads((report/f'{env}.json').read_text())['installed']:
            meta = item['metadata']
            name, version = meta['name'], meta['version']
            with urlopen(f'https://pypi.org/pypi/{name}/{version}/json', timeout=60) as response:
                sdist, = [x for x in json.load(response)['urls'] if x['packagetype'] == 'sdist']
            fetch(sdist['url'], root/'pypi'/Path(sdist['filename']).name, sdist['digests']['sha256'])
    py = (report/'python-version.txt').read_text().split()[1]
    fetch(f'https://www.python.org/ftp/python/{py}/Python-{py}.tar.xz', root/f'Python-{py}.tar.xz')
    lines = (report/'go.txt').read_text().splitlines()
    go = lines[0].split()[-1]
    fetch(f'https://go.dev/dl/{go}.src.tar.gz', root/f'{go}.src.tar.gz')
    revision, = [line.split('=')[-1] for line in lines if 'vcs.revision=' in line]
    fetch(f'https://codeload.github.com/AlexxIT/go2rtc/tar.gz/{revision}', root/f'go2rtc-{revision}.tar.gz')
    for line in lines:
        if line.strip().startswith('dep\t'):
            _, module, version, check = line.split()
            mod = json.loads(subprocess.check_output(['go', 'mod', 'download', '-json', module+'@'+version]))
            if mod['Sum'] != check:
                raise ValueError(module)
            dest = root/'go'/module/version
            dest.mkdir(exist_ok=True, parents=True)
            for field in ('GoMod', 'Zip', 'Info'):
                shutil.copyfile(mod[field], dest/Path(mod[field]).name)
    for name, version in sorted({tuple(line.split('\t')[2:]) for line in
                                 (report/'debian.tsv').read_text().splitlines()}):
        print(name, version, flush=True)
        debian(name, version, root/'debian'/name/version.replace(':', '_'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    parser.add_argument('reports', type=Path, nargs=2)
    args = parser.parse_args()
    root = args.output
    root.mkdir(exist_ok=True, parents=True)
    subprocess.run(['git', 'archive', '--format=tar.gz', '-o', root/'akealens.tar.gz', 'HEAD'], check=True)
    for report in args.reports:
        collect(report, root)
    with (root/'SHA256SUMS').open('w') as sums:
        for path in sorted(root.rglob('*')):
            if path.is_file() and path != root/'SHA256SUMS':
                with path.open('rb') as f:
                    print(hashlib.file_digest(f, 'sha256').hexdigest(), ' ', path.relative_to(root), sep='', file=sums)
