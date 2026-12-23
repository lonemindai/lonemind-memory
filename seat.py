"""File-backed adapter over Keel. --home names the memory folder it operates on."""
import argparse
from dataclasses import asdict
from datetime import timedelta
from fcntl import flock, LOCK_EX, LOCK_SH
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from keel import Document, Keel, UNKNOWN, utc_day
from migrate import snapshot

DB = "keel.sqlite3"
INDEX = "TRIGGERLINE.md"
EXPORT = "ledger.json"
PENDING = "export.pending"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def publish(path, data, *, new=False):
    """Publish a complete file in the same directory. Never replace evidence."""
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            if new:
                os.link(temp, path)
            else:
                os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def evidence(home, path):
    name = Path(path)
    require(path == "MEMORY.md" or
            (name.parts[:1] == ("memory",) and ".." not in name.parts), "bad archive path")
    target = home / name
    require(not target.is_symlink() and target.resolve() == target, "unsafe archive path")
    return target


class Seat(Keel):
    """Only the export/checker and review metadata inspect historical SQL rows."""

    def documents(self):
        return self._db.execute("SELECT id,path,body FROM documents ORDER BY id")

    def export(self):
        data = dict(schema=1,
                    documents=[[i, path, sha256(body).hexdigest()]
                               for i, path, body in self.documents()],
                    versions=list(self._db.execute("SELECT * FROM versions ORDER BY id")),
                    pointers=list(self._db.execute("SELECT * FROM pointers ORDER BY trigger,section")))
        return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()

    def verify(self, home, *, mirror=True):
        live = home / "live"
        errors = self.check((live / INDEX).read_bytes().decode() if mirror else None)
        require(not errors, errors)
        require(self._db.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                "SQLite integrity check failed")
        require(snapshot(home) == {p: b for _, p, b in self.documents()},
                "archive files and database differ")
        if mirror:
            require(self.export() == (live / EXPORT).read_bytes(), "ledger export differs")
        return self.stats()

    def stats(self):
        counts = {}
        for table in ["documents", "versions", "archive", "pointers"]:
            counts[table] = self._db.execute("SELECT count(*) FROM " + table).fetchone()[0]
        counts["keys"] = counts["versions"] - counts["archive"]
        counts["index_bytes"] = len(self.index().encode())
        return counts

    def sync(self, home):
        live = home / "live"
        marker = live / PENDING
        marker.touch(mode=0o600)
        for _, path, body in self.documents():
            target = evidence(home, path)
            if not target.exists():
                publish(target, body, new=True)
        self.verify(home, mirror=False)
        publish(live / EXPORT, self.export())
        publish(live / INDEX, self.index().encode())
        result = self.verify(home)
        marker.unlink()
        return result

    def finish(self, home, request):
        """One dated record and zero or more sourced facts, committed together."""
        self.verify(home)
        day = self.today()
        stamp = day.isoformat()
        slug, model, note = (request[k] for k in ("slug", "model", "note"))
        require(set(request) <= {"slug", "model", "note", "facts"}, "unexpected note field")
        require(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug), "invalid slug")
        require(model.strip() and model.isprintable() and note.strip(), "need model and note")
        path = f"memory/{stamp}-{slug}.md"
        require(not evidence(home, path).exists(), "dated note already exists")
        body = f"# {stamp} — {slug.replace('-', ' ')}\n\nOccupant {model}.\n\n{note}".encode()
        marker = home / "live" / PENDING
        marker.touch(mode=0o600, exist_ok=False)
        written = {}
        try:
            with self.batch():
                section = self.record(path, body, slug.replace("-", " ") + " note")
                for change in request.get("facts", []):
                    key = change["key"]
                    require(key not in written, "duplicate key in one job")
                    require(set(change) <= {"key", "value", "source", "expected_id",
                                            "recheck", "withdraw"}, "unexpected fact field")
                    prior = change.get("expected_id")
                    require("expected_id" not in change or (type(prior) is int and prior > 0),
                            "cite a positive previous ID")
                    withdraw = change.get("withdraw", False)
                    require(type(withdraw) is bool, "withdraw must be a boolean")
                    if withdraw:
                        require(prior and "value" not in change and "recheck" not in change,
                                "withdrawal requires just the previous ID and source")
                        value, recheck = "", stamp
                    else:
                        value = change["value"]
                        require(value.strip(), "blank fact")
                        recheck = change.get("recheck", (day + timedelta(days=90)).isoformat())
                        require(recheck > stamp, "use withdraw to retire a key")
                    source = path + (" | " + change["source"] if "source" in change else "")
                    meta = dict(source=source, date=stamp, recheck=recheck)
                    written[key] = (self.put(key, value, **meta) if prior is None else
                                    self.supersede(key, value, expected_id=prior, **meta))
                errors = self.check()
                require(not errors, errors)
        except Exception:
            marker.unlink()
            raise
        # A crash here leaves an explicit barrier against stale fallback.
        return dict(note=section, path=path, revisions=written, checked=self.sync(home))

    def review(self):
        for key, i, observed, due, source in self._db.execute(
                "SELECT key,id,date,recheck,source FROM facts WHERE superseded_by IS NULL ORDER BY key"):
            if self.get(key) is UNKNOWN:
                yield dict(key=key, id=i, date=observed, recheck=due, source=source,
                           state="withdrawn" if observed == due else "review")

    def wake(self, home):
        index = self.index()
        errors = self.check((home / "live" / INDEX).read_bytes().decode())
        require(not errors, errors)
        latest = self._db.execute("SELECT max(id) FROM documents").fetchone()[0]
        print("Triggerline •", self.today(), "UTC • most recent archive section", f"§A{latest}")
        for item in self.review():
            if item["state"] == "review":
                print("UNKNOWN • review due", item["key"], "revision", item["id"])
        if len(index.encode()) <= 12000:
            print(index, end="")
        else:
            print("Open live/TRIGGERLINE.md for the full index.")


def restore(home, target):
    """Rebuild a new, checked candidate solely from plain files. Never replace live."""
    live = home / "live"
    require(not (live / PENDING).exists(), "export incomplete, inspect live and sync first")
    data = json.loads((live / EXPORT).read_bytes())
    require(data["schema"] == 1, "unsupported export schema")
    with TemporaryDirectory(dir=target.parent) as tmp:
        candidate = Path(tmp) / DB
        with Seat(candidate, create=True) as db, db.batch():
            for i, path, digest in data["documents"]:
                body = evidence(home, path).read_bytes()
                require(sha256(body).hexdigest() == digest, "archive drift " + path)
                db._db.execute("INSERT INTO documents VALUES(?,?,?)", (i, path, body))
            db._db.executemany("INSERT INTO versions VALUES(?,?,?,?,?,?,?)", data["versions"])
            db._db.executemany("INSERT INTO pointers VALUES(?,?)", data["pointers"])
            result = db.verify(home)
        os.link(candidate, target)
    return result


def show(value):
    if value is UNKNOWN:
        print("UNKNOWN")
    elif isinstance(value, Document):
        print("ARCHIVE • historical evidence •", value.path)
        print(value.body.decode(), end="")
    else:
        print(json.dumps(asdict(value) if hasattr(value, "__dataclass_fields__") else value,
                         ensure_ascii=False))


def main(home=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=home is None, help="memory folder")
    parser.add_argument("--fallback", action="store_true", help="read a temporary file reconstruction")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("wake", "check", "review", "finish", "sync", "index"):
        sub.add_parser(name)
    for name in ("recall", "open", "get", "history", "recover"):
        sub.add_parser(name).add_argument("arg")
    args = parser.parse_args()
    home = home or args.home.resolve()
    write = args.cmd in ("finish", "sync")
    require(not (args.fallback and (write or args.cmd == "recover")), "fallback is read only")
    request = json.load(sys.stdin) if args.cmd == "finish" else None
    live = home / "live"
    with (live / "seat.lock").open("a") as lock, TemporaryDirectory() as tmp:
        flock(lock, LOCK_EX if write else LOCK_SH)
        if args.cmd == "recover":
            return show(restore(home, Path(args.arg).absolute()))
        path = live / DB
        if args.fallback:
            path = Path(tmp) / DB
            restore(home, path)
            print("FILE FALLBACK • last verified export", file=sys.stderr)
        if (live / PENDING).exists() and args.cmd != "sync":
            raise ValueError("export pending, inspect the store then run sync")
        with Seat(path) as db:
            if args.cmd == "wake":
                db.wake(home)
            elif args.cmd == "check":
                show(db.verify(home))
            elif args.cmd == "review":
                show(list(db.review()))
            elif args.cmd == "finish":
                show(db.finish(home, request))
            elif args.cmd == "sync":
                show(db.sync(home))
            elif args.cmd == "index":
                print(db.index(), end="")
            elif args.cmd == "open":
                show(db.open_section(args.arg))
            elif args.cmd == "get":
                show(db.get(args.arg))
            elif args.cmd == "history":
                show([asdict(f) for f in db.archive(args.arg)])
            elif args.cmd == "recall":
                sections = db.lookup(args.arg)
                if not sections:
                    show(UNKNOWN)
                for section in sections:
                    print(section, end=" ")
                    show(db.open_section(section))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, ValueError, TypeError, AttributeError, KeyError, sqlite3.Error) as e:
        sys.exit(f"Seat memory error • {e}")
