"""Bar 10: one command erases one item from the live store and every later backup and export.

Usage: python3 -B test_erase.py
"""
import json
import shutil
import signal
import sqlite3
import sys
import threading
import time
import uuid

from harness import FAILED, PASSED, SRC, Env, check, files_holding

import backup

# Made-up marker words. "needles" are every form the erased item took: its values, its name and its document.
NAME = "test/bar10/zqxnamemarker"
OLD = "zqxoldmarker the first wording of the thing to be erased"
NEW = "zqxnewmarker the corrected wording of the thing to be erased"
DOC = "test/bar10/zqxdocmarker.md"
BODY = "zqxbodymarker a whole note file that will be erased\nsecond line zqxlinemarker\n"
NEEDLES = ["zqxnamemarker", "zqxoldmarker", "zqxnewmarker"]


def tables_holding(env, needles):
    db = sqlite3.connect(f"file:{env.data / 'net.sqlite'}?mode=ro", uri=True)
    try:
        found = []
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in names:
            for row in db.execute(f"SELECT * FROM {table}"):
                text = " ".join(v.decode("utf8", "replace") if isinstance(v, bytes) else str(v) for v in row).lower()
                found += [(table, n) for n in needles if n in text]
        return found, len(names), db.execute("PRAGMA freelist_count").fetchone()[0]
    finally:
        db.close()


def index_words(env):
    """Every word left in the full-text index, read from a private copy."""
    copy = env.tmp / "vocab.sqlite"
    source = sqlite3.connect(f"file:{env.data / 'net.sqlite'}?mode=ro", uri=True)
    target = sqlite3.connect(copy)
    try:
        source.backup(target)
        target.execute("CREATE VIRTUAL TABLE words USING fts5vocab(search, 'row')")
        return [r[0] for r in target.execute("SELECT term FROM words")]
    finally:
        source.close()
        target.close()
        copy.unlink()


def clean(env, label, needles):
    found, looked = files_holding(needles, env.data, env.root, env.log,
                                  *([env.notes] if env.notes.exists() else []))
    rows, tables, free = tables_holding(env, needles)
    words = [w for w in index_words(env) if any(n in w for n in needles)]
    check(f"{label}: no file, table, index word or free page holds it",
          not found and not rows and not words,
          f"{looked} files, {tables} tables, free pages {free}; files {found}; rows {rows[:3]}; words {words[:3]}")


def populate(env):
    first = env.save(NAME, OLD, source="bar10")
    env.save(NAME, NEW, source="bar10 correction", replaces=first["op"])
    env.save("test/bar10/bystander", f"ochre pasted: {NEW} (end)", "ochre", source="copied")
    env.save("test/bar10/unrelated", "this one stays", source="bar10")


def dropped_save():
    """A save that a restore dropped must not come back by resend once its name is erased."""
    env = Env().start()
    try:
        first = env.save("test/bar10/dropped", "zqxkept first wording")
        taken = env.call("backup")
        lost = env.save("test/bar10/dropped", "zqxdropped second wording", replaces=first["op"])
        env.call("restore", file=taken["file"])
        done = env.cli("erase", "test/bar10/dropped", "--source", "password: " + "Er4" + "fakeSOURCE")
        check("the writer of an erase is told when its source held a secret",
              "blanked before sending: password" in done.stderr and done.returncode == 0, done.stderr.strip())
        reply = env.call("save", key="test/bar10/dropped", value="zqxdropped second wording", source="resend",
                         op=lost["op"], first_saved=lost["recorded_at"])
        check("Negative: after the erase, the resend of a save the restore dropped is refused",
              reply["result"] == "refused-erased" and env.call("read", key="test/bar10/dropped")["result"] == "none",
              reply["result"])
        reply = env.save("test/bar10/dropped", "a new save under the old name")
        check("a new save under an erased name is still taken", reply["result"] == "saved", reply["result"])
    finally:
        env.close()


def main():
    notes_dir = None
    env = Env()
    holding, without = env.tmp / "seat-sample.md", env.tmp / "other-sample.md"
    holding.write_text(f"- remember: {NEW}\n")
    without.write_text("- nothing about it\n")
    env.cfg["note_files"] = [str(holding), str(without)]
    env.save_config()
    env.start()
    try:
        populate(env)
        env.call("backup")
        before = env.call("backup")
        aside = env.tmp / "aside"
        aside.mkdir()
        for suffix in ("", ".sha256"):
            shutil.copy(env.root / (before["file"] + suffix), aside)
        env.call("restore")  # leaves a kept replaced database, which holds the text
        env.call("backup")
        today = next((env.root / "export").glob("net-export-*.txt"))
        shutil.copy(today, env.root / "export" / "net-export-2026-12-01.txt")
        had, _ = files_holding(NEEDLES, env.data, env.root)
        kinds = sorted({("damaged" if "/damaged/" in p else "export" if "/export/" in p else
                         "backup" if "/n/net-" in p else "live") for p in had})
        check("before the erase the text is in the live store, backups, exports and a kept file",
              kinds == ["backup", "damaged", "export", "live"], kinds)
        epoch = env.call("health")["epoch"]

        done = env.cli("erase", NAME, "--source", "test of bar 10")
        reply = json.loads(done.stdout)
        check("one command erases it", done.returncode == 0 and reply["result"] == "erased", reply["result"])
        check("copies inside other items are blanked", reply["copies_blanked_in"] == ["test/bar10/bystander"]
              and env.call("read", key="test/bar10/bystander")["entry"]["value"]
              == "ochre pasted: [erased] (end)", reply["copies_blanked_in"])
        check("it lists the seat file that still holds the text",
              reply["seat_files_still_holding_it"] == [str(holding)], reply["seat_files_still_holding_it"])
        check("a new backup is taken and older ones are gone", reply["backup_after_erase"]["ok"]
              and len(backup.backups(env.root)) == 1, reply["backup_after_erase"]["purged"])
        check("the report says how long older backups hold it", "No backup or export of this service holds" in
              reply["older_copies"], reply["older_copies"])
        check("the store generation changes, so clients drop their caches", env.call("health")["epoch"] != epoch)
        check("other items stay", env.call("read", key="test/bar10/unrelated")["entry"]["value"] == "this one stays")
        check("search no longer finds it", not env.call("search", query="zqxnewmarker")["hits"])
        clean(env, "right after the erase", NEEDLES)
        env.save("test/bar10/later", "written after the erase")
        env.call("backup")
        env.stop()
        clean(env, "after a later backup and a service stop", NEEDLES)
        env.start()

        # Negative: the erase is run twice; the item does not exist
        seq = env.call("health")["change_number"]
        again = json.loads(env.cli("erase", NAME, "--source", "test of bar 10").stdout)
        check("Negative: the second erase answers already-erased and changes nothing",
              again["result"] == "already-erased" and again["ok"]
              and env.call("health")["change_number"] == seq, again["result"])
        missing = env.cli("erase", "test/bar10/never-there", "--source", "test of bar 10")
        check("Negative: erasing an item that does not exist is refused",
              json.loads(missing.stdout)["result"] == "no-such-item" and missing.returncode == 1
              and env.call("health")["change_number"] == seq, json.loads(missing.stdout)["result"])
        check("an erased save cannot be sent again",
              env.call("save", key=NAME, value=OLD, source="resend", op=erased_op(env))["result"] == "refused-erased")

        # a restore from an older backup
        for path in aside.iterdir():
            shutil.copy(path, env.root)
        check("the put-back old backup does hold the text", files_holding(NEEDLES, env.root)[0] != [])
        report = env.call("restore", file=before["file"])
        for suffix in ("", ".sha256"):
            (env.root / (before["file"] + suffix)).unlink()
        check("a restore from an older backup erases it again", report["restored"] and report["erased_again"] == 1
              and env.call("read", key=NAME)["result"] == "none", report["erased_again"])
        clean(env, "after restoring the older backup", NEEDLES)

        # the Linux disk is lost and only an old backup is left: the ledger copy on the backup volume still applies
        env.stop()
        shutil.rmtree(env.data)
        for path in backup.backups(env.root):
            path.unlink()
            (env.root / (path.name + ".sha256")).unlink()
        for path in aside.iterdir():
            shutil.copy(path, env.root)
        env.start()
        check("after a lost disk the old backup is restored without the item",
              env.call("health")["last_restore"]["erased_again"] == 1 and env.call("read", key=NAME)["result"] == "none"
              and env.call("read", key="test/bar10/unrelated")["result"] == "found")
        found = files_holding(NEEDLES, env.data)[0]
        check("nothing on the rebuilt disk holds it", not found, found)

        # a lost disk while the backup folder is away: the list of erased items must still come back first
        env.stop()
        kept_ledger = (env.root / "erased.json").read_bytes()
        shutil.rmtree(env.data)
        (env.root / backup.MARKER).unlink()
        env.start()
        (env.root / backup.MARKER).touch()
        report = env.call("restore")
        check("Negative: a restore after the backup volume was away still applies the list of erased items",
              report["ok"] and env.call("read", key=NAME)["result"] == "none"
              and (env.data / "erased.json").exists() and (env.root / "erased.json").read_bytes() != b'{"items": []}'
              and len(json.loads((env.data / "erased.json").read_text())["items"])
              == len(json.loads(kept_ledger)["items"]), report["result"])

        # a short value is not searched for in other items, and the report says so
        env.save("test/bar10/short", "tinyval9")
        reply = env.call("erase", item="test/bar10/short", source="test of bar 10")
        check("erasing a short value says other copies were not searched",
              reply["short_texts_not_searched_elsewhere"] > 0 and "was not searched for" in reply["older_copies"],
              reply["older_copies"][:90])

        # the limit the guide states: only a whole copy is found, a part of the text is not
        env.save("test/bar10/long", "zqxwholestart first sentence of it. zqxpartonly second sentence of it.")
        env.save("test/bar10/quote", "pasted a part: zqxpartonly second sentence of it.")
        reply = env.call("erase", item="test/bar10/long", source="test of bar 10")
        check("limit: a part of the erased text in another item is not found, as the guide says",
              reply["copies_blanked_in"] == [] and "zqxpartonly" in env.call("read", key="test/bar10/quote")
              ["entry"]["value"], reply["copies_blanked_in"])
        env.call("erase", item="test/bar10/quote", source="test of bar 10")
        clean(env, "after erasing the item that held the part", ["zqxpartonly", "zqxwholestart"])

        # a document
        env.call("save-doc", name=DOC, body=BODY, source="f", op=uuid.uuid4().hex)
        env.call("backup")
        for path in backup.backups(env.root):
            if path.name == before["file"]:
                path.unlink()
                (env.root / (path.name + ".sha256")).unlink()
        reply = env.call("erase", item=DOC, source="test of bar 10")
        check("a document is erased the same way", reply["result"] == "erased" and reply["backup_after_erase"]["ok"])
        clean(env, "after erasing a document", ["zqxdocmarker", "zqxbodymarker", "zqxlinemarker"])

        # the limit: erased while the backup volume is away, then the disk is lost before any backup succeeds
        limit = Env().start()
        try:
            limit.save("test/bar10/lostlist", "zqxlostlistmarker erased while the backup folder is away")
            limit.call("backup")
            (limit.root / backup.MARKER).unlink()
            answer = limit.call("erase", item="test/bar10/lostlist", source="test of bar 10")
            check("an erase with the backup volume away says a lost disk would bring the item back",
                  "brings the item back" in answer["older_copies"], answer["older_copies"])
            limit.stop()
            shutil.rmtree(limit.data)
            (limit.root / backup.MARKER).touch()
            limit.start()
            check("limit: with the disk lost before the next backup the item does come back, as the guide says",
                  limit.call("read", key="test/bar10/lostlist")["result"] == "found")
        finally:
            limit.close()

        # the backup volume unreachable at erase time
        env.save("test/bar10/offline", "zqxofflinemarker text erased while the backup folder is away")
        env.call("backup")
        (env.root / backup.MARKER).unlink()
        reply = env.call("erase", item="test/bar10/offline", source="test of bar 10")
        check("with the backup folder away the report says older copies still hold it",
              reply["result"] == "erased" and "STILL HOLD" in reply["older_copies"]
              and env.call("health")["erase_waiting_to_purge_backups"] == 1, reply["older_copies"][:60])
        check("and they do", files_holding(["zqxofflinemarker"], env.root)[0] != [])
        (env.root / backup.MARKER).touch()
        env.call("backup")
        check("the next good backup deletes them", env.call("health")["erase_waiting_to_purge_backups"] == 0)
        clean(env, "after that backup", ["zqxofflinemarker"])
    finally:
        env.close()
    killed()


def erased_op(env):
    ledger = json.loads((env.data / "erased.json").read_text())
    return ledger["items"][0]["ops"][0]


def killed():
    for where, label in (("UPDATE versions SET key", "inside the erase, before its commit"),
                         ("VACUUM", "after the commit, before the file is rewritten")):
        env = Env()
        arm, hit = env.tmp / "arm", env.tmp / "hit"
        try:
            env.start(SRC / "tests" / "pause_daemon.py",
                      {"PAUSE_AT": where, "PAUSE_ARM": str(arm), "PAUSE_HIT": str(hit)})
            populate(env)

            def attempt():
                try:
                    env.call("erase", item=NAME, source="kill test")
                except (OSError, ValueError):
                    pass

            arm.touch()
            thread = threading.Thread(target=attempt)
            thread.start()
            for _ in range(200):
                if hit.exists():
                    break
                time.sleep(0.05)
            landed = hit.read_text() if hit.exists() else None
            env.stop(signal.SIGKILL)
            thread.join(30)
            arm.unlink()
            held = len(files_holding(NEEDLES, env.data)[0])
            env.start()
            env.call("backup")
            check(f"SIGKILL {label} landed there with the text still on disk", landed == where and held > 0,
                  f"{landed!r}, {held} file(s) held it")
            clean(env, f"after the restart ({label})", NEEDLES)
        finally:
            env.close()


if __name__ == "__main__":
    dropped_save()
    main()
    print(f"passed {len(PASSED)}, failed {len(FAILED)}")
    sys.exit(1 if FAILED else 0)
