"""Run each command in a fresh process against a disposable session."""
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class ExitTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.page = self.folder / "EXIT.md"
        self.ledger = self.folder / "exit.sqlite3"

    def cli(self, *args, status=0):
        proc = subprocess.run(
            [sys.executable, "-B", Path(__file__).with_name("exit_file.py"),
             "--dir", self.folder, *args], capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, status, proc.stderr + proc.stdout)
        if args == ("gate",) and status in (0, 1):
            self.assertEqual(proc.stdout, self.page.read_text())
        return proc.stdout

    def test_gate_replaces_stale_pass_and_names_blocker(self):
        self.cli("gate")
        key = self.cli("open", "Report failure").strip()
        self.assertIn(f"#{key} Report failure", self.cli("gate", status=1))

    def test_close_passes(self):
        key = self.cli("open", "Verify export").strip()
        self.cli("close", key)
        self.assertNotIn("Verify export", self.cli("gate"))

    def test_missing_and_blank_reasons_refused(self):
        key = self.cli("open", "Review").strip()
        self.cli("carry", key, status=2)
        self.cli("carry", key, " \t", status=2)
        self.cli("gate", status=1)

    def test_carry_default_handoff(self):
        key = self.cli("open", "Send reply").strip()
        self.cli("carry", key, "Waiting for review")
        self.assertIn("Waiting for review → Next session handoff in EXIT.md", self.cli("gate"))

    def test_destination(self):
        key = self.cli("open", "Check result").strip()
        self.cli("carry", key, "Pending", "--to", " ", status=2)
        self.cli("carry", key, "Pending", "--to", "Review queue")
        self.assertIn("Pending → Review queue", self.cli("gate"))

    def test_restart_persists_id_time_and_state(self):
        key = self.cli("open", "Read receipt").strip()
        db = sqlite3.connect(self.ledger)
        self.addCleanup(db.close)
        row = db.execute("SELECT * FROM loops").fetchone()
        self.assertEqual(row[0], int(key))
        self.assertRegex(row[1], r"^\d{4}-\d\d-\d\dT.*Z$")
        self.assertEqual(row[2:], ("Read receipt", "open", None, None))
        self.cli("render")
        self.assertIn("Read receipt", self.page.read_text())

    def test_terminal_and_unknown_ids_refused(self):
        self.cli("close", "42", status=2)
        key = self.cli("open", "Test").strip()
        self.cli("close", key)
        self.cli("carry", key, "Later", status=2)

    def test_missing_ledger_after_render(self):
        self.cli("open", "Unfinished")
        self.cli("render")
        self.ledger.unlink()
        self.cli("gate", status=2)
        self.assertIn("Unfinished", self.page.read_text())

    def test_truncated_ledger_cannot_pass(self):
        self.cli("open", "Unfinished")
        self.ledger.write_bytes(b"")
        self.cli("gate", status=2)
        self.assertFalse(self.page.exists())
