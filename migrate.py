"""Import a reviewed memory snapshot into a NEW, standalone SQLite file."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from keel import Keel, iso_day

def snapshot(root):
    """Only the overview file and note tree. Never follow links into other stores."""
    notes = root / "memory"
    if notes.is_symlink() or not notes.is_dir():
        raise ValueError("expected a memory directory")
    files = {}
    for p in [root / "MEMORY.md", *sorted(notes.rglob("*"))]:
        if p.is_symlink():
            raise ValueError(f"unexpected symlink {p}")
        if p.is_dir() and p != root / "MEMORY.md":
            continue
        if not p.is_file():
            raise ValueError(f"expected a regular file {p}")
        files[p.relative_to(root).as_posix()] = p.read_bytes()
    return files


def load(store, files, plan, recheck):
    observed = iso_day(plan["date"])
    if iso_day(recheck) <= observed:
        raise ValueError("supply a recheck after the snapshot date")
    names = [entry["path"] for entry in plan["files"]]
    if sorted(names) != sorted(files):
        raise ValueError(f"file list differs from plan {sorted(set(names) ^ set(files))}")
    versions = []
    documents = {}
    with store.batch():
        for entry in plan["files"]:
            path = entry["path"]
            body = files[path]
            if hashlib.sha256(body).hexdigest() != entry["sha256"]:
                raise ValueError(f"source changed, review spans for {path}")
            documents[path] = store.record(path, body, entry["trigger"])
            if not entry["spans"]:
                continue
            lines = body.decode("utf8").splitlines()
            for op, key, line, column, length in entry["spans"]:
                if (min(line, column, length) < 1 or line > len(lines)
                        or column + length - 1 > len(lines[line - 1])):
                    raise ValueError(f"invalid span {path}:{line}:{column}")
                value = lines[line - 1][column - 1:column - 1 + length]
                source = f"{path}:{line}:{column}+{length}"
                write = {"put": store.put, "supersede": store.supersede}[op]
                versions.append(write(key, value, source=source, date=observed, recheck=recheck))
        errors = store.check()
        if errors:
            raise ValueError(errors)
    return {"documents": documents, "versions": len(versions), "bytes": sum(map(len, files.values()))}


def migrate(root, destination, recheck, plan_path):
    root, destination = Path(root).resolve(), Path(destination).absolute()
    if (destination.resolve().is_relative_to(root / "memory")
            or destination.resolve() == root / "MEMORY.md"):
        raise ValueError("destination overlaps memory sources")
    if destination.exists():
        raise FileExistsError(destination)
    plan = json.loads(Path(plan_path).read_text(encoding="utf8"))
    files = snapshot(root)
    # A failed import leaves no partial target. A concurrent creator wins safely.
    with TemporaryDirectory(dir=destination.parent) as temp:
        db = Path(temp) / "snapshot.db"
        with Keel(db, create=True) as store:
            result = load(store, files, plan, recheck)
        os.link(db, destination)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="directory containing MEMORY.md and memory/")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--recheck", required=True, help="first UNKNOWN day, YYYY-MM-DD")
    args = parser.parse_args()
    try:
        print(json.dumps(migrate(args.root, args.destination, args.recheck, args.plan),
                         indent=2, ensure_ascii=False))
    except (OSError, KeyError, ValueError, sqlite3.Error) as exc:
        sys.exit(str(exc))
