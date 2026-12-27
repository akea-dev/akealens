"""Functional guards for the two standalone measurements. No timing limits."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from measure_overview import prepare, overview


class MeasurementTest(unittest.TestCase):
    def test_small_overview(self):
        with TemporaryDirectory() as directory:
            client, db, monitor = prepare(Path(directory), windows=2)
            try:
                for days, camera in ((1, 0), (7, 1), (30, 2)):
                    self.assertIn(b'id="incidents"', overview(client, days, camera).data)
            finally:
                db.close()
