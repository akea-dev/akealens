"""Exercise create-admin through the same entry point as Docker Compose."""
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing

from cryptography.fernet import Fernet


class CreateAdminTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name)
        self.env = dict(
            os.environ,
            DATA_DIR=str(self.data),
            SECRET_KEY=secrets.token_hex(32),
            ENCRYPTION_KEY=Fernet.generate_key().decode(),
            PUBLIC_URL="https://camera.example.com",
            ADMIN_USERNAME="demo",
        )

    def create(self, password):
        return subprocess.run(
            [sys.executable, "-m", "akealens", "create-admin"],
            cwd=Path(__file__).resolve().parents[1] / "source",
            env=dict(self.env, ADMIN_PASSWORD=password),
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
        )

    def users(self):
        with closing(sqlite3.connect(self.data / "tapo.db")) as db:
            return db.execute("SELECT username, role FROM users").fetchall()

    def test_success_then_duplicate(self):
        result = self.create(secrets.token_urlsafe(24))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "Administrator demo created.")
        self.assertEqual(result.stderr, "")
        self.assertEqual(self.users(), [("demo", "admin")])

        duplicate = self.create(secrets.token_urlsafe(24))
        self.assertEqual(duplicate.returncode, 1)
        self.assertIn("That username already exists.", duplicate.stderr)
        self.assertEqual(duplicate.stdout, "")
        self.assertEqual(self.users(), [("demo", "admin")])

    def test_short_password(self):
        result = self.create("short")
        self.assertEqual(result.returncode, 1)
        self.assertIn("password must have at least", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.users(), [])
