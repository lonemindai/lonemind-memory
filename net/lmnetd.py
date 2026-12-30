#!/usr/bin/env python3
"""LoneMind Net service: one JSON line in, one JSON line out, on a Unix socket only.

No network door is opened here (that is step B4). Nothing a caller sends is ever logged.
  lmnetd.py                    serve
  lmnetd.py --restore [FILE]   restore from a backup while the service is stopped
"""
import fcntl
import json
import os
import signal
import socket
import socketserver
import sqlite3
import struct
import subprocess
import sys
import threading
from datetime import timedelta
from pathlib import Path

sys.dont_write_bytecode = True

import backup
import store as st

CONFIG = Path(os.environ.get("LONEMIND_NET_CONFIG", "~/.config/lonemind-net/config.json")).expanduser()
MAX_REQUEST = 3 * 1024 * 1024
ADMIN = ("health", "off", "on", "backup", "restore")  # still answered while the store is off


def say(*words):
    print("lonemind-netd:", *words, file=sys.stderr, flush=True)


def load_config(path=CONFIG):
    cfg = json.loads(Path(path).read_text(encoding="utf8"))
    for name in ("data_dir", "socket", "backup_dir"):
        cfg[name] = str(Path(cfg[name]).expanduser())
    cfg.setdefault("test_mode", True)
    cfg.setdefault("stale_hours", 3)
    cfg.setdefault("notify", None)
    cfg.setdefault("note_files", [])  # seat memory files the note bridge copies; empty until step B3
    return cfg


OFF_REPLY = {"ok": False, "result": "off", "detail": "LoneMind Net is off; `lmnet on` turns it on"}


class Service:
    def __init__(self, cfg):
        self.cfg = cfg
        self.data = Path(cfg["data_dir"])
        self.root = Path(cfg["backup_dir"])
        self.db_lock = threading.RLock()  # every use of the database
        self.job_lock = threading.Lock()  # one backup, restore or erase at a time
        self.switch_lock = threading.RLock()  # so a late read of the backup volume copy never overwrites `lmnet off`
        self.rebuild = False
        self.store = st.Store(self.data, cfg["test_mode"])
        self.held = None
        self.started = st.stamp()
        self.pending_seq = None
        self.wake_writer = threading.Event()
        self.stop = threading.Event()
        for folder in (self.data, self.data / "state", self.data / "damaged"):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock_file = open(self.data / "daemon.lock", "w")
        fcntl.flock(self.lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if a service already runs

    # ---- state files -----------------------------------------------------

    def state(self, name, default=None):
        return st.read_json(self.data / "state" / f"{name}.json", {} if default is None else default)

    def set_state(self, name, value):
        st.write_json(self.data / "state" / f"{name}.json", value)

    # ---- off switch ------------------------------------------------------

    def switch(self):
        try:
            self.load_switch()
            value = st.read_json(self.data / "off.json")
            if value is None:
                return {"off": True, "by": "service",
                        "why": f"{self.switch_unread}, so the store stays off until its copy is read"}
            return dict(value, off=bool(value["off"]))
        except (ValueError, KeyError, TypeError):
            return {"off": True, "by": "service", "why": "off switch file unreadable"}

    def is_off(self):
        return self.switch()["off"]

    def set_switch(self, off, by, why=""):
        with self.switch_lock:
            st.write_json(self.data / "off.json", {"off": off, "by": by, "why": why, "at": st.stamp()})
            return self.copy_switch()

    def copy_switch(self):
        try:
            if not backup.reachable(self.root):
                return False
            backup.put((self.data / "off.json").read_bytes(), self.root / "off.json")
            return True
        except OSError:
            return False

    def load_switch(self):
        """A rebuilt node takes the copy on the backup volume. If the backup volume holds none the store comes back on, and says so.
        While the backup volume cannot be reached, or its copy cannot be read, nothing is written, so the store reads as
        off and the copy on the backup volume is kept. `lmnet on` by a person ends that."""
        with self.switch_lock:
            self.switch_unread = "the backup folder cannot be reached"
            if (self.data / "off.json").exists() or not backup.reachable(self.root):
                return
            try:
                copy = st.read_json(self.root / "off.json")
                off = False if copy is None else bool(copy["off"])
            except (OSError, ValueError, KeyError, TypeError):
                self.switch_unread = "the off switch copy on the backup volume cannot be read (`lmnet on` turns the store on)"
                return
            why = "taken from the copy on the backup volume" if copy is not None else (
                "no copy on the backup volume, so the store came back ON" if self.rebuild else "new store")
            self.set_switch(off, "service", why)

    # ---- start and restore -----------------------------------------------

    def start(self):
        missing = not self.store.path.exists()
        self.rebuild = missing and (not backup.reachable(self.root) or bool(backup.backups(self.root)))
        self.load_switch()
        backup.take_ledger(self.store, self.root)
        if missing:
            if not backup.reachable(self.root):
                self.held = "no database, and the backup folder is not reachable"
            elif backup.backups(self.root):
                self.self_restore("self-missing")
            else:
                st.create(self.store.path)
                self.store.open()
        else:
            problem = st.check_file(self.store.path, live=True)
            if problem:
                say("database failed its start-up check")
                self.self_restore("self-damaged")
            else:
                self.store.open()
                self.store.apply_ledger()
        if self.store.db:
            self.save_last()
        if self.held:
            say("held:", self.held)
            self.notify_later("LoneMind Net store held", f"The store is not serving: {self.held}. See `lmnet health`.")

    def self_restore(self, reason):
        """Restore with no person involved. Call with no calls being served, or with both locks held."""
        report = backup.restore(self.store, self.root, reason)
        self.after_restore(report)
        if report["restored"]:
            say("restored by itself; change numbers lost:", report["gap"])
            self.notify_later("LoneMind Net restored itself",
                        f"Reason {reason}. Backup {report['backup']}. Change numbers lost: {report['gap']}. "
                        f"Replaced file kept at {report['kept_replaced_file']}. Writers resend (restore guide).")
        else:
            self.held = "the database is damaged or missing and no backup passes its check"
        return report

    def after_restore(self, report):
        self.set_state("restore", report)
        if report["restored"]:
            self.held = None
            self.save_last()

    def save_last(self):
        value = {"seq": self.store.seq(), "epoch": self.store.meta("epoch"), "at": st.stamp()}
        self.set_state("last", value)
        self.pending_seq = value
        self.wake_writer.set()

    def write_behind(self):
        """Put the last change number on the backup volume without making a save wait for the backup disk."""
        while not self.stop.is_set():
            self.wake_writer.wait()
            self.wake_writer.clear()
            self.flush_seq()

    def flush_seq(self):
        value = self.pending_seq
        if value is None:
            return
        try:
            if backup.reachable(self.root):
                st.write_json(self.root / "last-seq.json", value)
        except OSError:
            pass

    # ---- backup and alarm ------------------------------------------------

    def backup_age(self):
        good = self.state("backup").get("good")
        since = good["at"] if good else (self.store.meta("created_at") if self.store.db else self.started)
        return (st.utcnow() - st.parse_stamp(since)).total_seconds() / 3600

    def stale(self):
        with self.db_lock:
            return self.backup_age() > self.cfg["stale_hours"]

    def notify(self, subject, text):
        """One machine note to the board. True only when the post command said it worked."""
        command = self.cfg["notify"]
        if not command:
            return False
        if self.cfg["test_mode"]:  # so that a test's notice never reads like a real one
            subject, text = "TEST " + subject, "Test-mode store, no real memory in it. " + text
        try:
            return subprocess.run([*command, subject, text], timeout=150, stdin=subprocess.DEVNULL,
                                  capture_output=True).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def notify_later(self, subject, text):
        """For notes sent while calls wait: a slow board must not keep a restored store from serving."""
        threading.Thread(target=self.notify, args=(subject, text)).start()

    def check_stale(self):
        state = self.state("backup")
        if not self.stale() or state.get("noted"):
            return
        good = state.get("good")
        if self.notify("LoneMind Net backup stale",
                       f"No good backup for over {self.cfg['stale_hours']} hours. Last good: "
                       f"{good['at'] if good else 'none'}. Last error: {state.get('last_error', 'none')}. "
                       "Saving continues. Check the backup folder and lonemind-net-backup.timer."):
            state = self.state("backup")
            state["noted"] = True
            self.set_state("backup", state)

    def watch(self):
        while not self.stop.wait(self.cfg.get("watch_seconds", 300)):
            try:
                self.check_stale()
            except Exception as error:  # keep watching
                say("stale check failed:", type(error).__name__)

    def run_backup(self):
        """Call with job_lock held."""
        if not self.store.db:
            return {"ok": False, "result": "store-held", "detail": self.held}
        with self.db_lock:  # hourly look at the file on the disk, which the open connection may not re-read
            if st.check_file(self.store.path, live=True):
                say("database failed its hourly check")
                self.store.close()
                if not self.self_restore("self-damaged")["restored"]:
                    return {"ok": False, "result": "store-held", "detail": self.held}
        state = self.state("backup")
        try:
            done = backup.take(self.store, self.root, self.db_lock)
        except backup.BackupError as error:
            state.update(failures=state.get("failures", 0) + 1, last_error=str(error), last_error_at=st.stamp())
            self.set_state("backup", state)
            say("backup failed:", error)
            return {"ok": False, "result": "backup-failed", "detail": str(error)}
        self.set_state("backup", {"good": done["good"], "failures": 0, "noted": False})
        self.copy_switch()
        self.copy_config()
        self.flush_seq()
        return {"ok": True, "result": "backed-up", "file": done["good"]["file"], "sha256": done["good"]["sha256"],
                "change_number": done["good"]["seq"], "export": done["export"], "purged": done["purged"]}

    def copy_config(self):
        """Keep the settings a rebuild reads (beside the code on the backup volume) the same as the ones in use."""
        folder = self.root / "code"
        try:
            if folder.is_dir():
                backup.put(CONFIG.read_bytes(), folder / "config.json")
        except OSError as error:
            say("settings copy failed:", type(error).__name__)

    # ---- calls -----------------------------------------------------------

    def health(self):
        state = self.state("backup")
        reply = {"ok": not self.held, "result": "health", "off": self.is_off(), "switch": self.switch(),
                 "test_mode": self.cfg["test_mode"], "held": self.held, "pid": os.getpid(),
                 "started": self.started, "backup_folder_reachable": backup.reachable(self.root),
                 "last_backup": state.get("good"), "backup_failures": state.get("failures", 0),
                 "backup_last_error": state.get("last_error"), "backup_stale": self.stale(),
                 "last_restore": self.state("restore") or None}
        with self.db_lock:
            if self.store.db:
                reply.update(epoch=self.store.meta("epoch"), change_number=self.store.seq(),
                             versions_and_documents=self.store.rows(),
                             erase_waiting_to_purge_backups=sum(
                                 not e["purged"] for e in self.store.ledger()["items"]))
        return reply

    def handle(self, request, caller, *, network_role=None):
        call, seat = request.get("call"), request.get("seat")
        allowed = self.cfg["seats"] if network_role is None else (network_role,)
        if seat not in allowed:
            return {"ok": False, "result": "refused-unknown-seat",
                    "detail": "only fleet seat names are accepted on the socket"}
        if call not in ADMIN and self.is_off():
            self.log(caller, seat, call, "off")
            return dict(OFF_REPLY)
        if call == "health":
            return self.health()
        if call in ("off", "on"):
            copied = self.set_switch(call == "off", seat)
            if call == "off":
                with self.db_lock:  # answer only after a call already using the store has finished
                    pass
            self.log(caller, seat, call, "done")
            return {"ok": True, "result": call, "copied_to_backup_folder": copied}
        if call == "backup":
            with self.job_lock:
                reply = self.run_backup()
            self.log(caller, seat, call, reply["result"])
            return reply
        if call == "restore":
            return self.person_restore(request, caller, seat)
        if self.held:
            return {"ok": False, "result": "store-held", "detail": self.held}
        if call == "erase":
            return self.erase(request, caller, seat)
        with self.db_lock:
            if self.is_off():  # switched off while this call waited for the store
                self.log(caller, seat, call, "off")
                return dict(OFF_REPLY)
            if call in ("save", "save-doc"):
                return self.save(request, caller, seat, call)
            if call == "read":
                entry = self.store.current(str(request.get("key")))
                return {"ok": True, "result": "found" if entry else "none", "entry": entry}
            if call == "read-doc":
                entry = self.store.current_doc(str(request.get("name")))
                return {"ok": True, "result": "found" if entry else "none", "entry": entry}
            if call == "search":
                return {"ok": True, "result": "hits",
                        "hits": self.store.search(request.get("query", ""), request.get("limit", 20))}
            if call == "changes":
                return {"ok": True, "result": "changes",
                        **self.store.changes(request.get("since", 0), request.get("epoch"))}
            if call == "list":
                return {"ok": True, "result": "list", **self.store.listing()}
        return {"ok": False, "result": "refused-unknown-call"}

    def save(self, request, caller, seat, call):
        fields = ["op", "source", "replaces", "observed", "first_saved"]
        fields += ["key", "value", "kind", "withdrawn"] if call == "save" else ["name", "body", "taken"]
        args = {f: request[f] for f in fields if request.get(f) is not None}
        for required in ("op", "source", "key" if call == "save" else "name"):
            args.setdefault(required, None)
        args.setdefault("value" if call == "save" else "body", None)
        try:
            reply = (self.store.write if call == "save" else self.store.write_doc)(seat=seat, **args)
        except st.Refused as refused:
            reply = refused.reply
        self.log(caller, seat, call, reply["result"])
        if reply["result"] == "saved":
            self.save_last()
        return reply

    def log(self, caller, seat, call, result):
        with self.db_lock:
            if self.store.db:
                self.store.log_call(caller, str(seat), str(call)[:20], str(result)[:40])

    def erase(self, request, caller, seat):
        item = str(request.get("item", ""))
        source = str(request.get("source", "")).strip()
        if self.cfg["test_mode"] and not item.startswith(("test/", "erased/")):
            return {"ok": False, "result": "refused-test-mode", "detail": "only items under test/ can be erased now"}
        if not source or (not item.startswith("test/") and not st.RULING_RE.search(source)):
            return {"ok": False, "result": "refused-no-source",
                    "detail": "erase needs a source; outside test/ it must name the partner register number"}
        with self.job_lock:
            with self.db_lock:
                if self.is_off():
                    self.log(caller, seat, "erase", "off")
                    return dict(OFF_REPLY)
                backup.take_ledger(self.store, self.root)
                reply = self.store.erase(item, seat, source[:st.MAX_SOURCE])
                if reply["result"] == "erased":
                    self.save_last()
                self.log(caller, seat, "erase", reply["result"])
            texts = reply.pop("texts", [])
            if reply["result"] == "erased":
                listed = self.copy_ledger()  # so a lost disk cannot bring the item back even if the backup below fails
                reply["seat_files_still_holding_it"] = self.files_holding(texts)
                taken = self.run_backup()
                reply["backup_after_erase"] = taken
                if taken["ok"]:
                    reply["older_copies"] = ("All earlier backups, exports and kept damaged files were deleted. "
                                             "No backup or export of this service holds the text now.")
                    if reply.get("short_texts_not_searched_elsewhere"):
                        reply["older_copies"] = (
                            "All earlier backups, exports and kept damaged files were deleted. The item is erased, "
                            f"but text under {st.MIN_COPY} characters was not searched for in OTHER items: a copy "
                            "there is still in the store and its backups.")
                else:
                    reply["older_copies"] = ("The new backup FAILED, so earlier backups and exports STILL HOLD the "
                                             "text. They are deleted by the next backup that succeeds (hourly).")
                    if not listed:
                        reply["older_copies"] += (
                            " The list of erased items could not be copied to the backup volume either: if the local disk is lost before "
                            "a backup succeeds, a rebuild brings the item back. Erase it again in that case.")
                reply["not_covered"] = ("Freed blocks on the Linux and backup disks are not overwritten; copies a "
                                        "seat made in its own files, and reworded copies, are not found.")
        return reply

    def copy_ledger(self):
        try:
            if backup.reachable(self.root):
                st.write_json(self.root / "erased.json", self.store.ledger())
                return True
        except OSError:
            pass
        return False

    def files_holding(self, texts):
        """Listed seat memory files that still hold an erased text, so their owner can clean them."""
        found = []
        for name in self.cfg["note_files"]:
            try:
                body = Path(name).read_text(encoding="utf8", errors="replace")
            except OSError:
                found.append(name + " (could not be read)")
                continue
            if any(text in body for text in texts):
                found.append(name)
        return found

    def person_restore(self, request, caller, seat):
        with self.job_lock, self.db_lock:
            report = backup.restore(self.store, self.root, f"asked-by-{seat}", request.get("file"))
            if report["restored"]:
                self.after_restore(report)
            elif not self.store.db and not self.held:
                self.store.open()
            self.log(caller, seat, "restore", "restored" if report["restored"] else "no-usable-backup")
        return {"ok": report["restored"], "result": "restored" if report["restored"] else "no-usable-backup", **report}

    def serve_peer(self, request, *, peer):
        """Only for tests. Peer identity must come from the transport."""
        roles = self.cfg.get("peers", {})
        role = roles.get(peer) if isinstance(peer, str) and peer else None
        if (self.cfg.get("test_mode") is not True or role not in ("remote", "partner")
                or not isinstance(request, dict) or request.get("seat") != role
                or request.get("call") not in ("save", "save-doc", "read", "read-doc",
                                                "search", "list", "changes")):
            return {"ok": False, "result": "refused-peer"}
        return self.serve_one(dict(request, seat=role), "peer=" + peer, network_role=role)

    def serve_one(self, request, caller, *, network_role=None):
        try:
            reply = self.handle(request, caller, network_role=network_role)
        except sqlite3.DatabaseError as error:
            say("database error:", type(error).__name__)
            reply = {"ok": False, "result": "store-error", "detail": type(error).__name__}
            if type(error) is sqlite3.DatabaseError:  # the form a damaged file takes
                with self.job_lock, self.db_lock:
                    self.store.close()
                    if st.check_file(self.store.path, live=True):
                        if self.self_restore("self-damaged")["restored"]:
                            reply = {"ok": False, "result": "store-restored-retry",
                                     "detail": "the database was damaged and has been restored; send again"}
                    else:
                        self.store.open()
        except Exception as error:  # the message could quote caller text, so only its type is kept
            say("request failed:", type(error).__name__)
            reply = {"ok": False, "result": "error", "detail": type(error).__name__}
        try:
            if self.stale():
                reply["warning"] = "backup stale"
        except Exception:
            pass
        return reply


class Handler(socketserver.StreamRequestHandler):
    timeout = 30

    def handle(self):
        pid, uid, _ = struct.unpack("3i", self.connection.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        try:
            line = self.rfile.readline(MAX_REQUEST + 1)
            if uid != os.getuid():
                say("refused a caller from another Linux user, uid", uid)
                reply = {"ok": False, "result": "refused-other-user"}
            elif len(line) > MAX_REQUEST:
                reply = {"ok": False, "result": "refused-too-large"}
            else:
                try:
                    request = json.loads(line)
                    if not isinstance(request, dict):
                        raise ValueError
                except (ValueError, UnicodeDecodeError):
                    reply = {"ok": False, "result": "refused-bad-request"}
                else:
                    reply = self.server.service.serve_one(request, f"uid={uid} pid={pid}")
            self.wfile.write(json.dumps(reply).encode("utf8") + b"\n")
        except OSError:
            pass


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = False
    block_on_close = True
    request_queue_size = 64


def bind(path, service):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    path.unlink(missing_ok=True)  # safe: the data lock says no other service runs
    old = os.umask(0o177)
    try:
        server = Server(str(path), Handler)
    finally:
        os.umask(old)
    server.service = service
    return server


def main(argv):
    os.umask(0o077)
    cfg = load_config()
    service = Service(cfg)
    if argv[:1] == ["--restore"]:
        report = backup.restore(service.store, service.root, "asked-offline", argv[1] if len(argv) > 1 else None)
        service.after_restore(report)
        service.flush_seq()
        service.store.close()
        print(json.dumps(report, indent=2))
        return 0 if report["restored"] else 1
    service.start()
    server = bind(cfg["socket"], service)
    for job in (service.write_behind, service.watch):
        threading.Thread(target=job, daemon=True).start()

    def finish(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, finish)
    signal.signal(signal.SIGINT, finish)
    say("serving on", cfg["socket"], "test mode" if cfg["test_mode"] else "live")
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
        service.stop.set()
        service.flush_seq()
        with service.db_lock:
            service.store.close()
        Path(cfg["socket"]).unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
