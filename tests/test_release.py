"""Offline release rehearsal. The real shell entry points run with inert network tools."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name)
        (root / 'tests/image').mkdir(parents=True)
        (root / 'source/akealens').mkdir(parents=True)
        for script in ['release.py', 'review.sh', 'publish.sh']:
            shutil.copy(ROOT / 'tests/image' / script, root / 'tests/image')
        for command in ['docker', 'skopeo', 'gh', 'curl', 'gpg']:
            tool = root / command
            tool.write_text('#!/bin/sh\necho called >> called\nexit 77\n')
            tool.chmod(0o700)
        self.env = dict(os.environ, PATH=f'{root}:{os.environ["PATH"]}', GITHUB_ACTOR='test', GH_TOKEN='test')

    def seed(self, suffix):
        version = '1.0.0'
        build = '26Q4.1' + suffix
        tag = 'v' + version + suffix
        for key, val in [('RELEASE_TAG', tag), ('VERSION', version), ('BUILD', build),
                         ('source/akealens/__init__.py', f'__version__ = "{version}"\n__build__ = "{build}"'),
                         ('Dockerfile', f'LABEL org.opencontainers.image.version="{tag[1:]}"')]:
            (self.root / key).write_text(val + '\n')
        return tag

    def command(self, *args):
        return subprocess.run(args, cwd=self.root, env=self.env, capture_output=True, text=True, timeout=5)

    def test_checked_out_identity(self):
        subprocess.run(['python3', 'tests/image/release.py'], cwd=ROOT, check=True)

    def test_channels(self):
        for suffix, channel in [('-beta.15', 'beta'), ('-rc.1', 'rc'), ('-rc.2', 'rc'), ('', 'latest')]:
            with self.subTest(suffix=suffix):
                tag = self.seed(suffix)
                plan = json.loads(self.command('python3', 'tests/image/release.py').stdout)
                self.assertEqual((plan['tag'], plan['channel'], plan['prerelease']), (tag, channel, bool(suffix)))
                github = self.command('python3', 'tests/image/release.py', '--github-type')
                self.assertEqual(github.stdout.strip(), json.dumps(bool(suffix)))
                result = self.command('bash', 'tests/image/publish.sh', '--dry-run')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.split(), ['ghcr.io/akea-dev/akealens:' + x for x in (tag, channel)])
                self.assertFalse((self.root / 'called').exists())

    def rejected(self):
        for script in ['review.sh', 'publish.sh']:
            result = self.command('bash', 'tests/image/' + script)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('release.py: error:', result.stderr)
            self.assertFalse((self.root / 'called').exists())

    def test_invalid_tags(self):
        for suffix in ['-dev.1', '-rc.', '-rc.0', '-rc.01', '-rc.-1', '-rc.1.0', '-rc.1a', '-beta.0', '+build']:
            with self.subTest(suffix=suffix):
                self.seed(suffix)
                self.rejected()

    def test_inconsistent_metadata(self):
        for path, old, new in [('VERSION', '1.0.0', '1.0.1'), ('BUILD', 'rc.1', 'rc.2'),
                               ('source/akealens/__init__.py', 'rc.1', 'beta.1'),
                               ('source/akealens/__init__.py', '1.0.0', '1.0.2'),
                               ('Dockerfile', '-rc.1', ''), ('RELEASE_TAG', 'v1.', 'v01.')]:
            with self.subTest(path=path, old=old):
                self.seed('-rc.1')
                file = self.root / path
                file.write_text(file.read_text().replace(old, new))
                self.rejected()
