"""Exercise live operations against disposable stores only."""
import unittest
import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch
from seat import Seat, DB, PENDING, INDEX, EXPORT, main, restore, UNKNOWN

class LiveTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.live = self.home / "live"
        self.live.mkdir(parents=True)
        (self.home / "memory").mkdir()
        self.path = self.live / DB
        with Seat(self.path, create=True) as db:
            db.record("MEMORY.md", b"original\r\n", "old note")
            db.put("colour", "old", source="fixture", date="2026-12-20", recheck="2027-12-20")
            db.sync(self.home)
        self.job = dict(slug="update", model="test", note="the evidence\n",
                        facts=[dict(key="colour", value="new", expected_id=1, source="fixture")])

    def store(self):
        return Seat(self.path, today=lambda: date(2026,12,20))

    def test_commit_and_recover(self):
        with self.store() as db:
            result = db.finish(self.home, self.job)
            self.assertEqual(result["note"], "§A2")
            self.assertEqual(db.open_section("§F1").value,"new")
            self.assertEqual(db.open_section("§A2").body,(self.home/result["path"]).read_bytes())
            self.assertEqual(db.archive("colour")[0].superseded_by, 2)
            self.assertEqual((self.home/"MEMORY.md").read_bytes(), b"original\r\n")
        copy = self.home/"recovered.db"
        self.assertEqual(restore(self.home,copy),result["checked"])
        with Seat(copy) as check, self.store() as db:
            self.assertEqual(check.export(),db.export())
        with self.assertRaises(FileExistsError):
            restore(self.home,self.path)

    def test_rejected_batch(self):
        self.job["facts"].insert(0,dict(key="other",value="no",source="fixture"))
        self.job["facts"][1]["expected_id"]=9
        with self.store() as db:
            old=db.export()
            with self.assertRaises(ValueError):
                db.finish(self.home,self.job)
            self.assertEqual(db.export(),old)
            self.assertEqual(db.verify(self.home)["documents"],1)
            self.assertFalse((self.live/PENDING).exists())

    def test_blank_source_is_refused(self):
        with self.store() as db:
            old=db.export()
            for given in ({},{"source":""},{"source":" \n\t"},{"source":None}):
                self.job["facts"]=[dict(key="other",value="x",**given)]
                with self.subTest(given=given), self.assertRaisesRegex(ValueError,"blank or missing source"):
                    db.finish(self.home,self.job)
            self.job["facts"]=[dict(key="colour",expected_id=1,withdraw=True,source=" ")]
            with self.assertRaisesRegex(ValueError,"blank or missing source"):
                db.finish(self.home,self.job)
            self.assertEqual(db.export(),old)
            self.assertEqual(db.verify(self.home)["documents"],1)
            self.assertFalse((self.live/PENDING).exists())

    def test_retire_renew(self):
        self.job["facts"]=[dict(key="colour",expected_id=1,withdraw=True)]
        with self.store() as db:
            db.finish(self.home,self.job)
            self.assertIs(db.get("colour"),UNKNOWN)
            self.assertIs(db.open_section("§F1"),UNKNOWN)
            self.assertEqual(list(db.review())[0]["id"],2)
            self.job.update(slug="renew",facts=[dict(key="colour",expected_id=2,value="fresh",source="fixture")])
            db.finish(self.home,self.job)
            self.assertEqual(db.open_section("§F1").value,"fresh")

    def test_failed_mirror(self):
        with self.store() as db:
            with patch("seat.publish",side_effect=OSError("test interruption")):
                with self.assertRaises(OSError):
                    db.finish(self.home,self.job)
            self.assertTrue((self.live/PENDING).exists())
            self.assertEqual(db.get("colour").value,"new")
            with self.assertRaises(ValueError):
                restore(self.home,self.home/"unused")
            db.sync(self.home)
            self.assertEqual(db.verify(self.home)["versions"],2)

    def test_archive_drift_is_never_overwritten(self):
        overview=self.home/"MEMORY.md"
        overview.write_bytes(b"unexpected")
        with self.store() as db:
            with self.assertRaises(ValueError):
                db.sync(self.home)
        self.assertEqual(overview.read_bytes(),b"unexpected")

    def test_offline_recall_filters_expiry(self):
        with self.store() as db:
            self.job["facts"]=[dict(key="colour",expected_id=1,withdraw=True)]
            db.finish(self.home,self.job)
        self.path.rename(self.home/"offline")
        out=StringIO()
        with patch("sys.argv",["seat.py","--fallback","recall","colour"]),redirect_stdout(out):
            main(self.home)
        self.assertEqual(out.getvalue(),"§F1 UNKNOWN\n")
        self.assertFalse(self.path.exists())

    def test_checker_rejects_stale_files(self):
        for name in [INDEX, EXPORT]:
            f=self.live/name
            original=f.read_bytes()
            f.write_bytes(original+b"junk")
            with self.store() as db, self.assertRaises(ValueError):
                db.verify(self.home)
            f.write_bytes(original)
