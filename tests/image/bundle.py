"""Prepare a local source bundle from the two native CI reports. Never uploads."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import time
import base64
import zipfile
from urllib.error import URLError
from urllib.parse import quote

from sources import candidates, checksums, debian, fetch, fetch_selected


def index_sources(text, wanted):
    # Read only records from the APT-verified Sources lists.
    packages = {}
    for record in text.split('\n\n'):
        if not record.startswith('Package: '):
            continue
        fields = dict(line.split(': ', 1) for line in record.splitlines()
                      if not line.startswith(' ') and ': ' in line)
        key = fields['Package'], fields['Version']
        if key not in wanted:
            continue
        directory = fields['Directory']
        repo = 'debian-security' if directory.startswith('pool/updates/') else 'debian'
        files = re.findall(r'^ ([0-9a-f]{64}) +\d+ +(\S+)$', record, re.M)
        if not any(filename.endswith('.dsc') for _, filename in files) or len(files) < 2:
            raise ValueError(f'Incomplete source index for {key}')
        packages[key] = [(f'https://deb.debian.org/{repo}/{directory}/{filename}', sha)
                         for sha, filename in files]
    return packages


def signed_index():
    image, = re.findall(r'^FROM (python:\S+@sha256:[a-f0-9]+)', Path('Dockerfile').read_text(), re.M)
    return subprocess.check_output(['docker', 'run', '--rm', image, 'bash', '-ec', r"""
        sed -i 's/^Types: deb$/Types: deb-src/' /etc/apt/sources.list.d/debian.sources
        apt-get update -qq -o APT::Update::Error-Mode=any >&2
        for f in /var/lib/apt/lists/*_Sources*; do
            /usr/lib/apt/apt-helper cat-file "$f" | awk '/^(Package:|Version:|Directory:|Checksums-Sha256:| [a-f0-9]{64} |$)/'
        done
    """], text=True)


def selection(reports):
    wanted, include = set(), set()
    for report in reports:
        copyright_files = (report/'copyright.txt').read_text(encoding='utf8', errors='replace')
        notices = dict(re.findall(r'^=== /usr/share/doc/([^/]+)/copyright\n(.*?)(?=^=== /usr/share/doc/|\Z)',
                                  copyright_files, re.M | re.S))
        for line in (report/'debian.tsv').read_text().splitlines():
            package, _, source, version = line.split('\t')
            if not re.fullmatch(r'[a-z0-9][a-z0-9+.-]*', source) or not re.fullmatch(r'[0-9][\w.+:~-]*', version):
                raise ValueError('Invalid Debian source coordinates')
            wanted.add((source, version))
            notice = notices.get(package.split(':')[0], '')
            if not notice or re.search(r'General Public License|Mozilla Public|\b(?:[AL]?GPL|MPL|CDDL|EPL|EUPL|GFDL)', notice, re.I):
                include.add((source, version))
        include.update((name, version) for kind, name, version, reason, _ in candidates(report)
                       if kind == 'debian' and reason == 'copyleft')
    return wanted, include


def collect(key, records, root, reuse=None):
    name, version = key
    folder = root/'debian'/name/version.replace(':', '_')
    for attempt in range(3):
        try:
            if not records or attempt == 2:
                debian(name, version, folder)
            else:
                for url, sha in records:
                    path = folder/url.rsplit('/', 1)[1]
                    if reuse and not path.exists():
                        old = reuse/path.relative_to(root)
                        if old.is_file():
                            path.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(old, path)
                    fetch(url, path, sha)
            return
        except (URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise
            time.sleep(2)


def paho_source(report, root):
    """Match Eclipse Paho to the Go module checksum embedded in go2rtc."""
    module = 'github.com/eclipse/paho.mqtt.golang'
    version, expected = next(line.split()[2:] for line in (report/'go.txt').read_text().splitlines()
                             if line.startswith(f'\tdep\t{module}\t'))
    path = root/f'paho-{version}.zip'
    fetch(f'https://proxy.golang.org/{module}/@v/{version}.zip', path)
    digest = hashlib.sha256()
    with zipfile.ZipFile(path) as archive:
        for name in sorted(archive.namelist()):
            digest.update(f'{hashlib.sha256(archive.read(name)).hexdigest()}  {name}\n'.encode())
    if 'h1:' + base64.b64encode(digest.digest()).decode() != expected:
        raise ValueError('Paho module mismatch')


def bundle(reports, root, reuse=None):
    arches = set()
    for report in reports:
        arch = (report/'image.txt').read_text().split()[0]
        arches.add(arch)
        digest = hashlib.sha256((report/'manifest.json').read_bytes()).hexdigest()
        if (report/'digest').read_text().strip() != 'sha256:' + digest:
            raise ValueError('Manifest digest mismatch')
    if arches != {'amd64', 'arm64'}:
        raise ValueError('Both architectures required')
    wanted, include = selection(reports)
    if not {'ffmpeg', 'x264', 'x265', 'bash', 'coreutils'} <= {k[0] for k in include}:
        raise ValueError('Incomplete source inventory')
    packages = index_sources(signed_index(), wanted)
    root.mkdir(parents=True)
    with (root/'debian-sources.tsv').open('w', newline='\n') as out:
        for name, version in sorted(wanted):
            url = f'https://snapshot.debian.org/package/{quote(name)}/{quote(version, safe="")}/'
            print(name, version, 'included' if (name, version) in include else 'reference', url, sep='\t', file=out)
    print(f'{len(include)} source packages selected from {len(wanted)} Debian versions', flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda k: collect(k, packages.get(k), root, reuse), sorted(include)))
    rows = {row for report in reports for row in candidates(report) if row[0] == 'pypi'}
    names = {row[1] for row in rows if row[3] == 'copyleft'}
    if not {'certifi', 'python-kasa'} <= names:
        raise ValueError('Incomplete Python inventory')
    fetch_selected(rows, root, names)
    for report in reports:
        paho_source(report, root)
        dest = root/(report/'image.txt').read_text().split()[0]
        dest.mkdir()
        for filename in ('digest', 'manifest.json', 'debian.tsv', 'licenses.tsv', 'go.txt', 'media.txt', 'sbom.spdx.json'):
            shutil.copyfile(report/filename, dest/filename)
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    subprocess.run(['git', 'archive', '--format=tar.gz', '-o', root/'akealens.tar.gz', commit], check=True)
    (root/'README.txt').write_text(f"""Akealens {commit}
Match the manifest digest in amd64/ or arm64/ to the downloaded image.
akealens.tar.gz includes the application, licenses, Dockerfile and build scripts.
debian-sources.tsv maps exact Debian source versions to folders or archive links.
Debian folders include original sources and Debian changes. Extract with dpkg-source -x FILE.dsc.
Python source releases are in pypi/. Eclipse Paho is included as a Go module zip. See THIRD_PARTY_NOTICES.md in the project archive.
Verify the extracted files with sha256sum --check SHA256SUMS.
""", encoding='utf8')
    checksums(root)
    archive = root.with_name(root.name + '.tar')
    with tarfile.open(archive, 'x') as tar:
        def anonymous(info):
            info.uid = info.gid = 0
            info.uname = info.gname = ''
            return info
        tar.add(root, arcname='akealens-sources', filter=anonymous)
    with archive.open('rb') as f:
        print(hashlib.file_digest(f, 'sha256').hexdigest(), archive)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('reports', type=Path, nargs=2)
    parser.add_argument('--reuse', type=Path, help='Reuse previously extracted Debian files after hash verification')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    bundle(args.reports, args.output, args.reuse)
