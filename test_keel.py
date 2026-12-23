"""Portable synthetic tests."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from keel import Document, Fact, Keel, UNKNOWN
from migrate import migrate


META = dict(source="note:2", date="2026-12-18", recheck="2026-12-25")
HERE = Path(__file__).resolve().parent


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=HERE)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "store.db"
        self.day = date(2026, 12, 20)
        self.k = self.enterContext(Keel(self.path, create=True, today=lambda: self.day))

    def cli(self, *args):
        return subprocess.run([sys.executable, str(HERE / "keel.py"), str(self.path), *args],
                              capture_output=True, text=True)

    def test_create_only_and_missing(self):
        self.assertIs(self.k.get("key"), UNKNOWN)
        with self.assertRaises(KeyError):
            self.k.supersede("key", "never", **META)
        row = self.k.put("key", "UNKNOWN", **META)
        with self.assertRaises(ValueError):
            self.k.put("key", "other", **META)
        self.assertEqual(self.k.get("key"), Fact(row, "key", "UNKNOWN", **META, superseded_by=None))
        self.assertEqual(self.k.archive("key"), [])

    def test_archive_chain_and_provenance(self):
        raw = "  λ\x00\r\n→ § \t "
        a = self.k.put("name", raw, **META)
        self.k.put("elsewhere", "other", **META)
        b = self.k.supersede("name", "middle", **dict(META, source="journal:1"))
        c = self.k.supersede("name", "last", **dict(META, date="2026-12-19"))
        expected = [Fact(a, "name", raw, **META, superseded_by=b),
                    Fact(b, "name", "middle", "journal:1", META["date"], META["recheck"], c)]
        with Keel(self.path, today=lambda: self.day) as k:
            self.assertEqual(k.archive("name"), expected)
            self.assertEqual(k.get("name"), Fact(c, "name", "last", "note:2",
                                                  "2026-12-19", "2026-12-25", None))
            self.assertEqual(k.get("elsewhere").value, "other")
            self.assertEqual(k.check(), [])

    def test_expiry_at_boundary_never_revives_older_fact(self):
        self.k.put("name", "long lived", **META)
        self.k.supersede("name", "short lived", **dict(META, recheck="2026-12-21"))
        section, = self.k.lookup("name")
        self.assertEqual(self.k.open_section(section).value, "short lived")
        for day in (21, 22, 29):
            self.day = date(2026, 12, day)
            self.assertIs(self.k.get("name"), UNKNOWN)
            self.assertIs(self.k.open_section(section), UNKNOWN)
        with self.assertRaises(ValueError):
            self.k.put("name", "again", **META)
        self.k.supersede("name", "renewed", source="recheck", date="2026-12-29",
                         recheck="2026-12-30")
        self.assertEqual(self.k.get("name").value, "renewed")
        self.assertEqual(len(self.k.archive("name")), 2)

    def test_future_hidden(self):
        self.day = date(2026, 12, 17)
        self.k.put("name", "future", **META)
        self.assertIs(self.k.get("name"), UNKNOWN)
        self.day = date(2026, 12, 18)
        self.assertEqual(self.k.get("name").value, "future")

    def test_invalid_provenance(self):
        for bad in (dict(date="2026-02-29"), dict(date="20261218"), dict(recheck=""),
                    dict(recheck="2025-01-01"), dict(source="  "), dict(source=None)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.k.put("name", "bad", **dict(META, **bad))
        self.assertEqual(self.k.index(), "")
        self.k.put("name", "first", **META)
        with self.assertRaises(ValueError):
            self.k.supersede("name", "older", **dict(META, date="2026-12-17"))

    def test_batch_rolls_back_documents_facts_and_pointers(self):
        with self.assertRaises(ValueError), self.k.batch():
            self.k.record("a", b"archive", "first")
            self.k.put("key", "x", **META)
            self.k.put("key", "duplicate", **META)
        self.assertEqual(self.k.index(), "")
        self.assertIs(self.k.get("key"), UNKNOWN)
        self.assertEqual(self.k.check(), [])

    def test_racing_supersessions_have_one_winner_with_expected_id(self):
        base = self.k.put("name", "first", **META)
        barrier = Barrier(2)
        def race(value):
            with Keel(self.path) as store:
                barrier.wait(timeout=5)
                try:
                    return store.supersede("name", value, expected_id=base, **META)
                except ValueError:
                    return None

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(race, ["A", "B"]))
        self.assertCountEqual(results, [None, self.k.get("name").id])
        self.assertEqual(len(self.k.archive("name")), 1)
        self.assertEqual(self.k.check(), [])

    def test_sql_guards(self):
        self.k.put("a", "text", **META)
        self.k.record("doc", b"raw", "record")
        for table in ("versions", "documents"):
            for sql in (f"DELETE FROM {table}", f"UPDATE {table} SET id=8"):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.k._db.execute(sql)
        for previous, key in ((None, "a"), (1, "b")):
            with self.assertRaises(sqlite3.IntegrityError):
                self.k._db.execute("INSERT INTO versions VALUES(2,?,'v','s','d','r',?)",
                                   (key, previous))

    def test_pointers_stay_stable_and_pure(self):
        root = self.k.put("name", "unpublished", trigger="identity", **META)
        index = f"- identity → §F{root}\n"
        self.k.supersede("name", "revised", **META)
        self.assertEqual(self.k.index(), index)
        self.assertEqual(self.k.check(index), [])
        self.assertEqual(self.k.open_section(f"§F{root}").value, "revised")
        self.assertEqual(self.k.lookup("unknown"), [])
        with self.assertRaises(KeyError):
            self.k.open_section("§F2")
        for bad in ("", "a → §F2", "line\nbreak", "2026-12-20", " "):
            with self.assertRaises(ValueError):
                self.k.put("test", "bad", trigger=bad, **META)

    def test_archive_document_is_byte_exact_and_separate(self):
        raw = b"\x00\xff\r\n"
        section = self.k.record("memory/n", raw, "shared")
        self.k.put("name", "value", trigger="shared", **META)
        self.assertEqual(len(self.k.lookup("shared")), 2)
        self.assertEqual(self.k.open_section(section), Document("memory/n", raw))
        self.assertEqual(self.k.check(), [])

    def test_orphan_fails_cli(self):
        self.k.put("name", "value", **META)
        self.k._db.execute("DELETE FROM pointers")
        self.assertEqual(self.k.check(), ["store orphan §F1"])
        result = self.cli("check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("orphan §F1", result.stderr)

    def test_dangling_fails_cli(self):
        self.k._db.execute("INSERT INTO pointers VALUES('missing','§A999')")
        self.assertEqual(self.k.check(), ["store dangling §A999"])
        result = self.cli("check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("dangling §A999", result.stderr)

    def test_export_audit(self):
        self.k.record("doc", b"data", "journal")
        p = self.path.with_suffix(".md")
        p.write_text(self.k.index(), encoding="utf8")
        self.assertEqual(self.cli("check", "--index", p).returncode, 0)
        p.write_text("- journal → §F404\nextra text\n", encoding="utf8")
        result = self.cli("check", "--index", p)
        self.assertEqual(result.returncode, 1)
        for reason in ("orphan", "dangling", "malformed"):
            self.assertIn(reason, result.stderr)


class MigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=HERE)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "out.db"
        self.plan = self.root / "plan.json"
        self.files = {"MEMORY.md": b"first\r\n", "memory/n.md": "λ second".encode()}
        (self.root / "memory").mkdir()
        for path, raw in self.files.items():
            (self.root / path).write_bytes(raw)
        self.entries = [
            dict(path=p, trigger=t, sha256=hashlib.sha256(self.files[p]).hexdigest(), spans=[span])
            for p, t, span in [("MEMORY.md", "overview", ["put", "name", 1, 1, 5]),
                               ("memory/n.md", "note", ["supersede", "name", 1, 3, 6])]]

    def run_import(self):
        self.plan.write_text(json.dumps(dict(date=META["date"], files=self.entries)))
        return migrate(self.root, self.db, META["recheck"], self.plan)

    def test_copy_round_trip(self):
        info = self.run_import()
        with Keel(self.db, today=lambda: date(2026, 12, 19)) as store:
            self.assertEqual(store.get("name").value, "second")
            self.assertEqual(store.get("name").source, "memory/n.md:1:3+6")
            store.supersede("name", "third", **META)
            self.assertEqual([v.value for v in store.archive("name")], ["first", "second"])
            for path, raw in self.files.items():
                self.assertEqual((self.root / path).read_bytes(), raw)
                self.assertEqual(store.open_section(info["documents"][path]).body, raw)
        with self.assertRaises(FileExistsError):
            self.run_import()

    def test_unreviewed_edits_abort_import(self):
        (self.root / "memory/n.md").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.run_import()
        self.assertFalse(self.db.exists())

    def test_incomplete_plan_rejected(self):
        self.entries.pop()
        with self.assertRaisesRegex(ValueError, "file list"):
            self.run_import()
        self.assertFalse(self.db.exists())

    def test_bad_span_leaves_no_partial_target(self):
        self.entries[-1]["spans"][0][-1] = 900
        with self.assertRaisesRegex(ValueError, "invalid span"):
            self.run_import()
        self.assertFalse(self.db.exists())

    def test_reject_destination_inside_sources(self):
        self.db = self.root / "memory" / "bad.db"
        with self.assertRaisesRegex(ValueError, "overlaps"):
            self.run_import()
        self.assertFalse(self.db.exists())


if __name__ == "__main__":
    unittest.main()
