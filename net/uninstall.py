#!/usr/bin/env python3
"""Roll back LoneMind Net: remove the service, units, timer, command, code and config.

The database (~/.local/share/lonemind-net/data) and the backups on the backup volume are kept, so reinstalling can reuse it.
--purge-data also deletes the database folder. Backups on the backup volume are never deleted here.
"""
import shutil
import subprocess
import sys
from pathlib import Path

HOME = Path.home()
BASE = HOME / ".local/share/lonemind-net"
UNITS = HOME / ".config/systemd/user"
UNIT_NAMES = ("lonemind-net-remote.service",  # Remote's link (README.md, optional link); stopped first
              "lonemind-net-backup.timer", "lonemind-net-backup.service", "lonemind-net.service")


def systemctl(*words, quiet=False):
    subprocess.run(["systemctl", "--user", *words], check=False, stderr=subprocess.DEVNULL if quiet else None)


def main():
    for name in UNIT_NAMES:
        unit = UNITS / name
        if unit.exists():
            systemctl("stop", name)
            if "[Install]" in unit.read_text():
                systemctl("disable", name)
            unit.unlink()
    systemctl("daemon-reload")
    systemctl("reset-failed", *UNIT_NAMES, quiet=True)  # says "not loaded" when nothing had failed
    command = HOME / ".local/bin/lmnet"
    if command.is_symlink():
        command.unlink()
    shutil.rmtree(BASE / "app", ignore_errors=True)
    shutil.rmtree(HOME / ".config/lonemind-net", ignore_errors=True)
    if "--purge-data" in sys.argv[1:]:
        shutil.rmtree(BASE, ignore_errors=True)
    print("removed; data kept at", BASE / "data" if (BASE / "data").exists() else "(none)")


if __name__ == "__main__":
    main()
