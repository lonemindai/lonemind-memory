"""A private LoneMind Net instance under /tmp: its own database, socket, backup folder and fake notifier."""
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.dont_write_bytecode = True
SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

import backup  # noqa: E402
import lmnet  # noqa: E402

FAILED = []
PASSED = []


def check(label, good, detail=""):
    (PASSED if good else FAILED).append(label)
    print(f"{'ok  ' if good else 'FAIL'} {label}" + (f": {detail}" if detail != "" else ""), flush=True)


class Env:
    def __init__(self, **extra):
        self.tmp = Path(tempfile.mkdtemp(prefix="lmt-", dir="/tmp"))
        self.data, self.root = self.tmp / "data", self.tmp / "n"
        self.socket = str(self.tmp / "s" / "net.sock")
        self.log = self.tmp / "daemon.log"
        self.notes = self.tmp / "notes.log"
        self.root.mkdir()
        (self.root / backup.MARKER).touch()
        self.cfg = {"data_dir": str(self.data), "socket": self.socket, "backup_dir": str(self.root),
                    "test_mode": True, "stale_hours": 3, "watch_seconds": 1,
                    "notify": [sys.executable, "-c",
                               f"import sys; open({str(self.notes)!r},'a').write(sys.argv[1]+chr(10))"],
                    "seats": ["amber", "indigo", "ochre"], **extra}
        self.config = self.tmp / "config.json"
        self.proc = None
        self.save_config()

    def save_config(self):
        self.config.write_text(json.dumps(self.cfg))

    def env(self):
        return dict(os.environ, LONEMIND_NET_CONFIG=str(self.config), PYTHONDONTWRITEBYTECODE="1")

    def start(self, wrapper=None, extra=None):
        script = [str(wrapper)] if wrapper else [str(SRC / "lmnetd.py")]
        Path(self.socket).unlink(missing_ok=True)
        with open(self.log, "ab") as log:
            self.proc = subprocess.Popen([sys.executable, "-B", *script], env={**self.env(), **(extra or {})},
                                         stdout=log, stderr=log)
        for _ in range(200):
            if Path(self.socket).exists():
                try:
                    self.call("health")
                    return self
                except OSError:
                    pass
            if self.proc.poll() is not None:
                raise RuntimeError("service exited: " + self.log.read_text()[-600:])
            time.sleep(0.05)
        raise RuntimeError("service did not start")

    def stop(self, sig=signal.SIGTERM):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(sig)
            self.proc.wait(30)
        self.proc = None

    def call(self, call, seat="amber", **fields):
        return lmnet.send(self.socket, {"call": call, "seat": seat, **fields}, timeout=120)

    def save(self, key, value, seat="amber", source="test", op=None, **more):
        return self.call("save", seat, key=key, value=value, source=source, op=op or uuid.uuid4().hex, **more)

    def cli(self, *args, seat="amber", text=None):
        return subprocess.run([sys.executable, "-B", str(SRC / "lmnet.py"), "--seat", seat, *args], env=self.env(),
                              capture_output=True, text=True, input=text, timeout=120)

    def offline_restore(self, *name):
        return subprocess.run([sys.executable, "-B", str(SRC / "lmnetd.py"), "--restore", *name], env=self.env(),
                              capture_output=True, text=True, timeout=120)

    def count(self, sql, *args):
        db = sqlite3.connect(f"file:{self.data / 'net.sqlite'}?mode=ro", uri=True)
        try:
            return db.execute(sql, args).fetchone()[0]
        finally:
            db.close()

    def close(self):
        self.stop(signal.SIGKILL)
        shutil.rmtree(self.tmp, ignore_errors=True)


def files_holding(needles, *folders):
    """Every file under the folders (or the file itself) holding any needle, ignoring letter case."""
    found, looked = [], 0
    wanted = [n.lower().encode() for n in needles]
    for folder in map(Path, folders):
        paths = [folder] if folder.is_file() else sorted(p for p in folder.rglob("*") if p.is_file())
        for path in paths:
            data = path.read_bytes().lower()
            looked += 1
            if any(n in data for n in wanted):
                found.append(str(path))
    return found, looked


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
