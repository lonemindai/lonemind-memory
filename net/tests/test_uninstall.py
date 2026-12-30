"""uninstall.py in a throwaway home with a recording stand-in for systemctl: the real units are never touched.

Usage: python3 -B test_uninstall.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from harness import FAILED, PASSED, SRC, check

UNITS = ("lonemind-net.service", "lonemind-net-backup.service", "lonemind-net-backup.timer",
         "lonemind-net-remote.service")


def main():
    tmp = Path(tempfile.mkdtemp(prefix="lmt-", dir="/tmp"))
    try:
        home, calls, tools = tmp / "home", tmp / "calls.log", tmp / "bin"
        units, base = home / ".config/systemd/user", home / ".local/share/lonemind-net"
        for folder in (units, base / "app", base / "data", home / ".config/lonemind-net", tools):
            folder.mkdir(parents=True)
        for name in UNITS:
            (units / name).write_text("[Service]\n[Install]\nWantedBy=default.target\n")
        (units / "other.service").write_text("[Service]\n")
        (base / "data" / "net.sqlite").write_text("kept")
        stub = tools / "systemctl"
        stub.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n')
        stub.chmod(0o700)
        env = dict(os.environ, HOME=str(home), PATH=f"{tools}:{os.environ['PATH']}", PYTHONDONTWRITEBYTECODE="1")
        check("the stand-in is the systemctl this run finds", shutil.which("systemctl", path=env["PATH"]) == str(stub))
        done = subprocess.run([sys.executable, "-B", str(SRC / "uninstall.py")], env=env, capture_output=True,
                              text=True, timeout=60)
        asked = calls.read_text().splitlines()
        check("rollback ran", done.returncode == 0, done.stdout.strip() or done.stderr[-200:])
        check("rollback stops and disables Remote's link with the service and timer",
              all(f"--user stop {n}" in asked and f"--user disable {n}" in asked for n in UNITS), len(asked))
        check("rollback removes all four unit files and no other",
              sorted(p.name for p in units.iterdir()) == ["other.service"])
        check("code and settings are removed, the database stays", not (base / "app").exists()
              and not (home / ".config/lonemind-net").exists() and (base / "data" / "net.sqlite").exists())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
    print(f"passed {len(PASSED)}, failed {len(FAILED)}")
    sys.exit(1 if FAILED else 0)
