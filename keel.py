"""Keel stage 1. The only current fact read is get(), including via open_section()."""
import argparse
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from enum import Enum
import json
import os
from pathlib import Path
import re
import sqlite3
import sys


class State(Enum):
    UNKNOWN = "UNKNOWN"


UNKNOWN = State.UNKNOWN


@dataclass(frozen=True)
class Fact:
    id: int
    key: str
    value: str
    source: str
    date: str
    recheck: str
    superseded_by: int | None


@dataclass(frozen=True)
class Document:
    path: str
    body: bytes


def utc_day():
    return datetime.now(timezone.utc).date()


def iso_day(s):
    if not isinstance(s, str) or date.fromisoformat(s).isoformat() != s:
        raise ValueError("expected YYYY-MM-DD")
    return s


def label(s):
    if (not isinstance(s, str) or not s or s != s.strip() or not s.isprintable()
            or "§" in s or "→" in s or re.search(r"\d{4}-\d\d-\d\d", s)):
        raise ValueError("expected a bare trigger or key")
    return s


class Keel:
    def __init__(self, path, *, create=False, today=utc_day):
        path = Path(path).absolute()
        self.today = today
        if create:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        self._db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None)
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("PRAGMA recursive_triggers = ON")
            if create:
                schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf8")
                self._db.executescript("BEGIN;\n" + schema + "\nCOMMIT;")
            if self._db.execute("PRAGMA user_version").fetchone() != (1,):
                raise ValueError("unsupported Keel schema")
        except BaseException:
            self._db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._db.close()

    @contextmanager
    def batch(self):
        """Serialize read/append pairs. Nested operations join the outer batch."""
        if self._db.in_transaction:
            yield
        else:
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                yield

    def put(self, key, value, *, source, date, recheck, trigger=None):
        """Create a key. An existing key, even expired, requires supersede."""
        return self._append(key, value, source, date, recheck, trigger, True, None)

    def supersede(self, key, value, *, source, date, recheck, expected_id=None):
        """Append to a chain, optionally requiring a particular prior version."""
        return self._append(key, value, source, date, recheck, None, False, expected_id)

    def _append(self, key, value, source, observed, recheck, trigger, first, expected):
        label(key)
        if not isinstance(value, str) or not isinstance(source, str) or not source.strip():
            raise ValueError("text value and nonblank source required")
        if iso_day(observed) > iso_day(recheck):
            raise ValueError("recheck precedes observation")
        if first:
            trigger = label(key if trigger is None else trigger)
        with self.batch():
            tip = self._db.execute(
                "SELECT id, date FROM versions WHERE key=? ORDER BY id DESC LIMIT 1",
                (key,)).fetchone()
            if first and tip:
                raise ValueError("key already exists")
            if not first and not tip:
                raise KeyError(key)
            if tip and (tip[1] > observed or (expected is not None and expected != tip[0])):
                raise ValueError("backdated or stale supersession")
            previous = None if first else tip[0]
            row = self._db.execute(
                "INSERT INTO versions(key,value,source,date,recheck,previous) VALUES(?,?,?,?,?,?)",
                (key, value, source, observed, recheck, previous))
            if first:
                self._db.execute("INSERT INTO pointers VALUES(?,?)", (trigger, f"§F{row.lastrowid}"))
            return row.lastrowid

    def get(self, key):
        # Choose the tip BEFORE testing expiry. Never fall back to earlier evidence.
        row = self._db.execute(
            "SELECT * FROM facts WHERE key=? ORDER BY id DESC LIMIT 1", (key,)).fetchone()
        if row:
            fact = Fact(*row)
            if fact.date <= self.today().isoformat() < fact.recheck:
                return fact
        return UNKNOWN

    def archive(self, key):
        return [Fact(*r) for r in self._db.execute(
            "SELECT * FROM archive WHERE key=? ORDER BY id", (key,))]

    def record(self, path, body, trigger):
        label(trigger)
        with self.batch():
            row = self._db.execute("INSERT INTO documents(path,body) VALUES(?,?)", (path, body))
            section = f"§A{row.lastrowid}"
            self._db.execute("INSERT INTO pointers VALUES(?,?)", (trigger, section))
            return section

    def lookup(self, trigger):
        return [s for s, in self._db.execute(
            "SELECT section FROM pointers WHERE trigger=? ORDER BY section", (trigger,))]

    def open_section(self, section):
        if not re.fullmatch(r"§[FA][1-9][0-9]*", section):
            raise KeyError(section)
        sid = section[2:]
        if section[1] == "F":
            row = self._db.execute(
                "SELECT key FROM versions WHERE id=? AND previous IS NULL", (sid,)).fetchone()
            if row:
                return self.get(row[0])
        else:
            row = self._db.execute("SELECT path,body FROM documents WHERE id=?", (sid,)).fetchone()
            if row:
                return Document(*row)
        raise KeyError(section)

    def index(self):
        return "".join(f"- {t} → {s}\n" for t, s in self._db.execute(
            "SELECT trigger,section FROM pointers ORDER BY trigger,section"))

    def check(self, exported=None):
        """Audit the stored index and optionally a separately supplied text export."""
        # Read one snapshot, even if another connection is adding a section.
        with self.batch():
            sections = {s for s, in self._db.execute("SELECT section FROM sections")}
            index = self.index()
            errors = [f"foreign key violation {row}" for row in self._db.execute(
                "PRAGMA foreign_key_check")]
        for name, body in (("store", index), ("export", exported)):
            if body is None:
                continue
            seen = set()
            for number, line in enumerate(body.splitlines(), 1):
                match = re.fullmatch(r"- (.+) → (§[FA][1-9][0-9]*)", line)
                try:
                    if not match:
                        raise ValueError
                    label(match[1])
                except ValueError:
                    errors.append(f"{name} malformed line {number}")
                    continue
                seen.add(match[2])
            errors.extend(f"{name} orphan {s}" for s in sorted(sections - seen))
            errors.extend(f"{name} dangling {s}" for s in sorted(seen - sections))
        if exported is not None and exported != index:
            errors.append("export differs from stored pointers")
        return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    commands = parser.add_subparsers(dest="command", required=True)
    for cmd in ("init", "index"):
        commands.add_parser(cmd)
    for cmd in ("get", "archive", "put", "supersede"):
        sub = commands.add_parser(cmd)
        sub.add_argument("key")
        if cmd in ("put", "supersede"):
            sub.add_argument("value")
            for field in ("source", "date", "recheck"):
                sub.add_argument("--" + field, required=True)
            if cmd == "put":
                sub.add_argument("--trigger")
            else:
                sub.add_argument("--expected-id", type=int)
    commands.add_parser("lookup").add_argument("trigger")
    commands.add_parser("open").add_argument("section")
    commands.add_parser("check").add_argument("--index", type=Path)
    args = parser.parse_args()
    cmd = args.command
    with Keel(args.database, create=cmd == "init") as store:
        if cmd in ("put", "supersede"):
            fields = vars(args).copy()
            del fields["database"], fields["command"]
            print(getattr(store, cmd)(**fields))
        elif cmd == "index":
            sys.stdout.buffer.write(store.index().encode("utf8"))
        elif cmd == "check":
            errors = store.check(args.index.read_bytes().decode("utf8") if args.index else None)
            if errors:
                print(*errors, sep="\n", file=sys.stderr)
                return 1
            print("OK")
        elif cmd == "lookup":
            print(json.dumps(store.lookup(args.trigger), ensure_ascii=False))
        elif cmd == "archive":
            print(json.dumps([asdict(f) for f in store.archive(args.key)], ensure_ascii=False))
        elif cmd in ("get", "open"):
            result = store.get(args.key) if cmd == "get" else store.open_section(args.section)
            if isinstance(result, Document):
                sys.stdout.buffer.write(result.body)
            elif result is UNKNOWN:
                print("UNKNOWN")
            else:
                print(json.dumps(asdict(result), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, sqlite3.Error) as exc:
        sys.exit(str(exc))
