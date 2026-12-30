"""Version 1: local Keel evidence, disposable heads and the Net socket adapter."""
from contextlib import contextmanager
from datetime import date, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import uuid

import lmnet
import store
from scrub import scrub

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from keel import Keel, UNKNOWN


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def erase_id(cfg):
    path = Path(cfg["data_dir"]) / "erased.json"
    items = store.read_json(path, {"items": []})["items"]
    return digest(json.dumps([(e["name_sha256"], e["at"]) for e in items]))


def write_record(path, record, until="9999-12-31"):
    """Replace a disposable projection atomically. Never edit the source ledger."""
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with Keel(tmp, create=True) as ledger:
        ledger.put(path.stem, json.dumps(record), source=record["source"],
                   date=record["date"], recheck=until)
    os.replace(tmp, path)


def load(path):
    if not path.exists():
        return None
    with Keel(path) as ledger:
        row = ledger.get(path.stem)
        return None if row is UNKNOWN else json.loads(row.value)


@contextmanager
def locked(cfg):
    root = Path(cfg["client_dir"])
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        token = erase_id(cfg)
        state = root / "v1"
        identity = digest(cfg["socket"] + ":" + cfg["data_dir"] + ":" + token)
        if store.read_json(root / "identity", None) != identity:
            if state.exists():
                shutil.rmtree(state)
            store.write_json(root / "identity", identity)
        state.mkdir(exist_ok=True)
        try:
            yield state
        finally:
            if token != erase_id(cfg):
                shutil.rmtree(state)
                raise RuntimeError("erase during operation; retry lookup")


def wire(cfg, request):
    try:
        return lmnet.send(cfg["socket"], request, timeout=8)
    except (OSError, ValueError):
        return {"ok": False, "result": "offline"}


def head_path(root, req):
    return root / ("head" + digest(req.get("key", "doc:" + str(req.get("name")))) + ".db")


def project(path, entry):
    if not entry:
        path.unlink(missing_ok=True)
        return None
    item = dict(entry, cached_at=store.stamp())
    end = item.get("recheck", "9999-12-31")
    if end != "9999-12-31":
        end = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
    write_record(path, item, end)
    return resolve(path)


def resolve(path):
    row = load(path)
    if not row or row.get("withdrawn"):
        return {"status": "UNKNOWN"}
    return row


def submit(cfg, root, req):
    op = req["op"]
    if not isinstance(op, str) or not store.OP_RE.fullmatch(op):
        return {"ok": False, "result": "refused-bad-op"}
    if not req.get("source", "").strip():
        return {"ok": False, "result": "refused-no-source"}
    for field in ("value", "source", "body"):
        if field in req:
            req[field], found = scrub(req[field])
            if found:
                print("blanked before queue:", sorted(set(found)), file=sys.stderr)
    req.setdefault("observed", store.stamp()[:10])
    if not store.read_json(root / "epoch", None):
        store.write_json(root / "epoch", "initial")
    queued = root / ("queue" + digest(op) + ".db")
    sent = root / ("sent" + digest(op) + ".db")
    previous = load(queued) or load(sent)
    if previous and previous["request"] != req:
        return {"ok": False, "result": "refused-op-reused"}
    event = dict(request=req, date=store.stamp()[:10], source=req["source"])
    write_record(queued, event)
    req = load(queued)["request"]
    res = wire(cfg, req)
    if res["result"] in ("offline", "off", "store-held", "store-restored-retry", "store-error"):
        return dict(res, op=op, detail="queued, not stored")
    if res["ok"]:
        head_path(root, req).unlink(missing_ok=True)
        event["first_saved"] = res["recorded_at"]
        write_record(sent, event)
    queued.unlink()
    return res


def sync(cfg, root, seat, approved=()):
    health = wire(cfg, dict(call="health", seat=seat))
    if not health["ok"] or health.get("off"):
        return {"ok": False, "result": "off" if health.get("off") else health["result"]}
    epoch = root / "epoch"
    old = store.read_json(epoch, None)
    changed = old is not None and old != health["epoch"]
    if changed:
        for path in root.glob("head*.db"):
            path.unlink()
    reports = []
    for path in sorted(root.glob("sent*.db")):
        event = load(path)
        req = event["request"]
        if store.utcnow() - store.parse_stamp(event["first_saved"]) > timedelta(days=30):
            path.unlink()
        elif changed and (req["call"] == "save" or (req["seat"], req["name"]) in approved):
            result = wire(cfg, dict(req, first_saved=event["first_saved"]))
            reports.append([req["op"], result["result"]])
            if not result["ok"] and not result["result"].startswith("refused-"):
                return {"ok": False, "result": "retry-restore", "reports": reports}
    store.write_json(epoch, health["epoch"])
    for path in sorted(root.glob("queue*.db")):
        req = load(path)["request"]
        if req["call"] == "save-doc" and (req["seat"], req["name"]) not in approved:
            continue
        result = submit(cfg, root, req)
        reports.append([req["op"], result["result"]])
    return {"ok": True, "result": "synced", "reports": reports}


def call(cfg, request):
    req = dict(request)
    seat = req["seat"]
    key = req.get("key", req.get("name", ""))
    if seat not in cfg["seats"] or seat == "partner" or not key.startswith("test/"):
        return {"ok": False, "result": "refused-scope"}
    with locked(cfg) as root:
        status = sync(cfg, root, seat)
        if req["call"] == "save":
            if not store.KEY_RE.fullmatch(key) or scrub(key)[1] or req.get("first_saved"):
                return {"ok": False, "result": "refused-key-or-resend"}
            if status["result"] == "retry-restore":
                return status
            return submit(cfg, root, req)
        if req["call"] not in ("read", "read-doc"):
            return {"ok": False, "result": "refused-operation"}
        path = head_path(root, req)
        if not status["ok"]:
            switch = store.read_json(Path(cfg["data_dir"]) / "off.json", {})
            if status["result"] != "offline" or switch.get("off") is not False or not path.exists():
                return status
            return {"ok": True, "result": "cached", "entry": resolve(path)}
        res = wire(cfg, req)
        if res["ok"]:
            res["entry"] = project(path, res["entry"])
        return res
