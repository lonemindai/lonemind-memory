"""The LoneMind Net database: the write rule, reads, search, the change feed and erase.

The rule is the one check_design.py checked against net-schema.sql. No content is ever logged.
"""
import hashlib
import json
import os
import re
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from scrub import scrub

SCHEMA = Path(__file__).with_name("net-schema.sql")
SCHEMA_VERSION = 2
DAYS = {"fact": 90, "state": 7, "pointer": 90}  # a ruling never expires
KINDS = ("ruling", "fact", "state", "pointer")
KEY_RE = re.compile(r"[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*){2,}")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9._][A-Za-z0-9._-]*)+")
OP_RE = re.compile(r"[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
RULING_RE = re.compile(r"\bregister\s+\d+", re.I)
MAX_VALUE, MAX_DOC, MAX_SOURCE = 64 * 1024, 1024 * 1024, 500
ERASED = "[erased]"
MIN_COPY = 12  # erased text shorter than this is listed, not searched for in other items
STAMP = "%Y-%m-%dT%H:%M:%S.%fZ"


class Refused(Exception):
    def __init__(self, result, **more):
        super().__init__(result)
        self.reply = {"ok": False, "result": result, **more}


def utcnow():
    return datetime.now(timezone.utc)


def stamp(last=None):
    """Server save time to the microsecond, always later than the one before it for that key."""
    now = utcnow()
    if last:
        now = max(now, parse_stamp(last) + timedelta(microseconds=1))
    return now.strftime(STAMP)


def parse_stamp(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf8"))
    except FileNotFoundError:
        return default


def write_json(path, value):
    path = Path(path)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}")
    with open(temp, "w", encoding="utf8") as handle:
        json.dump(value, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


def connect(path):
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=5)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA secure_delete=ON")
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA synchronous=FULL")
    return db


def create(path):
    db = connect(path)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("BEGIN;" + SCHEMA.read_text(encoding="utf8") + "COMMIT;")
        db.execute("INSERT INTO search(search, rank) VALUES('secure-delete', 1)")
        db.execute("INSERT INTO meta VALUES('epoch', ?)", (uuid.uuid4().hex,))
        db.execute("INSERT INTO meta VALUES('created_at', ?)", (stamp(),))
    finally:
        db.close()
    os.chmod(path, 0o600)


def check_file(path, live=False):
    """None if the database at path is whole, else why not. Opens it, so call it on the live file or a copy.

    live=True asks only for proof of damage: a lock or disk I/O error is not proof, so the live file is left alone.
    """
    try:
        db = sqlite3.connect(path, isolation_level=None, timeout=5)
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                return "wrong schema version"
            rows = db.execute("PRAGMA integrity_check").fetchall()
            if rows != [("ok",)]:
                return "integrity check failed"
            if db.execute("PRAGMA foreign_key_check").fetchone():
                return "link check failed"
            db.execute("INSERT INTO search(search, rank) VALUES('integrity-check', 1)")
        finally:
            db.close()
    except sqlite3.DatabaseError as error:
        if live and isinstance(error, sqlite3.OperationalError):
            return None
        return f"cannot be read ({type(error).__name__})"
    return None


class Store:
    def __init__(self, data_dir, test_mode=True):
        self.data = Path(data_dir)
        self.path = self.data / "net.sqlite"
        self.ledger_path = self.data / "erased.json"
        self.test_mode = test_mode
        self.db = None

    def open(self):
        self.db = connect(self.path)
        self.db.execute("PRAGMA journal_mode=WAL")

    def close(self):
        if self.db:
            self.db.close()
            self.db = None

    def meta(self, name):
        row = self.db.execute("SELECT value FROM meta WHERE name=?", (name,)).fetchone()
        return row[0] if row else None

    def set_meta(self, name, value):
        self.db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (name, value))

    def seq(self):
        row = self.db.execute("SELECT seq FROM sqlite_sequence WHERE name='changes'").fetchone()
        return row[0] if row else 0

    def rows(self):
        return sum(self.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("versions", "documents"))

    def ledger(self):
        return read_json(self.ledger_path, {"items": []})

    def _erased_ops(self):
        return {op for item in self.ledger()["items"] for op in item["ops"]}

    def log_call(self, caller, seat, call, result):
        self.db.execute("INSERT INTO calls VALUES(?,?,?,?,?)", (stamp(), caller, seat, call, result))

    # ---- input checks ----------------------------------------------------

    def _common(self, op, seat, source, observed, first_saved, label):
        if not isinstance(op, str) or not OP_RE.fullmatch(op):
            raise Refused("refused-bad-op", detail="op must be a UUID")
        if not isinstance(source, str) or not source.strip():
            raise Refused("refused-no-source", detail="a save needs a source")
        if len(source) > MAX_SOURCE:
            raise Refused("refused-too-large", detail="source")
        if self.test_mode and not label.startswith("test/"):
            raise Refused("refused-test-mode", detail="test mode: only names under test/ are accepted")
        if op in self._erased_ops():
            raise Refused("refused-erased", detail="this save belongs to an erased item")
        now = stamp()
        try:
            if first_saved is not None:
                first_saved = parse_stamp(first_saved).strftime(STAMP)
            observed = observed or (first_saved or now)[:10]
            observed = date.fromisoformat(observed).isoformat()
        except (ValueError, TypeError, AttributeError):
            raise Refused("refused-bad-date", detail="dates are YYYY-MM-DD") from None
        if first_saved:
            name_hash = hashlib.sha256(label.encode("utf8")).hexdigest()
            if any(e["name_sha256"] == name_hash and first_saved <= e["at"] for e in self.ledger()["items"]):
                raise Refused("refused-erased", detail="this name was erased after that save was first made")
        if observed > now[:10]:
            raise Refused("refused-future-date", detail=f"today is {now[:10]} UTC")
        return observed, first_saved

    def _resend_window(self, seat, first_saved):
        restored = self.meta("restored_at")
        oldest = (utcnow() - timedelta(days=30 if seat == "partner" else 7)).strftime(STAMP)
        if not restored or restored < oldest or first_saved >= restored:
            raise Refused("refused-not-a-resend")
        return restored

    def _beats(self, table, column, name, tip_seat, tip_at, restored_at, first_saved):
        """A resent save replaces what a seat saved after the restore, never a newer save it did not see lost."""
        newer = self.db.execute(
            f"SELECT 1 FROM {table} WHERE {column}=? AND recorded_at>=? AND (recorded_at<? OR seat='partner')",
            (name, first_saved, restored_at)).fetchone()
        return tip_seat != "partner" and tip_at >= restored_at and not newer

    # ---- facts -----------------------------------------------------------

    def current(self, key):
        row = self.db.execute("SELECT op, value, kind, seat, source, date, recorded_at, recheck, withdrawn FROM versions "
                              "WHERE key=? ORDER BY id DESC LIMIT 1", (key,)).fetchone()
        if not row:
            return None
        entry = dict(zip(("op", "value", "kind", "seat", "source", "date", "recorded_at", "recheck", "withdrawn"), row))
        entry["withdrawn"] = bool(entry["withdrawn"])
        entry["status"] = ("no-longer-true" if entry["withdrawn"]
                           else "UNKNOWN" if stamp()[:10] > entry["recheck"] else "current")
        entry["key"] = key
        return entry

    def similar(self, key):
        parts = key.split("/")
        like = lambda s: s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = self.db.execute(
            "SELECT DISTINCT key FROM versions WHERE key<>? AND key NOT LIKE 'erased/%' AND "
            "(key LIKE ? ESCAPE '\\' OR key LIKE ? ESCAPE '\\') ORDER BY key LIMIT 5",
            (key, like("/".join(parts[:-1])) + "/%", "%/" + like(parts[-1]))).fetchall()
        return [r[0] for r in rows]

    def write(self, *, op, key, value, seat, source, replaces=None, observed=None, first_saved=None, kind=None,
              withdrawn=False):
        """replaces = the op of the version the writer read (None for a new key).

        first_saved = the server time of the original save; only for resends after a restore.
        The seat "partner" (the web page, step B5) replaces whatever is current.
        """
        if not isinstance(key, str) or len(key) > 200 or not KEY_RE.fullmatch(key):
            raise Refused("refused-bad-key", detail="a key is area/topic/name in lower case")
        if scrub(key)[1]:
            raise Refused("refused-secret-in-key")
        if kind is not None and kind not in KINDS:
            raise Refused("refused-bad-kind", detail="kinds: " + ", ".join(KINDS))
        if value is None and withdrawn:
            tip_now = self.current(key)
            value = tip_now["value"] if tip_now else None
        if not isinstance(value, str) or not value.strip():
            raise Refused("refused-no-value")
        value, found = scrub(value)
        source, found_source = scrub(source) if isinstance(source, str) else (source, [])
        found += found_source
        if len(value.encode("utf8")) > MAX_VALUE:
            raise Refused("refused-too-large", detail="value over 64 KB")
        observed, first_saved = self._common(op, seat, source, observed, first_saved, key)
        db = self.db
        with db:
            db.execute("BEGIN IMMEDIATE")
            seen = db.execute("SELECT key, value, recorded_at FROM versions WHERE op=?", (op,)).fetchone()
            if seen:
                if seen[:2] != (key, value):
                    raise Refused("refused-op-reused")
                return self._saved("already-saved", key, op, seen[2], found)
            tip = db.execute("SELECT id, op, date, recorded_at, kind, seat FROM versions WHERE key=? "
                             "ORDER BY id DESC LIMIT 1", (key,)).fetchone()
            if first_saved:
                restored = self._resend_window(seat, first_saved)
                if tip and tip[3] >= first_saved and not self._beats("versions", "key", key, tip[5], tip[3],
                                                                     restored, first_saved):
                    raise Refused("refused-older", current=self.current(key))
            elif seat != "partner" and ((tip[1] if tip else None) != replaces or (tip and tip[2] > observed)):
                raise Refused("refused-stale", current=self.current(key))
            if seat != "partner" and (kind == "ruling" or (tip and tip[4] == "ruling")):
                if not RULING_RE.search(source):
                    raise Refused("refused-ruling", detail="a ruling needs the partner register number: 'register N'")
                kind = "ruling"
            kind = kind or (tip[4] if tip else "ruling" if seat == "partner" else "fact")
            now = first_saved or stamp(tip[3] if tip else None)
            recheck = "9999-12-31" if kind == "ruling" else (
                date.fromisoformat(observed) + timedelta(days=DAYS[kind])).isoformat()
            row = db.execute(
                "INSERT INTO versions(key,value,kind,seat,source,date,recorded_at,recheck,withdrawn,previous,op)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (key, value, kind, seat, source, observed, now, recheck, int(bool(withdrawn)),
                 tip[0] if tip else None, op)).lastrowid
            db.execute("DELETE FROM search WHERE key=? AND ref LIKE 'v%'", (key,))
            if not withdrawn:
                db.execute("INSERT INTO search VALUES(?,?,?)", (f"v{row}", key, value))
            db.execute("INSERT INTO changes(ref,at) VALUES(?,?)", (f"v{row}", now))
        return self._saved("saved", key, op, now, found)

    def _saved(self, result, key, op, recorded_at, found):
        reply = {"ok": True, "result": result, "op": op, "recorded_at": recorded_at, "seq": self.seq(),
                 "similar": self.similar(key)}
        if found:
            reply["notice"] = "blanked before saving: " + ", ".join(sorted(set(found)))
        return reply

    # ---- documents -------------------------------------------------------

    def current_doc(self, name):
        row = self.db.execute("SELECT op, body, seat, source, date, recorded_at, owner FROM documents "
                              "WHERE name=? ORDER BY id DESC LIMIT 1", (name,)).fetchone()
        if not row:
            return None
        entry = dict(zip(("op", "body", "seat", "source", "date", "recorded_at", "owner"), row))
        entry["body"] = entry["body"].decode("utf8", "replace")
        entry["name"] = name
        return entry

    def write_doc(self, *, op, name, body, seat, source, replaces=None, observed=None, first_saved=None, owner=None,
                  taken=False):
        """The same rule for a copied memory file, plus one owner per name. An empty body means removed."""
        if (not isinstance(name, str) or len(name) > 300 or not NAME_RE.fullmatch(name)
                or any(part in (".", "..") for part in name.split("/"))):
            raise Refused("refused-bad-name")
        if scrub(name)[1]:
            raise Refused("refused-secret-in-key")
        if not isinstance(body, str):
            raise Refused("refused-no-value")
        body, found = scrub(body)
        source, found_source = scrub(source) if isinstance(source, str) else (source, [])
        found += found_source
        data = body.encode("utf8")
        if len(data) > MAX_DOC:
            raise Refused("refused-too-large", detail="document over 1 MB")
        observed, first_saved = self._common(op, seat, source, observed, first_saved, name)
        sha = hashlib.sha256(data).hexdigest()
        db = self.db
        with db:
            db.execute("BEGIN IMMEDIATE")
            seen = db.execute("SELECT name, sha, recorded_at FROM documents WHERE op=?", (op,)).fetchone()
            if seen:
                if seen[:2] != (name, sha):
                    raise Refused("refused-op-reused")
                return self._saved_doc("already-saved", op, seen[2], found)
            tip = db.execute("SELECT id, op, owner, recorded_at, seat FROM documents WHERE name=? "
                             "ORDER BY id DESC LIMIT 1", (name,)).fetchone()
            if seat != "partner":
                if tip and tip[2] != seat:
                    raise Refused("refused-not-owner", owner=tip[2])
                owner = seat
            else:
                owner = tip[2] if tip else owner
                if not owner:
                    raise Refused("refused-no-such-file")
            if first_saved:
                restored = self._resend_window(seat, first_saved)
                if tip and tip[3] >= first_saved and not self._beats("documents", "name", name, tip[4], tip[3],
                                                                     restored, first_saved):
                    raise Refused("refused-older", current=self.current_doc(name))
            elif seat != "partner" and (tip[1] if tip else None) != replaces:
                raise Refused("refused-stale", current=self.current_doc(name))
            if seat != "partner" and tip and tip[4] == "partner" and not taken:
                raise Refused("refused-correction-not-taken", current=self.current_doc(name))
            now = first_saved or stamp(tip[3] if tip else None)
            row = db.execute(
                "INSERT INTO documents(name,sha,body,seat,source,date,recorded_at,previous,op,owner) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (name, sha, data, seat, source, observed, now, tip[0] if tip else None, op, owner)).lastrowid
            db.execute("DELETE FROM search WHERE key=? AND ref LIKE 'd%'", (name,))
            if data:
                db.execute("INSERT INTO search VALUES(?,?,?)", (f"d{row}", name, body))
            db.execute("INSERT INTO changes(ref,at) VALUES(?,?)", (f"d{row}", now))
        return self._saved_doc("saved", op, now, found)

    def _saved_doc(self, result, op, recorded_at, found):
        reply = {"ok": True, "result": result, "op": op, "recorded_at": recorded_at, "seq": self.seq()}
        if found:
            reply["notice"] = "blanked before saving: " + ", ".join(sorted(set(found)))
        return reply

    # ---- reads -----------------------------------------------------------

    def search(self, query, limit=20):
        words = str(query).split()[:20]
        if not words:
            return []
        match = " ".join('"' + w.replace('"', '""') + '"' for w in words)
        hits = []
        for ref, name, snippet in self.db.execute(
                "SELECT ref, key, snippet(search, 2, '', '', ' ... ', 24) FROM search WHERE search MATCH ? "
                "ORDER BY rank LIMIT ?", (match, max(1, min(int(limit), 100)))):
            entry = self.current(name) if ref.startswith("v") else self.current_doc(name)
            hit = {"type": "fact" if ref.startswith("v") else "document", "name": name, "snippet": snippet}
            for field in ("seat", "source", "date", "kind", "status", "op"):
                if field in entry:
                    hit[field] = entry[field]
            hits.append(hit)
        return hits

    def changes(self, since, epoch, limit=500):
        """What changed after number `since`. A different epoch means a restore or erase: start again from 0."""
        now_epoch = self.meta("epoch")
        reset = epoch is not None and epoch != now_epoch
        since = 0 if reset else int(since or 0)
        rows = self.db.execute("SELECT seq, ref, at FROM changes WHERE seq>? ORDER BY seq LIMIT ?",
                               (since, limit + 1)).fetchall()
        items = []
        for seq, ref, at in rows[:limit]:
            table, column = ("versions", "key") if ref.startswith("v") else ("documents", "name")
            found = self.db.execute(f"SELECT {column}, seat, op FROM {table} WHERE id=?", (int(ref[1:]),)).fetchone()
            if found:
                items.append({"seq": seq, "type": "fact" if table == "versions" else "document",
                              "name": found[0], "seat": found[1], "op": found[2], "at": at})
        more = len(rows) > limit
        return {"epoch": now_epoch, "reset": reset, "items": items, "more": more,
                "seq": rows[limit - 1][0] if more else self.seq()}

    def listing(self):
        """Every key and every document name in the store, with its version count and current writer."""
        keys = [{"key": k, "versions": n, "seat": self.current(k)["seat"]} for k, n in
                self.db.execute("SELECT key, COUNT(*) FROM versions GROUP BY key ORDER BY key")]
        docs = [{"name": d, "versions": n, "owner": self.current_doc(d)["owner"]} for d, n in
                self.db.execute("SELECT name, COUNT(*) FROM documents GROUP BY name ORDER BY name")]
        return {"keys": keys, "documents": docs}

    # ---- erase -----------------------------------------------------------

    def erase(self, item, seat, source):
        """Blank one item (a key or a document name) everywhere in the live database. Returns a report.

        The ledger is written first, so a crash part way is finished at the next start.
        """
        name_hash = hashlib.sha256(item.encode("utf8")).hexdigest()
        ops = [r[0] for r in self.db.execute("SELECT op FROM versions WHERE key=? UNION ALL "
                                             "SELECT op FROM documents WHERE name=?", (item, item))]
        if not ops:
            done = [e for e in self.ledger()["items"] if e["name_sha256"] == name_hash]
            if done:
                return {"ok": True, "result": "already-erased", "erased_at": done[-1]["at"]}
            return {"ok": False, "result": "no-such-item"}
        source, found = scrub(source)
        ledger = self.ledger()
        entry = {"name_sha256": name_hash, "at": stamp(), "ops": ops, "seat": seat, "source": source, "purged": False,
                 "scoured": False}
        ledger["items"].append(entry)
        write_json(self.ledger_path, ledger)
        report = self._blank({item})
        self._mark_scoured()
        if found:
            report["notice"] = "blanked before saving: " + ", ".join(sorted(set(found)))
        return {"ok": True, "result": "erased", "erased_at": entry["at"], **report}

    def apply_ledger(self):
        """Erase again anything a restore (or a crash) left behind. Matches saves by id, never by name."""
        erased = sorted(self._erased_ops())
        if not erased:
            return 0
        names = set()
        for chunk in (erased[i:i + 500] for i in range(0, len(erased), 500)):
            marks = ",".join("?" * len(chunk))
            names |= {r[0] for r in self.db.execute(
                f"SELECT key FROM versions WHERE op IN ({marks}) AND value<>? "
                f"UNION SELECT name FROM documents WHERE op IN ({marks}) AND body<>CAST(? AS BLOB)",
                (*chunk, ERASED, *chunk, ERASED))}
        if names:
            self._blank(names)
        elif any(e.get("scoured") is False for e in self.ledger()["items"]):
            self.scour()  # stopped between the commit and the rewrite of the file
        self._mark_scoured()
        return len(names)

    def _mark_scoured(self):
        ledger = self.ledger()
        for entry in ledger["items"]:
            entry["scoured"] = True
        write_json(self.ledger_path, ledger)

    def _blank(self, items):
        db = self.db
        texts, short, copies = set(), 0, []
        for item in items:
            for (value,) in db.execute("SELECT value FROM versions WHERE key=?", (item,)):
                texts.add(value.strip())
            for (body,) in db.execute("SELECT body FROM documents WHERE name=?", (item,)):
                texts.add(body.decode("utf8", "replace").strip())
        texts.discard("")
        texts.discard(ERASED)
        short = sum(1 for t in texts if len(t) < MIN_COPY)
        texts = sorted((t for t in texts if len(t) >= MIN_COPY), key=len, reverse=True)
        blocks = db.execute("SELECT name, sql FROM sqlite_master WHERE name IN "
                            "('freeze_versions','freeze_documents')").fetchall()
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("PRAGMA defer_foreign_keys=ON")
            for name, _ in blocks:
                db.execute(f"DROP TRIGGER {name}")
            for item in items:
                gone = "erased/" + uuid.uuid4().hex
                refs = [f"v{r[0]}" for r in db.execute("SELECT id FROM versions WHERE key=?", (item,))]
                refs += [f"d{r[0]}" for r in db.execute("SELECT id FROM documents WHERE name=?", (item,))]
                db.executemany("DELETE FROM search WHERE ref=?", [(r,) for r in refs])
                db.execute("UPDATE versions SET key=?, value=?, source=? WHERE key=?",
                           (gone + "/item", ERASED, ERASED, item))
                db.execute("UPDATE documents SET name=?, body=CAST(? AS BLOB), sha=?, source=? WHERE name=?",
                           (gone, ERASED, hashlib.sha256(ERASED.encode()).hexdigest(), ERASED, item))
            for text in texts:
                for row, key, value, source in db.execute(
                        "SELECT id, key, value, source FROM versions WHERE instr(value,?) OR instr(source,?)",
                        (text, text)).fetchall():
                    value = value.replace(text, ERASED)
                    db.execute("UPDATE versions SET value=?, source=? WHERE id=?",
                               (value, source.replace(text, ERASED), row))
                    self._reindex(f"v{row}", key, value)
                    copies.append(key)
                raw = text.encode("utf8")
                for row, name, body, source in db.execute(
                        "SELECT id, name, body, source FROM documents WHERE instr(body,CAST(? AS BLOB)) "
                        "OR instr(source,?)", (text, text)).fetchall():
                    body = body.replace(raw, ERASED.encode())
                    db.execute("UPDATE documents SET body=?, sha=?, source=? WHERE id=?",
                               (body, hashlib.sha256(body).hexdigest(), source.replace(text, ERASED), row))
                    self._reindex(f"d{row}", name, body.decode("utf8", "replace"))
                    copies.append(name)
            for _, sql in blocks:
                db.execute(sql)
            self.set_meta("epoch", uuid.uuid4().hex)
        self.scour()
        return {"copies_blanked_in": sorted(set(copies)), "short_texts_not_searched_elsewhere": short,
                "texts": texts}  # for the service's own file search; never sent to a caller

    def _reindex(self, ref, name, text):
        if self.db.execute("DELETE FROM search WHERE ref=?", (ref,)).rowcount:
            self.db.execute("INSERT INTO search VALUES(?,?,?)", (ref, name, text))

    def scour(self):
        """Rewrite the search index and the whole database file, and empty the write-ahead log."""
        self.db.execute("INSERT INTO search(search) VALUES('optimize')")
        self.db.execute("VACUUM")
        busy = self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        if busy:
            raise sqlite3.OperationalError("write-ahead log could not be emptied")
