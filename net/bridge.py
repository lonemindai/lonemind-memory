"""One timer, explicit test files only. No discovery or changes to source files."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import uuid

import adapter
import store
from scrub import scrub


def read_note(folder, filename):
    directory = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as f:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ValueError("not a single regular file")
        data = f.read(store.MAX_DOC + 1)
        after = os.fstat(fd)
        if len(data) > store.MAX_DOC or before.st_mtime_ns != after.st_mtime_ns or len(data) != after.st_size:
            raise ValueError("too large or changing")
    return data.decode(), datetime.fromtimestamp(after.st_mtime, timezone.utc).isoformat()


def copy_one(cfg, root, seat, filename, taken):
    name = f"test/{seat}/{filename}"
    source = f"local:{Path(cfg['note_root']) / filename}"
    req = dict(seat=seat, name=name, call="read-doc")
    reply = adapter.wire(cfg, req)
    if not reply["ok"]:
        return reply
    current = reply["entry"] or {}
    try:
        body, changed = read_note(cfg["note_root"], filename)
    except FileNotFoundError:
        if not Path(cfg["note_root"]).is_dir():
            raise
        if not current:
            return {"ok": True, "result": "absent"}
        body, changed = "", store.stamp()
        source += " file removed"
    clean, notices = scrub(body)
    if current.get("seat") == "partner" and not taken:
        return {"ok": False, "result": "correction-not-taken"}
    if (not taken and current.get("body") == clean and
            current.get("source") == scrub(source)[0]):
        return {"ok": True, "result": "unchanged", "op": current["op"]}
    req.update(call="save-doc", body=clean, source=source, observed=changed[:10],
               op=uuid.uuid4().hex, replaces=current.get("op"), taken=taken)
    result = adapter.submit(cfg, root, req)
    result.pop("current", None)
    return dict(result, changed=changed, blanked=notices)


def run(cfg, taken=None, caller=None):
    listing = json.loads(Path(cfg["approval"]).read_text())
    rows = listing["files"]
    names = set()
    for row in rows:
        seat, filename = row["seat"], row["file"]
        if (seat not in cfg["seats"] or seat == "partner" or
                not re.fullmatch(r"test-[a-z0-9_-]+\.md", filename) or filename in names):
            raise ValueError("refused approval list")
        names.add(filename)
    if taken and not any(r["seat"] == caller and r["file"] == taken for r in rows):
        raise ValueError("not approved for this seat")
    with adapter.locked(cfg) as root:
        if rows and listing["erase_id"] != adapter.erase_id(cfg):
            return {"ok": False, "result": "renew-approval-after-erase"}
        allowed = {(r["seat"], "test/" + r["seat"] + "/" + r["file"]) for r in rows}
        status = adapter.sync(cfg, root, caller, allowed)
        if not status["ok"]:
            return dict(status, detail="retry from source on next tick")
        results = {}
        for row in rows:
            filename = row["file"]
            try:
                results[filename] = copy_one(cfg, root, row["seat"], filename, filename == taken)
            except (ValueError, OSError) as error:
                results[filename] = {"ok": False, "result": type(error).__name__}
        return dict(ok=all(r["ok"] for r in results.values()), result="bridge",
                    files=results, reports=status["reports"])
