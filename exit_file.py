"""Standalone exit ledger. One directory per session, independent of Keel."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import NamedTemporaryFile

DEFAULT_DIR = Path(__file__).resolve().with_name("exit-state")
HANDOFF = "Next session handoff in EXIT.md"
SCHEMA = """
CREATE TABLE loops (
    id INTEGER PRIMARY KEY,
    opened_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    text TEXT NOT NULL CHECK(length(trim(text)) > 0),
    state TEXT NOT NULL DEFAULT 'open' CHECK(state IN ('open','closed','carried')),
    reason TEXT,
    destination TEXT,
    CHECK(CASE WHEN state = 'carried' THEN
        reason IS NOT NULL AND length(trim(reason)) > 0 AND
        destination IS NOT NULL AND length(trim(destination)) > 0
        ELSE reason IS NULL AND destination IS NULL END)
) STRICT
"""
CHECKS = """# EXIT

## Standing exit checks

1. Verify every “done” claim on the artifact itself. A report alone is insufficient.
2. Report every failure from this session.
3. Close every tracked item touched this session or carry it with a reason.
4. Deliver every promise to the user or carry it below with its destination.

## Open loops
"""


def field(value):
    value = " ".join(value.split())
    if not value or not value.isprintable():
        raise ValueError("expected nonblank printable text")
    return value


def render(db, path):
    pending, carried = [], []
    for key, text, state, reason, destination in db.execute(
        "SELECT id, text, state, reason, destination FROM loops ORDER BY id"
    ):
        if state == "closed":
            continue
        item = f"- #{key} {field(text)}"
        if state == "open":
            pending.append(item)
        elif state == "carried":
            carried.append(f"{item} — {field(reason)} → {field(destination)}")
        else:
            raise ValueError(f"invalid state for #{key}")
    lines = [CHECKS, *(pending or ["None."])]
    if carried:
        lines.extend(["", "**Carried forward**", "", *carried])
    lines.extend(["", "**BLOCKED**" if pending else "**PASS**", ""])
    document = "\n".join(lines)
    tmp = NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False)
    try:
        with tmp:
            tmp.write(document)
        Path(tmp.name).replace(path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return document, bool(pending)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="session directory")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("open").add_argument("text")
    commands.add_parser("close").add_argument("id", type=int)
    carry = commands.add_parser("carry")
    carry.add_argument("id", type=int)
    carry.add_argument("reason")
    carry.add_argument("--to", default=HANDOFF, help=f"destination (default: {HANDOFF})")
    commands.add_parser("render")
    commands.add_parser("gate")
    args = parser.parse_args()
    args.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = args.dir / "EXIT.md"
    ledger = args.dir / "exit.sqlite3"
    initialize = not ledger.exists()
    if initialize and path.exists():
        raise ValueError("EXIT.md exists but its ledger is missing")
    with closing(sqlite3.connect(ledger)) as db, db:
        if initialize:
            db.execute(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        if args.action == "open":
            result = db.execute("INSERT INTO loops(text) VALUES (?)", (field(args.text),)).lastrowid
        elif args.action in ("close", "carry"):
            values = ("closed", None, None)
            if args.action == "carry":
                values = ("carried", field(args.reason), field(args.to))
            changed = db.execute(
                "UPDATE loops SET state=?, reason=?, destination=? WHERE id=? AND state='open'",
                (*values, args.id),
            )
            if changed.rowcount != 1:
                raise ValueError(f"no open loop #{args.id}")
            result = f"{values[0]} #{args.id}"
        else:
            document, blocked = render(db, path)
            if args.action == "gate":
                print(document, end="", flush=True)
                return int(blocked)
            result = path
    print(result)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (sqlite3.Error, OSError, ValueError, OverflowError) as error:
        print(f"exit_file: {error}", file=sys.stderr)
        sys.exit(2)
