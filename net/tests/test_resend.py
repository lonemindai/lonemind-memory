"""The resend rules of README.md, through the lmnet command and the socket.

Usage: python3 -B test_resend.py
"""
import json
import subprocess
import sys
import uuid

from harness import FAILED, PASSED, SRC, Env, check


def guide_finds_lost(env, kept_folder):
    """Run the "Find the lost saves" lines exactly as README.md prints them."""
    part = (SRC / "README.md").read_text().split("### Find the lost saves")[1]
    code = part.split("<<'EOF'\n")[1].split("\nEOF\n")[0]
    done = subprocess.run([sys.executable, "-B", "-", f"{kept_folder}/net.sqlite", str(env.data / "net.sqlite")],
                          input=code, capture_output=True, text=True, timeout=60, check=True)
    return [json.loads(line) for line in done.stdout.splitlines()]


def main():
    env = Env()
    env.start()
    try:
        key, other, note = "test/resend/a", "test/resend/b", "test/resend/note.md"
        base = env.save(key, "one", source="s")
        kept = env.save(other, "one", source="s")
        env.call("backup")
        lost1 = env.save(key, "two", source="s", replaces=base["op"])
        lost2 = env.save(key, "three", source="s", replaces=lost1["op"])
        check("rules 2: with no restore recorded a resend is refused",
              env.save(key, "three", source="s", op=uuid.uuid4().hex,
                       first_saved=lost2["recorded_at"])["result"] == "refused-not-a-resend")
        report = env.call("restore")
        check("the restore loses the two later saves and reports the gap",
              report["restored"] and report["gap"] == 2 and env.call("read", key=key)["entry"]["value"] == "one",
              report["gap"])
        lost = guide_finds_lost(env, report["kept_replaced_file"])
        check("the guide's own lines list the lost saves with their id and time",
              [(e["op"], e["recorded_at"], e["value"]) for e in lost]
              == [(lost1["op"], lost1["recorded_at"], "two"), (lost2["op"], lost2["recorded_at"], "three")], len(lost))
        after = env.save(key, "written after the restore", "ochre", source="s", replaces=base["op"])
        done = env.cli("save", key, "two", "--source", "s", "--op", lost1["op"],
                       "--first-saved", lost1["recorded_at"])
        check("rules 1 and 6: a resend through lmnet replaces what a seat saved after the restore",
              json.loads(done.stdout)["result"] == "saved" and env.call("read", key=key)["entry"]["value"] == "two",
              done.stdout[:60].replace("\n", " "))
        second = env.save(key, "three", source="s", op=lost2["op"], first_saved=lost2["recorded_at"])
        check("rule 5: a later resend applies over an earlier one", second["result"] == "saved")
        older = env.save(key, "two again", source="s", op=uuid.uuid4().hex, first_saved=lost1["recorded_at"])
        check("rules 5 and 7: an older resend is refused and shows the current value",
              older["result"] == "refused-older" and older["current"]["value"] == "three", older["result"])
        check("the same resend twice is stored once",
              env.save(key, "three", source="s", op=lost2["op"],
                       first_saved=lost2["recorded_at"])["result"] == "already-saved")
        late = env.save(other, "claims a time after the restore", source="s", first_saved=report["at"])
        check("rule 2: a first-saved time not before the restore is refused",
              late["result"] == "refused-not-a-resend", late["result"])
        ruling = env.save("test/resend/ruled", "r", source="no number", kind="ruling",
                          first_saved=kept["recorded_at"])
        check("rule 8: the ruling rule applies to a resend", ruling["result"] == "refused-ruling", ruling["result"])
        owned = env.call("save-doc", name=note, body="mine", source="s", op=uuid.uuid4().hex)
        stranger = env.call("save-doc", seat="ochre", name=note, body="theirs", source="s", op=uuid.uuid4().hex,
                            first_saved=kept["recorded_at"])
        check("rule 9: only the owning seat resends a note",
              owned["result"] == "saved" and stranger["result"] == "refused-not-owner", stranger["result"])
        check("rule 13: test mode applies", env.save("fleet/resend/x", "v", source="s",
              first_saved=kept["recorded_at"])["result"] == "refused-test-mode")
        check("the value saved after the restore is kept in history", after["ok"] and env.call("read", key=key)
              ["entry"]["value"] == "three")
        # rule 3: the window closes 7 days after the restore
        env.stop()
        import sqlite3
        db = sqlite3.connect(env.data / "net.sqlite")
        db.execute("UPDATE meta SET value='2000-01-01T00:00:00.000000Z' WHERE name='restored_at'")
        db.commit()
        db.close()
        env.start()
        shut = env.save(other, "too late", source="s", first_saved="1999-12-31T00:00:00Z", observed="1999-12-31")
        check("rule 3: a resend after the window is refused", shut["result"] == "refused-not-a-resend", shut["result"])
    finally:
        env.close()


if __name__ == "__main__":
    main()
    print(f"passed {len(PASSED)}, failed {len(FAILED)}")
    sys.exit(1 if FAILED else 0)
