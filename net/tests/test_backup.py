"""Bars 6 and 7: backups with checksums, the plain-text export, the stale alarm, and both kinds of restore.

Usage: python3 -B test_backup.py 6 7
"""
import json
import os
import shutil
import signal
import sys
import time
from datetime import timedelta

from harness import FAILED, PASSED, Env, check, sha

import backup
import store as st


def notes(env, wanted=None):
    """The notes posted so far; with wanted, waits for that one, which the service posts after it serves again."""
    for _ in range(100):
        sent = env.notes.read_text().splitlines() if env.notes.exists() else []
        if wanted is None or wanted in sent:
            break
        time.sleep(0.1)
    return sent


def bar6():
    env = Env(stale_hours=0.001).start()  # 3.6 seconds, so staleness can be watched
    try:
        env.save("test/bar6/a", "alpha one")
        done = env.cli("backup", "--timer")
        reply = json.loads(done.stdout)
        name = reply["file"]
        side = (env.root / (name + ".sha256")).read_text().split()[0]
        check("the timer's command writes a backup", done.returncode == 0 and (env.root / name).is_file(), name)
        check("checksum matches after the copy", sha(env.root / name) == side == reply["sha256"], side[:16])
        export = next((env.root / "export").glob("net-export-*.txt"))
        text = export.read_text(encoding="utf8")  # plain read: no service, no database library
        check("the plain-text export opens without the service", "test/bar6/a" in text and "alpha one" in text,
              export.name)
        check("health is clean after a backup", env.call("health")["backup_stale"] is False)

        # Negative: the backup volume is not reachable when a backup is due
        marker = env.root / backup.MARKER
        marker.unlink()  # what an unmounted drive looks like: the folder has no marker
        before = sorted(p.name for p in env.root.rglob("*"))
        done = env.cli("backup", "--timer")
        failed = json.loads(done.stdout)
        check("Negative: unreachable backup folder fails the run and writes nothing there",
              done.returncode == 1 and failed["detail"] == "backup folder not reachable"
              and sorted(p.name for p in env.root.rglob("*")) == before, f"exit {done.returncode}, {failed['detail']}")
        check("saving goes on while it is unreachable", env.save("test/bar6/b", "beta")["result"] == "saved")
        time.sleep(5)
        health = env.call("health")
        check("Negative: the stale backup shows in the health check",
              health["backup_stale"] is True and health["backup_folder_reachable"] is False
              and health["backup_failures"] == 1,
              {k: health[k] for k in ("backup_stale", "backup_folder_reachable", "backup_failures")})
        check("every reply says backup stale", env.save("test/bar6/c", "gamma").get("warning") == "backup stale")
        time.sleep(3)
        check("Negative: one note for the outage, not one per check",
              notes(env) == ["TEST LoneMind Net backup stale"], notes(env))
        marker.touch()
        os.chmod(env.root, 0o500)  # reachable, but the write itself fails
        failed = env.call("backup")
        check("Negative: a write error on the backup folder is reported", failed["result"] == "backup-failed",
              failed["detail"])
        os.chmod(env.root, 0o700)
        env.cfg["stale_hours"] = 3
        env.stop()
        env.save_config()
        env.start()
        ok = env.call("backup")
        health = env.call("health")
        check("the next run after it returns succeeds and clears the alarm",
              ok["ok"] and health["backup_failures"] == 0 and not health["backup_stale"], ok["result"])
    finally:
        os.chmod(env.root, 0o700)
        env.close()

    env = Env(stale_hours=0.001, notify=["/bin/false"]).start()
    try:
        (env.root / backup.MARKER).unlink()
        time.sleep(6)
        state = json.loads((env.data / "state" / "backup.json").read_text()) if (
            env.data / "state" / "backup.json").exists() else {}
        check("Negative: a failed post is not marked as sent, so it is tried again", not state.get("noted"), state)
        (env.data / "state" / "x").write_text("")
        env.stop()
        env.cfg["notify"] = [sys.executable, "-c",
                             f"import sys; open({str(env.notes)!r},'a').write(sys.argv[1]+chr(10))"]
        env.save_config()
        env.start()
        time.sleep(3)
        check("the note goes out once the post route works", notes(env) == ["TEST LoneMind Net backup stale"], notes(env))
        env.stop()
        done = env.cli("backup", "--timer")
        check("with the service down the timer's command still says so",
              done.returncode == 2 and "not-reachable" in done.stdout, done.returncode)
    finally:
        env.close()
    retention()


def retention():
    env = Env()
    try:
        now = st.utcnow()
        made = []
        for hours in list(range(0, 60)) + [24 * d + 5 for d in range(3, 40)]:
            for extra in (0, 1):
                when = now - timedelta(hours=hours, minutes=extra)
                name = f"net-{when.strftime(backup.FILE_STAMP)}-0123abcd-1.sqlite"
                (env.root / name).write_text("x")
                (env.root / (name + ".sha256")).write_text("x")
                made.append(name)
        backup.thin(env.root)
        left = backup.backups(env.root)
        ages = [(now - st.datetime.strptime(p.name[4:26], backup.FILE_STAMP).replace(tzinfo=now.tzinfo))
                for p in left]
        hourly = {p.name[4:15] for p, a in zip(left, ages) if a <= timedelta(hours=48)}
        check("retention keeps each hour for 48 h and each day for 30 days",
              len(hourly) >= 48 and max(ages) <= timedelta(days=30) and len({p.name[4:12] for p in left}) >= 30,
              f"{len(made)} made, {len(left)} kept, oldest {max(ages).days} days")
    finally:
        env.close()


def smash(path):
    """Overwrite the header and a stretch in the middle of a database file."""
    size = path.stat().st_size
    with open(path, "r+b") as handle:
        handle.write(os.urandom(200))
        handle.seek(size // 2)
        handle.write(os.urandom(4096))


def bar7():
    env = Env().start()
    try:
        env.save("test/bar7/a", "kept value")
        first = env.call("backup")
        env.save("test/bar7/b", "after the backup")
        env.save("test/bar7/c", "also after")

        # started by a person
        live_seq = env.call("health")["change_number"]
        done = env.cli("restore")
        report = json.loads(done.stdout)
        check("a restore started by a person works", done.returncode == 0 and report["restored"]
              and report["backup"] == first["file"], report["backup"])
        check("it reports the gap in change numbers",
              (report["gap"], report["recorded_change_number"], report["backup_change_number"])
              == (live_seq - first["change_number"], live_seq, first["change_number"]),
              f"backup {report['backup_change_number']}, recorded {report['recorded_change_number']}, gap {report['gap']}")
        kept = st.Path(report["kept_replaced_file"])
        check("the replaced file is kept", (kept / "net.sqlite").is_file(), kept.name)
        after = env.call("changes", since=0)
        check("change numbers go on past the gap and the generation is new",
              env.save("test/bar7/d", "next")["seq"] > live_seq and after["epoch"] != first.get("epoch"))

        # started by the service: damaged while stopped
        newest = env.call("backup")
        env.save("test/bar7/e", "lost in the damage")
        env.stop()
        live = env.data / "net.sqlite"
        smash(live)
        damaged_sha = sha(live)
        env.start()
        health = env.call("health")
        report = health["last_restore"]
        check("the service restores by itself at start after damage",
              report["reason"] == "self-damaged" and report["restored"] and report["backup"] == newest["file"],
              report["reason"])
        check("it reports the gap", report["gap"] == 1, f"gap {report['gap']}")
        kept = st.Path(report["kept_replaced_file"]) / "net.sqlite"
        check("the damaged file is kept unchanged", kept.is_file() and sha(kept) == damaged_sha, kept.parent.name)
        check("it posts a note", "TEST LoneMind Net restored itself" in notes(env, "TEST LoneMind Net restored itself"), notes(env))
        check("it takes saves again", env.save("test/bar7/f", "after self restore")["result"] == "saved")

        # started by the service: damaged while running, found by the hourly backup
        env.call("backup")
        time.sleep(0.2)
        smash(live)
        reply = env.call("backup")
        health = env.call("health")
        check("damage under a running service is found by the hourly backup run and restored",
              reply["ok"] and health["last_restore"]["reason"] == "self-damaged" and health["pid"] == env.proc.pid,
              f"{reply['result']}, {health['last_restore']['reason']}, gap {health['last_restore']['gap']}")
        check("values are there after it", env.call("read", key="test/bar7/a")["entry"]["value"] == "kept value")

        # Negative: the newest backup is itself damaged
        env.save("test/bar7/g", "g")
        good = env.call("backup")
        env.save("test/bar7/h", "h")
        bad = env.call("backup")
        smash(env.root / bad["file"])  # checksum no longer matches
        report = env.call("restore")
        check("Negative: a newest backup with a wrong checksum is skipped for the one before",
              report["restored"] and report["backup"] == good["file"]
              and report["skipped"] == [{"file": bad["file"], "why": "checksum does not match"}],
              report["skipped"])
        (env.root / bad["file"]).unlink()
        (env.root / (bad["file"] + ".sha256")).unlink()
        second = env.call("backup")
        worse = env.call("backup")
        smash(env.root / worse["file"])
        (env.root / (worse["file"] + ".sha256")).write_text(f"{sha(env.root / worse['file'])}  {worse['file']}\n")
        env.stop()
        smash(live)
        env.start()
        report = env.call("health")["last_restore"]
        check("Negative: damage that still matches its checksum is caught by the database check and skipped",
              report["restored"] and report["backup"] == second["file"]
              and [s["file"] for s in report["skipped"]] == [worse["file"]],
              (report["restored"], report.get("backup"), worse["file"], report["skipped"]))

        # Negative: every backup damaged
        for path in backup.backups(env.root):
            smash(path)
        env.stop()
        smash(live)
        damaged_sha = sha(live)
        env.start()
        health = env.call("health")
        reply = env.save("test/bar7/i", "x")
        check("Negative: with no usable backup writes are held, the damaged file stays, a note goes out",
              health["ok"] is False and reply["result"] == "store-held" and sha(live) == damaged_sha
              and "TEST LoneMind Net store held" in notes(env, "TEST LoneMind Net store held"), f"{reply['result']}: {health['held']}")

        # offline restore of a named file, service stopped
        env.stop()
        for path in backup.backups(env.root):
            path.unlink()
        done = env.cli("restore")
        check("the client cannot restore while the service is down",
              done.returncode == 2 and json.loads(done.stdout)["result"] == "not-reachable", done.returncode)
        live.unlink()
        env.start()
        env.save("test/bar7/j", "offline")
        named = env.call("backup")
        env.save("test/bar7/k", "after the named one")
        env.stop()
        done = env.offline_restore(named["file"])
        report = json.loads(done.stdout)
        env.start()
        check("the offline restore of a named file works with the service stopped",
              done.returncode == 0 and report["backup"] == named["file"] and report["gap"] == 1
              and env.call("read", key="test/bar7/j")["result"] == "found"
              and env.call("read", key="test/bar7/k")["result"] == "none", (report["backup"], report["gap"]))
    finally:
        env.close()


if __name__ == "__main__":
    for number in sys.argv[1:] or "67":
        print(f"--- bar {number}")
        {"6": bar6, "7": bar7}[number]()
    print(f"passed {len(PASSED)}, failed {len(FAILED)}")
    sys.exit(1 if FAILED else 0)
