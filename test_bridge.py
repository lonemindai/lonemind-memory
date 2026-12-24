"""Exercise outside writes on invented memory folders only."""
from contextlib import redirect_stdout
from datetime import date
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import seat
from keel import utc_day
from migrate import migrate
from seat import DB, PENDING, Seat, main, restore

FILES = {"MEMORY.md": b"# Invented overview\r\nThe kettle is blue.\r\n",
         "memory/garden.md": "Bean rows: λ 4\n".encode(),
         "memory/tools/spade.md": b"In the shed.\n"}
TRIGGERS = {"MEMORY.md": "overview", "memory/garden.md": "garden", "memory/tools/spade.md": "spade"}


def digest(body):
    return hashlib.sha256(body).hexdigest()


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file() and not p.is_symlink()}


class BridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "seat"
        self.live = self.home / "live"
        self.live.mkdir(parents=True)
        for path, body in FILES.items():
            self.write(path, body)
        plan = self.home / "plan.json"
        entries = [dict(path=p, trigger=TRIGGERS[p], sha256=digest(b), spans=[])
                   for p, b in FILES.items()]
        entries[0]["spans"] = [["put", "kettle", 2, 15, 4]]
        plan.write_text(json.dumps(dict(date="2026-12-20", files=entries)))
        migrate(self.home, self.live / DB, "2027-12-20", plan)
        self.db = self.enterContext(Seat(self.live / DB, today=lambda: date(2026, 12, 23)))
        self.db.sync(self.home)

    def write(self, path, body, root=None):
        target = (root or self.home) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)

    def outside(self):
        root = self.home.parent / "originals"
        root.mkdir()
        shutil.copy(self.home / "MEMORY.md", root)
        shutil.copytree(self.home / "memory", root / "memory")
        return root

    def body(self, trigger):
        return [self.db.open_section(s).body for s in self.db.lookup(trigger)]

    def cli(self, *args):
        out = StringIO()
        with patch("sys.argv", ["seat.py", *args]), redirect_stdout(out):
            main(self.home)
        return out.getvalue()

    def assert_passes(self):
        self.db.verify(self.home)
        self.assertFalse((self.live / PENDING).exists())

    def assert_restores(self):
        copy = self.home.parent / "candidate.db"
        restore(self.home, copy)
        with Seat(copy) as other:
            self.assertEqual(other.export(), self.db.export())
        copy.unlink()

    def test_edit_becomes_a_new_version(self):
        self.assertEqual(self.db.verify(self.home)["documents"], 3)
        edit = b"# Invented overview\nThe kettle is red.\n"
        self.write("MEMORY.md", edit)
        with self.assertRaisesRegex(ValueError, "differ MEMORY.md"):
            self.cli("check")
        before = utc_day().isoformat()
        result = json.loads(self.cli("bridge"))
        run_days = {before, utc_day().isoformat()}
        self.assertEqual(result["brought"], [dict(
            path="MEMORY.md", prior_sha256=digest(FILES["MEMORY.md"]), sha256=digest(edit),
            evidence="bridge/0001/files/MEMORY.md")])
        self.assertEqual(json.loads(self.cli("check"))["documents"], 5)
        self.assertEqual(self.body("overview"), [FILES["MEMORY.md"], edit])
        self.assertEqual((self.home / "MEMORY.md").read_bytes(), edit)
        kept = self.home / "bridge/original/MEMORY.md"
        self.assertEqual(kept.read_bytes(), FILES["MEMORY.md"])
        record, = self.body("bridge run")
        record = json.loads(record)
        self.assertIn(record["date"], run_days)
        self.assertEqual((record["source"], record["origin"], record["brought"]),
                         ("bridged from the originals", "home", result["brought"]))
        # Bridging is evidence only. A fact changes through finish.
        self.assertEqual(self.db.get("kettle").value, "blue")
        self.assert_restores()

    def test_edits_chain_and_may_return_to_an_older_text(self):
        first = FILES["memory/garden.md"]
        for text in (b"Bean rows: 5\n", first):
            self.write("memory/garden.md", text)
            self.db.bridge(self.home)
        self.assertEqual(self.body("garden"), [first, b"Bean rows: 5\n", first])
        priors = [json.loads(r)["brought"][0]["prior_sha256"] for r in self.body("bridge run")]
        self.assertEqual(priors, [digest(first), digest(b"Bean rows: 5\n")])
        self.assert_passes()
        self.assert_restores()

    def test_new_file(self):
        self.write("memory/2026-12-23-new_pond.md", b"Two frogs.\n")
        with self.assertRaises(ValueError):
            self.db.verify(self.home)
        item, = self.db.bridge(self.home)["brought"]
        self.assertIsNone(item["prior_sha256"])
        self.assertEqual(self.body("new pond"), [b"Two frogs.\n"])
        self.assert_passes()
        self.assert_restores()

    def test_deletion_is_reported_and_not_applied(self):
        (self.home / "memory/garden.md").unlink()
        (self.home / "MEMORY.md").unlink()
        with self.assertRaises(ValueError):
            self.db.verify(self.home)
        old = list(self.db.documents())
        result = self.db.bridge(self.home)
        self.assertEqual([a["path"] for a in result["absent"]], ["MEMORY.md", "memory/garden.md"])
        self.assertEqual(result["brought"], [])
        self.assertEqual(list(self.db.documents())[:3], old)
        self.assertEqual(self.body("garden"), [FILES["memory/garden.md"]])
        self.assertFalse((self.home / "memory/garden.md").exists())
        self.assert_passes()
        self.db.sync(self.home)
        self.assertFalse((self.home / "memory/garden.md").exists())
        self.assert_restores()
        self.assertIsNone(self.db.bridge(self.home)["run"])
        # The same bytes coming back need a record and no new version.
        self.write("memory/garden.md", FILES["memory/garden.md"])
        with self.assertRaises(ValueError):
            self.db.verify(self.home)
        result = self.db.bridge(self.home)
        self.assertEqual((result["brought"], result["returned"][0]["path"]), ([], "memory/garden.md"))
        self.assert_passes()

    def test_no_changes_is_a_no_op(self):
        before = tree(self.home)
        result = self.db.bridge(self.home)
        self.assertIsNone(result["run"])
        self.assertEqual(result["checked"]["documents"], 3)
        self.assertEqual(tree(self.home), before)
        self.write("memory/garden.md", b"edit")
        self.assertEqual(self.db.bridge(self.home)["run"], 1)
        before = tree(self.home)
        self.assertIsNone(self.db.bridge(self.home)["run"])
        self.assertEqual(tree(self.home), before)
        self.assert_passes()

    def test_symlink_and_type_changes_are_refused(self):
        secret = self.home.parent / "elsewhere"
        secret.write_bytes(b"not memory")
        (self.home / "MEMORY.md").unlink()
        (self.home / "MEMORY.md").symlink_to(secret)
        (self.home / "memory/garden.md").unlink()
        self.write("memory/garden.md/inner.md", b"nested")
        shutil.rmtree(self.home / "memory/tools")
        self.write("memory/tools", b"now a file")
        os.mkfifo(self.home / "memory/pipe")
        self.write("memory/good.md", b"still bridged")
        result = self.db.bridge(self.home)
        self.assertEqual({r["path"]: r["reason"] for r in result["refused"]}, {
            "MEMORY.md": "symlink", "memory/garden.md": "was a file, now a directory",
            "memory/pipe": "not a regular file", "memory/tools": "was a directory, now a file"})
        self.assertEqual([b["path"] for b in result["brought"]], ["memory/good.md"])
        self.assertEqual(result["absent"], [])
        self.assertNotIn(b"not memory", [b for _, _, b in self.db.documents()])
        self.assertIn("symlink", self.body("bridge run")[0].decode())
        # The store itself is sound. The folder still holds things it cannot vouch for.
        self.db.verify_store(self.home)
        self.assertFalse((self.live / PENDING).exists())
        self.assertIsNone(result["checked"])
        self.assertIn("MEMORY.md (symlink)", result["check_error"])
        self.assertIsNone(self.db.bridge(self.home)["run"])
        with self.assertRaisesRegex(ValueError, "check fails after the bridge"):
            self.cli("bridge")

    def test_refusal_clears_once_the_path_is_put_right(self):
        garden = self.home / "memory/garden.md"
        garden.rename(self.home.parent / "aside")
        garden.symlink_to(self.home.parent / "aside")
        self.db.bridge(self.home)
        garden.unlink()
        self.write("memory/garden.md", FILES["memory/garden.md"])
        result = self.db.bridge(self.home)
        self.assertEqual((result["run"], result["brought"], result["refused"]), (2, [], []))
        self.assert_passes()

    def test_type_change_can_be_bridged_in_two_steps(self):
        garden = self.home / "memory/garden.md"
        garden.unlink()
        self.write("memory/garden.md/inner.md", b"nested")
        self.assertIsNone(self.db.bridge(self.home)["checked"])
        garden.rename(self.home.parent / "aside")
        self.assertEqual(self.db.bridge(self.home)["absent"][0]["path"], "memory/garden.md")
        (self.home.parent / "aside").rename(garden)
        self.assertEqual(self.db.bridge(self.home)["brought"][0]["path"], "memory/garden.md/inner.md")
        self.assert_passes()
        self.assert_restores()

    def test_vanished_and_unstable_files_are_refused(self):
        for error, reason in ((FileNotFoundError(), "vanished during the scan"),
                              (ValueError("changed while being read"), "changed while being read")):
            real = seat.read_stable
            def racing(path):
                if path.name == "garden.md":
                    raise error
                return real(path)
            with patch("seat.read_stable", side_effect=racing):
                result = self.db.bridge(self.home)
            self.assertEqual(result["refused"], [dict(path="memory/garden.md", reason=reason)])
            self.assertEqual((result["brought"], result["absent"]), ([], []))
        self.assertEqual(self.db.bridge(self.home)["refused"], [])
        self.assert_passes()

    def test_write_after_the_scan_is_left_for_the_next_run(self):
        self.write("memory/garden.md", b"one")
        real = seat.scan
        def late(root):
            result = real(root)
            self.write("memory/garden.md", b"two")
            return result
        with patch("seat.scan", side_effect=late):
            result = self.db.bridge(self.home)
        self.assertIn("memory/garden.md", result["check_error"])
        self.assertFalse((self.live / PENDING).exists())
        self.db.bridge(self.home)
        self.assertEqual(self.body("garden"), [FILES["memory/garden.md"], b"one", b"two"])
        self.assert_passes()

    def test_interrupted_export_finishes_with_sync(self):
        self.write("memory/garden.md", b"edit")
        (self.home / "memory/tools/spade.md").unlink()
        with patch("seat.publish", side_effect=OSError("test interruption")):
            with self.assertRaises(OSError):
                self.db.bridge(self.home)
        self.assertTrue((self.live / PENDING).exists())
        with self.assertRaisesRegex(ValueError, "export pending"):
            self.cli("bridge")
        # A harness does not wait for the repair. Sync must not strand the bridge.
        self.write("memory/garden.md", b"later")
        with self.assertRaisesRegex(ValueError, "differ memory/garden.md"):
            self.db.sync(self.home)
        self.db.bridge(self.home)
        self.assertEqual(self.body("garden"), [FILES["memory/garden.md"], b"edit", b"later"])
        self.assertFalse((self.home / "memory/tools/spade.md").exists())
        self.assert_passes()
        self.assert_restores()

    def test_failed_commit_changes_nothing(self):
        self.write("memory/garden.md", b"edit")
        before = tree(self.home)
        with patch.object(Seat, "check", side_effect=[[], ["invented fault"]]):
            with self.assertRaisesRegex(ValueError, "invented fault"):
                self.db.bridge(self.home)
        self.assertEqual(tree(self.home), before)
        self.assertEqual(len(list(self.db.documents())), 3)

    def test_tampered_evidence_fails_the_check(self):
        self.write("memory/garden.md", b"edit")
        self.db.bridge(self.home)
        for name in ("original/memory/garden.md", "0001/files/memory/garden.md", "0001/run.json"):
            target = self.home / "bridge" / name
            body = target.read_bytes()
            target.write_bytes(b"tampered")
            with self.subTest(name), self.assertRaisesRegex(ValueError, "preserved evidence differs"):
                self.db.verify(self.home)
            target.write_bytes(body)
        self.assert_passes()

    def test_finish_after_a_bridge(self):
        self.write("MEMORY.md", b"The kettle is red.\n")
        self.db.bridge(self.home)
        self.db.finish(self.home, dict(slug="kettle", model="test", note="Reviewed.\n", facts=[
            dict(key="kettle", value="red", expected_id=1, source="§A4")]))
        self.assertEqual(self.db.get("kettle").value, "red")
        self.assertIsNone(self.db.bridge(self.home)["run"])
        self.assert_passes()
        self.assert_restores()

    def test_separate_originals_folder(self):
        root = self.outside()
        self.db.finish(self.home, dict(slug="own", model="test", note="Store only.\n"))
        copy = tree(self.home / "memory")
        self.assertIsNone(self.db.bridge(self.home, root)["run"])
        self.write("MEMORY.md", b"outside edit", root)
        self.write("memory/pond.md", b"Two frogs.\n", root)
        (root / "memory/garden.md").unlink()
        (root / "memory/link.md").symlink_to(root / "MEMORY.md")
        before = tree(root)
        result = self.db.bridge(self.home, root)
        self.assertEqual([b["path"] for b in result["brought"]], ["MEMORY.md", "memory/pond.md"])
        self.assertEqual([a["path"] for a in result["absent"]], ["memory/garden.md"])
        self.assertEqual(result["refused"], [dict(path="memory/link.md", reason="symlink")])
        self.assertEqual(self.body("overview"), [FILES["MEMORY.md"], b"outside edit"])
        self.assertIsNotNone(result["checked"])
        # Neither folder is rewritten. The migrated copy stays as imported.
        self.assertEqual(tree(root), before)
        self.assertEqual((self.home / "MEMORY.md").read_bytes(), FILES["MEMORY.md"])
        self.assertEqual(tree(self.home / "memory"), copy)
        self.assertIsNone(self.db.bridge(self.home, root)["run"])
        self.assertIsNone(self.db.bridge(self.home)["run"])
        self.assert_passes()
        self.assert_restores()

    def test_odd_names(self):
        for name in ("2026-12-23.md", "a → §F9\n.md"):
            self.write("memory/" + name, name.encode())
        self.assertEqual(len(self.db.bridge(self.home)["brought"]), 2)
        self.assertEqual(self.body("bridged file"), [b"2026-12-23.md"])
        self.assert_passes()
        bad = os.fsencode(self.home / "memory") + b"/\xff.md"
        with open(bad, "wb"):
            pass
        self.assertEqual(self.db.bridge(self.home)["refused"],
                         [dict(path="memory/\\xff.md", reason="name is not UTF-8")])

    def test_wrong_folder_is_rejected_whole(self):
        before = self.db.export()
        with self.assertRaisesRegex(ValueError, "expected a memory directory"):
            self.db.bridge(self.home, self.home.parent)
        self.assertEqual(self.db.export(), before)
        self.assert_passes()


if __name__ == "__main__":
    unittest.main()
