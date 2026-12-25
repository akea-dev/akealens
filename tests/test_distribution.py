"""Offline tests for candidate classification and source selection."""
import importlib.util
import sys
from unittest.mock import patch
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


def script(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent/'image'/f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = script('gate')
sources = script('sources')
with patch.dict(sys.modules, sources=sources):
    bundle = script('bundle')


class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.kev = dict(catalogVersion='fixture', count=1, vulnerabilities=[dict(cveID='known')])
        self.os = dict(Class='os-pkgs', Target='debian', Licenses=[dict(Severity='HIGH')])
        self.results = [self.os, dict(Class='lang-pkgs')]

    def test_blockers_and_review_are_distinct(self):
        self.os['Vulnerabilities'] = [
            dict(PkgName='lib', InstalledVersion='1', Severity=severity,
                 VulnerabilityID=identifier, FixedVersion=fix)
            for identifier, severity, fix in [('known', 'MEDIUM', ''), ('critical', 'CRITICAL', '2'),
                                               ('open', 'CRITICAL', ''), ('high', 'HIGH', '2')]]
        findings, blocked = gate.evaluate(self.results, self.kev)
        self.assertEqual(blocked, {'critical with fix': 1, 'known exploitation': 1})
        self.assertEqual([f['action'] for f in findings[2:]], ['review', 'review'])
        self.os['Vulnerabilities'] = self.os['Vulnerabilities'][2:]
        self.assertFalse(gate.evaluate(self.results, self.kev)[1])

    def test_secrets_critical_license_and_missing_scans(self):
        self.os.update(Secrets=[dict(Match='test')], Licenses=[dict(Severity='CRITICAL')])
        self.assertEqual(gate.evaluate(self.results, self.kev)[1], {'secret': 1, 'critical license': 1})
        with self.assertRaises(ValueError):
            gate.evaluate([self.os], self.kev)
        with self.assertRaises(ValueError):
            gate.evaluate(self.results, dict(self.kev, vulnerabilities=[]))

    def test_source_index_matches_exact_debian_revision(self):
        record = ('Package: demo\nVersion: 1:2-3\nChecksums-Sha256:\n'
                  f' {"a"*64} 120 demo.dsc\n {"b"*64} 200 demo.tar.xz\n'
                  'Directory: pool/updates/main/d/demo\n')
        self.assertFalse(bundle.index_sources(record, {('demo', '1:2-2')}))
        key = ('demo', '1:2-3')
        files = bundle.index_sources(record, {key})[key]
        self.assertEqual(files[0], ('https://deb.debian.org/debian-security/pool/updates/main/d/demo/demo.dsc', 'a'*64))
        with self.assertRaises(ValueError):
            bundle.index_sources(record.replace('demo.dsc', 'other.txt'), {key})

    def test_portable_checksums(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'pkg').mkdir()
            (root/'pkg'/'source').write_bytes(b'abc')
            sources.checksums(root)
            self.assertEqual((root/'SHA256SUMS').read_bytes(),
                             b'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad  pkg/source\n')

    def test_group_by_source_and_version(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for env in ('local', 'akealens-camera'):
                (root/f'{env}.json').write_text(json.dumps(dict(installed=[])))
            (root/'licenses.tsv').write_text('liba\t1\tLGPL-2.1-only\nlibb\t1\tMIT\nlibc\t1\tBSD-2-Clause\n')
            (root/'debian.tsv').write_text('liba:arm64\t1+b1\ta\t1\nlibb\t1\ta\t1\nlibc\t1\tc\t1\nx\t2\tx\t2\n')
            rows = list(sources.candidates(root))
            self.assertEqual(rows, [('debian', 'a', '1', 'copyleft', 'liba,libb'),
                                    ('debian', 'x', '2', 'unknown', 'x')])
            with self.assertRaises(ValueError):
                sources.fetch_selected(rows, root, {'missing'})
