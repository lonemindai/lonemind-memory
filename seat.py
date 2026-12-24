"""File-backed adapter over Keel. --home names the memory folder it operates on."""
import argparse
from collections import namedtuple
from dataclasses import asdict
from datetime import timedelta
from fcntl import flock, LOCK_EX, LOCK_SH
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from keel import Document, Keel, UNKNOWN, label, utc_day

DB = "keel.sqlite3"
INDEX = "TRIGGERLINE.md"
EXPORT = "ledger.json"
PENDING = "export.pending"
BRIDGE = "bridge"
RUN = re.compile(BRIDGE + r"/(\d{4,})/run\.json")
Known = namedtuple("Known", "id sha256 present")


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
    require(path == "MEMORY.md" or (".." not in name.parts and
            (name.parts[:1] == ("memory",) or path.startswith(BRIDGE + "/"))), "bad archive path")
    target = home / name
    require(not target.is_symlink() and target.resolve() == target, "unsafe archive path")
    return target


def preserve(home, path, body):
    """Create a missing evidence file. An existing one is left for the checker."""
    target = evidence(home, path)
    if not target.exists():
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        publish(target, body, new=True)


def original(home, path):
    """An imported file the harness has since changed or deleted has a preserved copy."""
    kept = evidence(home, f"{BRIDGE}/original/{path}")
    return kept if kept.exists() else evidence(home, path)


def read_stable(path):
    """Read one regular file, refusing links and writes that overlap the read."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with open(fd, "rb") as f:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode), "not a regular file")
        body = f.read()
        after = os.fstat(fd)
    require((before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
            and len(body) == after.st_size, "changed while being read")
    return body


def scan(root):
    """Files, directories and refusals with reasons. Same reach as migrate.snapshot."""
    overview, notes = root / "MEMORY.md", root / "memory"
    require(not notes.is_symlink() and notes.is_dir(), "expected a memory directory")
    files, folders, refused = {}, set(), {}
    todo = [overview, *notes.iterdir()]
    while todo:
        path = todo.pop()
        name = path.relative_to(root).as_posix()
        try:
            name.encode()
            mode = path.lstat().st_mode
            require(not stat.S_ISLNK(mode), "symlink")
            if stat.S_ISDIR(mode):
                require(path != overview, "directory in place of the overview")
                todo.extend(list(path.iterdir()))
                folders.add(name)
            else:
                files[name] = read_stable(path)
        except UnicodeEncodeError:
            refused[os.fsencode(name).decode("utf8", "backslashreplace")] = "name is not UTF-8"
        except FileNotFoundError:
            if path != overview:
                refused[name] = "vanished during the scan"
        except OSError as e:
            refused[name] = e.strerror or "unreadable"
        except ValueError as e:
            refused[name] = str(e)
    return files, folders, refused


def topic(path):
    """A pointer trigger for a new file. Dates are not allowed in triggers."""
    words = re.sub(r"\d{4}-\d\d-\d\d|[\W_]+", " ", path.removeprefix("memory/").removesuffix(".md"))
    try:
        return label(" ".join(words.split()))
    except ValueError:
        return "bridged file"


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

    def replay(self):
        """Derive the last known state of each originals folder from the documents.

        "home" is the --home memory folder. "outside" is a separate originals folder.
        Each run record must continue the exact state left by the records before it.
        """
        known, refused = dict(home={}, outside={}), dict(home={}, outside={})
        digests, unclaimed, runs = {}, set(), 0
        for i, path, body in self.documents():
            digests[path] = i, sha256(body).hexdigest()
            match = RUN.fullmatch(path)
            if not path.startswith(BRIDGE + "/"):
                known["home"][path] = Known(*digests[path], True)
                known["outside"].setdefault(path, Known(*digests[path], True))
            elif not match:
                unclaimed.add(path)
            else:
                run, runs = json.loads(body), runs + 1
                require(run["run"] == runs == int(match[1]), "bridge records out of order")
                state = known[run["origin"]]
                for item in run["brought"]:
                    prior, kept = state.get(item["path"]), item["evidence"]
                    require(kept in unclaimed and digests[kept][1] == item["sha256"]
                            and item["prior_sha256"] == (prior.sha256 if prior else None),
                            "bridge record differs from its evidence " + path)
                    unclaimed.remove(kept)
                    state[item["path"]] = Known(*digests[kept], True)
                for kind, present in (("absent", False), ("returned", True)):
                    for item in run[kind]:
                        prior = state.get(item["path"])
                        require(prior and prior.sha256 == item["sha256"]
                                and prior.present != present, "bridge record out of step " + path)
                        state[item["path"]] = prior._replace(present=present)
                refused[run["origin"]] = {r["path"]: r["reason"] for r in run["refused"]}
        require(not unclaimed, "bridged files without a run record")
        return known, refused, runs

    def working(self):
        """The bodies expected in MEMORY.md and memory/ beside this store."""
        ids = {k.id: path for path, k in self.replay()[0]["home"].items() if k.present}
        return {ids[i]: body for i, _, body in self.documents() if i in ids}

    def preserved(self):
        """Evidence that no longer rests on a working file, by archive path."""
        home = self.replay()[0]["home"]
        for i, path, body in self.documents():
            if path.startswith(BRIDGE + "/"):
                yield path, body
            elif home[path].id != i or not home[path].present:
                yield f"{BRIDGE}/original/{path}", body

    def verify_store(self, home, *, mirror=True):
        """Check everything the adapter owns, without the harness-written files."""
        live = home / "live"
        errors = self.check((live / INDEX).read_bytes().decode() if mirror else None)
        require(not errors, errors)
        require(self._db.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                "SQLite integrity check failed")
        for path, body in self.preserved():
            require(evidence(home, path).read_bytes() == body, "preserved evidence differs " + path)
        if mirror:
            require(self.export() == (live / EXPORT).read_bytes(), "ledger export differs")

    def verify(self, home, *, mirror=True):
        self.verify_store(home, mirror=mirror)
        files, _, refused = scan(home)
        require(not refused, "cannot archive " + ", ".join(
            f"{p} ({why})" for p, why in sorted(refused.items())))
        expected = self.working()
        drift = sorted(p for p in files.keys() | expected.keys() if files.get(p) != expected.get(p))
        require(not drift, "archive files and database differ " + ", ".join(drift))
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
        for path, body in self.working().items():
            preserve(home, path, body)
        self.mirror(home)
        marker.unlink()
        # The export is complete. Outside drift is reported here and left for bridge.
        return self.verify(home)

    def mirror(self, home):
        live = home / "live"
        for path, body in self.preserved():
            preserve(home, path, body)
        self.verify_store(home, mirror=False)
        publish(live / EXPORT, self.export())
        publish(live / INDEX, self.index().encode())
        self.verify_store(home)

    def bridge(self, home, originals=None):
        """Append outside writes as new documents. Never write to the originals."""
        self.verify_store(home)
        home, root = home.resolve(), (originals or home).resolve()
        origin = "home" if root == home else "outside"
        states, refusals, runs = self.replay()
        known = states[origin]
        present = {p: k for p, k in known.items() if k.present}
        files, folders, refused = scan(root)
        for path in present:
            if path in folders:
                refused[path] = "was a file, now a directory"
        for path in files:
            if any(p.startswith(path + "/") for p in present):
                refused[path] = "was a directory, now a file"

        def blocked(path):
            return any(path == r or path.startswith(r + "/") for r in refused)

        base = f"{BRIDGE}/{runs + 1:04d}"
        brought, absent, returned = [], [], []
        for path in sorted(files):
            digest, prior = sha256(files[path]).hexdigest(), known.get(path)
            if blocked(path) or (path in present and prior.sha256 == digest):
                continue
            if prior and prior.sha256 == digest:
                returned.append(dict(path=path, sha256=digest))
            else:
                brought.append(dict(path=path, prior_sha256=prior.sha256 if prior else None,
                                    sha256=digest, evidence=f"{base}/files/{path}"))
        for path in sorted(present):
            if path in files or blocked(path):
                continue
            if origin == "outside" and self.own_note(path, present[path].id):
                continue
            absent.append(dict(path=path, sha256=present[path].sha256))
        result = dict(run=None, brought=brought, absent=absent, returned=returned,
                      refused=[dict(path=p, reason=why) for p, why in sorted(refused.items())])
        if brought or absent or returned or refused != refusals[origin]:
            result["run"] = runs + 1
            body = dict(result, source="bridged from the originals", origin=origin,
                        originals=str(root), date=self.today().isoformat())
            marker = home / "live" / PENDING
            marker.touch(mode=0o600, exist_ok=False)
            try:
                with self.batch():
                    for item in brought:
                        path = item["path"]
                        self.record(item["evidence"], files[path],
                                    self.trigger(known[path].id) if path in known else topic(path))
                    self.record(f"{base}/run.json", (json.dumps(
                        body, ensure_ascii=False, indent=2) + "\n").encode(), "bridge run")
                    self.replay()
                    errors = self.check()
                    require(not errors, errors)
            except Exception:
                marker.unlink()
                raise
            # A crash here leaves the same barrier as finish. Sync completes the export.
            self.mirror(home)
            marker.unlink()
        try:
            result["checked"] = self.verify(home)
        except (OSError, ValueError) as e:
            result.update(checked=None, check_error=str(e))
        return result

    def trigger(self, document):
        return self._db.execute("SELECT min(trigger) FROM pointers WHERE section=?",
                                (f"§A{document}",)).fetchone()[0]

    def own_note(self, path, document):
        """A note in the form finish writes was never expected in an outside folder."""
        match = re.fullmatch(r"memory/(\d{4}-\d\d-\d\d)-([a-z0-9-]+)\.md", path)
        body = self.open_section(f"§A{document}").body
        return bool(match) and body.startswith(
            f"# {match[1]} — {match[2].replace('-', ' ')}\n\nOccupant ".encode())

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
                    if not withdraw or "source" in change:
                        # Check what was supplied: the note path added below is never blank.
                        given = change.get("source")
                        require(isinstance(given, str) and given.strip(), "blank or missing source")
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
                body = original(home, path).read_bytes()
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
    sub.add_parser("bridge").add_argument("originals", nargs="?", type=Path,
                                          help="separate originals folder (default: the --home folder)")
    args = parser.parse_args()
    home = home or args.home.resolve()
    write = args.cmd in ("finish", "sync", "bridge")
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
            elif args.cmd == "bridge":
                result = db.bridge(home, args.originals)
                show(result)
                require(result["checked"], "check fails after the bridge, "
                        + result.get("check_error", ""))
                require(not result["refused"], "some paths were refused, see the reasons above")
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
