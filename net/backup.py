"""Backups to the backup volume, the daily plain-text export, retention, restore and the purge that follows an erase.

The backup root must already hold the marker file: an unmounted backup volume then fails instead of
silently filling a folder on the Linux disk.
"""
import hashlib
import os
import re
import shutil
import sqlite3
from datetime import timedelta
from pathlib import Path

import store as st

MARKER = ".lonemind-net-backup"
NAME_RE = re.compile(r"net-(\d{8}T\d{12}Z)-([0-9a-f]{8})-(\d+)\.sqlite")
FILE_STAMP = "%Y%m%dT%H%M%S%fZ"
KEEP_HOURS, KEEP_DAYS = 48, 30


class BackupError(Exception):
    pass


def reachable(root):
    try:
        return (Path(root) / MARKER).is_file()
    except OSError:
        return False


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def take_ledger(store, root):
    """A lost list of erased items comes back from the backup volume before it is applied, added to or copied back over."""
    if not store.ledger_path.exists() and reachable(root):
        copy = st.read_json(Path(root) / "erased.json")
        if copy:
            st.write_json(store.ledger_path, copy)


def backups(root):
    """Backup files, newest first."""
    return sorted((p for p in Path(root).iterdir() if NAME_RE.fullmatch(p.name)), reverse=True,
                  key=lambda p: p.name)


def put(data, target):
    """Write bytes beside the target, flush to the disk, then rename over it."""
    target = Path(target)
    part = target.with_name(target.name + ".part")
    with open(part, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, target)


def scratch(data_dir):
    folder = Path(data_dir) / "state" / "tmp"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def snapshot(store):
    """A consistent copy of the live database on the Linux disk. Call with the database lock held."""
    target = scratch(store.data) / "snapshot.sqlite"
    target.unlink(missing_ok=True)
    out = sqlite3.connect(target, isolation_level=None)
    try:
        os.chmod(target, 0o600)
        store.db.backup(out)
        out.execute("PRAGMA journal_mode=DELETE")  # one self-contained file
    finally:
        out.close()
    return target, {"epoch": store.meta("epoch"), "seq": store.seq(), "rows": store.rows()}


def export_text(path, taken_at, epoch, seq):
    """Readable without the service: every entry, its history, and every document."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        lines = [f"LoneMind Net export, taken {taken_at}, store generation {epoch[:8]}, change number {seq}", "", "ENTRIES"]
        last = None
        for row in db.execute("SELECT key, value, kind, seat, source, date, recorded_at, recheck, withdrawn "
                              "FROM versions ORDER BY key, id DESC"):
            key, value, kind, seat, source, day, at, recheck, withdrawn = row
            if key != last:
                lines += ["", f"== {key}" + ("  [no longer true]" if withdrawn else "")]
                label = "current"
                last = key
            else:
                label = "earlier"
            lines.append(f"-- {label}: {kind}, by {seat}, source {source}, observed {day}, saved {at}, check by {recheck}")
            lines += ["   " + part for part in value.splitlines()]
        lines += ["", "DOCUMENTS"]
        for name, seat, source, day, body in db.execute(
                "SELECT name, seat, source, date, body FROM documents d WHERE id=(SELECT MAX(id) FROM documents "
                "WHERE name=d.name) ORDER BY name"):
            lines += ["", f"== {name}", f"-- by {seat}, source {source}, changed {day}"]
            lines += ["   " + part for part in body.decode("utf8", "replace").splitlines()]
        return ("\n".join(lines) + "\n").encode("utf8")
    finally:
        db.close()


def take(store, root, lock):
    """One backup run. lock guards the database only for the local copy, so a slow backup volume never stops saving."""
    root = Path(root)
    if not reachable(root):
        raise BackupError("backup folder not reachable")
    take_ledger(store, root)
    state_path = store.data / "state" / "backup.json"
    last = st.read_json(state_path, {}).get("good")
    taken = st.utcnow()
    with lock:
        snap, info = snapshot(store)
    try:
        problem = st.check_file(snap)
        if problem:
            raise BackupError("copy failed its check: " + problem)
        if last and last["epoch"] == info["epoch"] and info["rows"] < last["rows"]:
            raise BackupError(f"copy has fewer rows ({info['rows']}) than the last backup ({last['rows']})")
        data = snap.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        name = f"net-{taken.strftime(FILE_STAMP)}-{info['epoch'][:8]}-{info['seq']}.sqlite"
        try:
            put(data, root / name)
            copied = sha256_file(root / name)
            if copied != digest:
                (root / name).unlink(missing_ok=True)
                raise BackupError("checksum after the copy does not match")
            put(f"{digest}  {name}\n".encode(), root / (name + ".sha256"))
            (root / "export").mkdir(exist_ok=True)
            export = root / "export" / f"net-export-{taken.date().isoformat()}.txt"
            put(export_text(snap, taken.strftime(st.STAMP), info["epoch"], info["seq"]), export)
            st.write_json(root / "erased.json", store.ledger())
            purged = purge(store, root, export)
            thin(root)
        except OSError as error:
            raise BackupError(f"writing to the backup folder failed ({type(error).__name__})") from None
    finally:
        snap.unlink(missing_ok=True)
    good = {"at": taken.strftime(st.STAMP), "file": name, "sha256": digest, **info}
    return {"good": good, "export": str(export), "purged": purged}


def purge(store, root, keep_export):
    """After an erase: now that a new backup is verified, delete every older copy that may hold the text."""
    ledger = store.ledger()
    waiting = [e for e in ledger["items"] if not e["purged"]]
    if not waiting:
        return None
    cutoff = st.parse_stamp(max(e["at"] for e in waiting)).strftime(FILE_STAMP)
    gone = {"backups": 0, "exports": 0, "damaged": 0}
    for path in backups(root):
        if NAME_RE.fullmatch(path.name).group(1) < cutoff:
            path.unlink()
            Path(str(path) + ".sha256").unlink(missing_ok=True)
            gone["backups"] += 1
    for path in (root / "export").iterdir():
        if path != keep_export:
            path.unlink()
            gone["exports"] += 1
    for path in root.glob("*.part"):
        path.unlink()
    for path in scratch(store.data).iterdir():  # a rejected restore candidate would still hold the text
        path.unlink()
    damaged = store.data / "damaged"
    if damaged.is_dir():
        for folder in damaged.iterdir():
            shutil.rmtree(folder)
            gone["damaged"] += 1
    for entry in waiting:
        entry["purged"] = True
        entry["purged_at"] = st.stamp()
    st.write_json(store.ledger_path, ledger)
    st.write_json(root / "erased.json", ledger)
    return gone


def thin(root):
    """Keep the newest backup of each hour for 48 hours and of each day for 30 days; always the newest two."""
    now = st.utcnow()
    hour_floor = (now - timedelta(hours=KEEP_HOURS)).strftime(FILE_STAMP)
    day_floor = (now - timedelta(days=KEEP_DAYS)).strftime(FILE_STAMP)
    hours, days, files = set(), set(), backups(root)
    for index, path in enumerate(files):
        when = NAME_RE.fullmatch(path.name).group(1)
        keep = index < 2  # the one before the newest stays, in case the newest turns out damaged
        if when >= hour_floor and when[:11] not in hours:
            hours.add(when[:11])
            keep = True
        if when >= day_floor and when[:8] not in days:
            days.add(when[:8])
            keep = True
        if not keep:
            path.unlink()
            Path(str(path) + ".sha256").unlink(missing_ok=True)
    oldest = (now - timedelta(days=KEEP_DAYS)).date().isoformat()
    for path in (Path(root) / "export").glob("net-export-*.txt"):
        if path.stem.removeprefix("net-export-") < oldest:
            path.unlink()


def recorded_seq(store, root):
    """The highest change number known to have been saved, from the Linux disk and from the backup volume."""
    numbers = [0]
    for path in (store.data / "state" / "last.json", Path(root) / "last-seq.json"):
        try:
            numbers.append(int(st.read_json(path, {}).get("seq", 0)))
        except (OSError, ValueError, TypeError):
            pass
    try:
        db = sqlite3.connect(f"file:{store.path}?mode=ro", uri=True)
        try:
            row = db.execute("SELECT seq FROM sqlite_sequence WHERE name='changes'").fetchone()
            numbers.append(row[0] if row else 0)
        finally:
            db.close()
    except sqlite3.DatabaseError:
        pass
    return max(numbers)


def choose(store, root, only=None):
    """Copy the wanted backup (by itself: the newest that passes) to the Linux disk and check it."""
    target = scratch(store.data) / "restore.sqlite"
    skipped = []
    if not reachable(root):
        return None, [{"file": "-", "why": "backup folder not reachable"}]
    files = [Path(root) / Path(only).name] if only else backups(root)
    for path in files:
        match = NAME_RE.fullmatch(path.name)
        try:
            if not match:
                raise BackupError("not a backup file name")
            wanted = Path(str(path) + ".sha256").read_text().split()[0]
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != wanted:
                raise BackupError("checksum does not match")
            target.unlink(missing_ok=True)
            put(data, target)
            os.chmod(target, 0o600)
            problem = st.check_file(target)
            if problem:
                raise BackupError(problem)
        except (OSError, IndexError, BackupError) as error:
            skipped.append({"file": path.name, "why": str(error) if isinstance(error, BackupError)
                            else type(error).__name__})
            continue
        return {"path": target, "file": path.name, "seq": int(match.group(3))}, skipped
    return None, skipped


def restore(store, root, reason, only=None):
    """Put a checked backup in place of the live database. Call with all locks held; no calls are served.

    The replaced file is always kept under damaged/. Returns the report; restored=False holds writes.
    """
    take_ledger(store, root)
    recorded = recorded_seq(store, root)
    chosen, skipped = choose(store, root, only)
    if not chosen:
        return {"restored": False, "at": st.stamp(), "reason": reason, "skipped": skipped,
                "recorded_change_number": recorded}
    store.close()
    kept = None
    if store.path.exists():
        kept = store.data / "damaged" / f"{st.utcnow().strftime(FILE_STAMP)}-{reason}"
        kept.mkdir(mode=0o700, parents=True)
    for suffix in ("", "-wal", "-shm", "-journal"):
        old = Path(str(store.path) + suffix)
        if old.exists():
            if kept:
                os.replace(old, kept / old.name)
            else:
                old.unlink()
    os.replace(chosen["path"], store.path)
    store.open()
    at = st.stamp()
    number = max(recorded, chosen["seq"], store.seq())
    store.db.execute("BEGIN IMMEDIATE")
    store.set_meta("restored_at", at)
    store.set_meta("epoch", os.urandom(16).hex())
    if not store.db.execute("UPDATE sqlite_sequence SET seq=? WHERE name='changes'", (number,)).rowcount:
        store.db.execute("INSERT INTO sqlite_sequence VALUES('changes', ?)", (number,))
    store.db.execute("COMMIT")
    reapplied = store.apply_ledger()
    return {"restored": True, "at": at, "reason": reason, "backup": chosen["file"],
            "backup_change_number": chosen["seq"], "recorded_change_number": recorded,
            "gap": max(0, recorded - chosen["seq"]), "kept_replaced_file": str(kept) if kept else None,
            "skipped": skipped, "erased_again": reapplied}
