"""Bars 1-5: socket calls, the write rule, test mode, the secret check and the off switch.

Usage: python3 -B test_rules.py 1 2 3 4 5   (any of them)
"""
import json
import multiprocessing
import shutil
import signal
import sys
import threading
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

from harness import FAILED, PASSED, SRC, Env, check, files_holding
import backup
import lmnetd
from scrub import scrub


def bar1():
    env = Env().start()
    try:
        saved = env.save("test/bar1/colour", "the gantry is painted teal")
        check("save over the socket", saved["result"] == "saved", saved["result"])
        read = env.call("read", "ochre", key="test/bar1/colour")["entry"]
        check("read over the socket", (read["value"], read["seat"]) == ("the gantry is painted teal", "amber"),
              f"{read['value']!r} by {read['seat']}")
        hits = env.call("search", query="gantry teal")["hits"]
        check("search over the socket", [h["name"] for h in hits] == ["test/bar1/colour"], [h["name"] for h in hits])
        first = env.call("changes", since=0)
        env.save("test/bar1/size", "450 mm")
        later = env.call("changes", since=first["seq"], epoch=first["epoch"])
        check("what changed since", [i["name"] for i in later["items"]] == ["test/bar1/size"],
              f"since {first['seq']}: {[i['name'] for i in later['items']]}")
        mode = lambda p: oct(Path(p).stat().st_mode & 0o777)
        check("socket 0600 in a 0700 folder", (mode(env.socket), mode(Path(env.socket).parent)) == ("0o600", "0o700"),
              f"{mode(env.socket)} in {mode(Path(env.socket).parent)}")
        for seat in ("partner", "astra", "opus", "nobody-seat"):
            check(f"socket refuses the name {seat}", env.call("list", seat)["result"] == "refused-unknown-seat")
    finally:
        env.close()


def racer(socket_path, gate, out, base, text):
    import lmnet
    gate.wait()
    reply = lmnet.send(socket_path, {"call": "save", "seat": "amber", "key": "test/bar2/race", "value": text,
                                     "source": "race", "op": uuid.uuid4().hex, "replaces": base})
    out.put((text, reply["result"]))


def bar2():
    env = Env().start()
    try:
        first = env.save("test/bar2/key", "one", source="test run", observed="2026-01-02")
        check("a new key saves", first["result"] == "saved")
        second = env.save("test/bar2/key", "two", "ochre", source="ochre file", replaces=first["op"])
        check("replacing the version read saves", second["result"] == "saved")
        stale = env.save("test/bar2/key", "three", "indigo", replaces=first["op"])
        current = stale.get("current") or {}
        check("a save on an old version is refused", stale["result"] == "refused-stale", stale["result"])
        check("the refusal shows value, seat, source and date",
              (current.get("value"), current.get("seat"), current.get("source")) == ("two", "ochre", "ochre file")
              and current.get("date") == second["recorded_at"][:10],
              {k: current.get(k) for k in ("value", "seat", "source", "date")})
        before = env.count("SELECT COUNT(*) FROM versions")
        op = uuid.uuid4().hex
        one = env.save("test/bar2/once", "same", op=op)
        two = env.save("test/bar2/once", "same", op=op)
        check("the same write twice is stored once",
              (one["result"], two["result"], env.count("SELECT COUNT(*) FROM versions") - before)
              == ("saved", "already-saved", 1), f"{one['result']}, {two['result']}, 1 row added")
        check("a reused op id with other text is refused",
              env.save("test/bar2/once", "other", op=op)["result"] == "refused-op-reused")
        for label, source in (("no source", ""), ("blank source", "   ")):
            reply = env.save("test/bar2/nosrc", "x", source=source)
            check(f"{label} is refused", reply["result"] == "refused-no-source", reply["result"])
        ahead = (date.today() + timedelta(days=3)).isoformat()
        reply = env.save("test/bar2/future", "x", observed=ahead)
        check("a future date is refused", reply["result"] == "refused-future-date", f"{ahead}: {reply['result']}")
        reply = env.save("test/bar2/ruling", "do x", kind="ruling", source="chat")
        check("a ruling without a register number is refused", reply["result"] == "refused-ruling", reply["result"])
        ruling = env.save("test/bar2/ruling", "do x", kind="ruling", source="partner, register 9001")
        check("a ruling with a register number saves", ruling["result"] == "saved")
        for label, more in (("replace", {"value": "do y"}), ("withdraw", {"value": "do x", "withdrawn": True})):
            reply = env.save("test/bar2/ruling", more.pop("value"), replaces=ruling["op"], source="chat", **more)
            check(f"{label} a ruling without a register number is refused", reply["result"] == "refused-ruling")
        gone = env.call("save", key="test/bar2/once", withdrawn=True, replaces=one["op"], source="no longer true",
                        op=uuid.uuid4().hex)
        entry = env.call("read", key="test/bar2/once")["entry"]
        check("'no longer true' keeps the text and leaves search",
              gone["result"] == "saved" and entry["status"] == "no-longer-true"
              and not env.call("search", query="same")["hits"], entry["status"])
        old = env.save("test/bar2/old", "seen long ago", kind="state", observed="2026-01-02")
        check("past its check date a state reads UNKNOWN",
              env.call("read", key="test/bar2/old")["entry"]["status"] == "UNKNOWN" and old["ok"])
        doc = env.call("save-doc", name="test/amber/sample.md", body="note one\n", source="test file",
                       op=uuid.uuid4().hex)
        other = env.call("save-doc", "ochre", name="test/amber/sample.md", body="not mine\n", source="f",
                         replaces=doc["op"], op=uuid.uuid4().hex)
        check("only the owner seat adds a document version",
              (doc["result"], other["result"]) == ("saved", "refused-not-owner"), other["result"])

        # Negative: two writers replace the same version at the same moment
        base = env.save("test/bar2/race", "base")["op"]
        rounds, tally, last = 40, {}, None
        ctx = multiprocessing.get_context("fork")
        for number in range(rounds):
            gate, out = ctx.Barrier(2), ctx.Queue()
            pair = [ctx.Process(target=racer, args=(env.socket, gate, out, base, f"{side}{number}")) for side in "ab"]
            for p in pair:
                p.start()
            results = dict(out.get(timeout=30) for _ in pair)
            for p in pair:
                p.join()
            key = tuple(sorted(results.values()))
            tally[key] = tally.get(key, 0) + 1
            entry = env.call("read", key="test/bar2/race")["entry"]
            winner = next((text for text, result in results.items() if result == "saved"), None)
            last = entry["value"] == winner
            base = entry["op"]
            if not last:
                break
        check(f"Negative: {rounds} simultaneous pairs, each one saved and one refused-stale",
              tally == {("refused-stale", "saved"): rounds} and last, tally)
        check("one version added per pair",
              env.count("SELECT COUNT(*) FROM versions WHERE key='test/bar2/race'") == rounds + 1,
              env.count("SELECT COUNT(*) FROM versions WHERE key='test/bar2/race'"))
    finally:
        env.close()
    kills()


def kills():
    # Negative: the service is killed in the middle of a save
    for where, label, committed in (("INSERT INTO versions", "before the version row", False),
                                    ("INSERT INTO changes", "between the version row and the change number", False),
                                    ("COMMIT", "just before the commit", False),
                                    ("INSERT INTO calls", "after the commit, before the reply", True)):
        env = Env()
        arm, hit = env.tmp / "arm", env.tmp / "hit"
        try:
            env.start(SRC / "tests" / "pause_daemon.py",
                      {"PAUSE_AT": where, "PAUSE_ARM": str(arm), "PAUSE_HIT": str(hit)})
            env.save("test/bar2/kill", "before")
            base = env.call("read", key="test/bar2/kill")["entry"]["op"]
            op, outcome = uuid.uuid4().hex, []

            def attempt():
                try:
                    outcome.append(env.save("test/bar2/kill", "after", replaces=base, op=op)["result"])
                except (OSError, ValueError) as error:
                    outcome.append(type(error).__name__)

            arm.touch()
            thread = threading.Thread(target=attempt)
            thread.start()
            for _ in range(200):
                if hit.exists():
                    break
                time.sleep(0.05)
            landed = hit.read_text() if hit.exists() else None
            env.stop(signal.SIGKILL)
            thread.join(30)
            arm.unlink()
            env.start()
            rows = env.count("SELECT COUNT(*) FROM versions WHERE key='test/bar2/kill'")
            value = env.call("read", key="test/bar2/kill")["entry"]["value"]
            again = env.save("test/bar2/kill", "after", replaces=base, op=op)["result"]
            final = env.count("SELECT COUNT(*) FROM versions WHERE key='test/bar2/kill'")
            want = (2, "after", "already-saved", 2) if committed else (1, "before", "saved", 2)
            check(f"Negative: SIGKILL {label}: all or nothing, the resend ends at one copy",
                  landed == where and (rows, value, again, final) == want,
                  f"kill landed at {landed!r}; writer saw {outcome}; rows {rows}, value {value!r}; resend {again}; "
                  f"rows {final}")
        finally:
            env.close()


def bar3():
    env = Env().start()
    try:
        for key in ("fleet/amber/note", "tests/a/b", "partner/ruling/one"):
            reply = env.save(key, "x")
            check(f"test mode refuses the key {key}", reply["result"] == "refused-test-mode", reply["result"])
        reply = env.call("save-doc", name="seat/amber/sample.md", body="x", source="f", op=uuid.uuid4().hex)
        check("test mode refuses a document outside test/", reply["result"] == "refused-test-mode", reply["result"])
        reply = env.call("erase", item="fleet/amber/note", source="register 1")
        check("test mode refuses erase outside test/", reply["result"] == "refused-test-mode")
        check("nothing was stored", env.count("SELECT COUNT(*) FROM versions") == 0
              and env.count("SELECT COUNT(*) FROM documents") == 0)
    finally:
        env.close()


# Every sample is made up and built from parts, so this file holds no whole secret shape.
def samples():
    j = "".join
    return {
        "password (labelled)": ("password: " + j(["Tq7", "fakePW", "x91z"]), "Tq7fakePWx91z"),
        "password (label glued to letters)": ("PGPASSWORD=" + j(["Gl2", "fakeGLUEpw"]), "Gl2fakeGLUEpw"),
        "password (camel-case label)": ("dbPassword: " + j(["Cm3", "fakeCAMELpw"]), "Cm3fakeCAMELpw"),
        "password (in a URL)": ("postgres://svc:" + j(["Zz9", "fakeURLpw"]) + "@db.test/x", "Zz9fakeURLpw"),
        "password (in a sentence)": ("the password is " + j(["Hn4!", "fakeSay"]), "Hn4!fakeSay"),
        "key (sk- form)": ("use sk-" + j(["proj-", "FAKE0123456789abcdefFAKE"]) + " here", "FAKE0123456789abcdefFAKE"),
        "key (AWS id)": ("AK" + "IA" + "FAKEFAKEFAKE1234", "FAKEFAKEFAKE1234"),
        "token (GitHub)": ("gh" + "p_" + "FAKE" * 9, "FAKE" * 9),
        "token (bearer header)": ("Authorization: Bearer " + j(["fake.", "tok3n-", "abcdef123456"]), "abcdef123456"),
        "token (JWT)": ("ey" + "JfakeHEAD1.ey" + "JfakeBODY22.fakeSIGN333", "fakeSIGN333"),
        "cookie (header)": ("Set-Cookie: sid=" + j(["fakecookie", "9f8e7d"]) + "; Path=/", "fakecookie9f8e7d"),
        "cookie (header inside a command)": ("curl -H 'Cookie: theme=dark; sid=" + j(["fakemid", "4b3a2c"]) + "' x",
                                             "fakemid4b3a2c"),
        "recovery code (one line)": ("recovery code: " + j(["ab12-", "fk34-cd56"]), "fk34-cd56"),
        "recovery codes (list)": ("Backup codes:\n1. 4821 9377\n2. 5530 1842\n", "4821 9377"),
        "recovery codes (words before the colon)": ("Backup codes for GitHub:\n1. 6193 2058\n", "6193 2058"),
        "recovery codes (blank lines)": ("Recovery codes:\n\n7Hk2 9Qm4\n\n3Zp8 1Wd6\n", "3Zp8 1Wd6"),
        "password (words before the colon)": ("password for admin: " + j(["Fr5", "fakeFORpw"]), "Fr5fakeFORpw"),
        "password (words before is)": ("the password for the router is " + j(["Rt6!", "fakeSay"]), "Rt6!fakeSay"),
        "password (command flag)": ("mysql --password " + j(["Fl8!", "fakeFLAG"]), "Fl8!fakeFLAG"),
        "key (name in brackets)": ("API key (prod) = " + j(["Pk7", "fakePRODkey"]), "Pk7fakePRODkey"),
        "password (label in bold)": ("**Password**: " + j(["Md8", "fakeBOLDpw"]), "Md8fakeBOLDpw"),
        "password (longer environment name)": ("DB_PASSWORD_PROD=" + j(["Ev9", "fakeENVpw"]), "Ev9fakeENVpw"),
        "key (longer environment name)": ("SECRET_KEY_BASE=" + j(["9f8e", "fakeBASE77aa"]), "fakeBASE77aa"),
        "bank number (IBAN in lower case)": ("iban gb82 west 1234 5698 7654 32 then", "5698 7654 32"),
        "card number (Maestro range)": ("card 6759 6498 2643 8453", "6498 2643"),
        "ID number (SSN number label)": ("SSN number: 219099999", "219099999"),
        "ID number (passport # label)": ("Passport #: X87654321", "X87654321"),
        "bank number (is, then colon)": ("account number is: 000987654321", "000987654321"),
        "password (quoted passphrase after is)": ('the password is "' + j(["Qa1 fake ", "horse stple"]) + '"', "horse stple"),
        "password (quoted passphrase after a flag)": ('tool --password "' + j(["Qb2 fake ", "river lamp"]) + '" x', "river lamp"),
        "password (quoted passphrase, environment name)": ("DB_PASSWORD_PROD='" + j(["Qc3 fake ", "stone door"]) + "'", "stone door"),
        "password (in a URL, with an @ inside)": ("redis://u:" + j(["Qd4@", "fakeATpw"]) + "@db.test/0", "fakeATpw"),
        "card number": ("card 4111 1111 1111 1111 exp 01/30", "4111 1111 1111 1111"),
        "card number (date right after)": ("card 4111 1111 1111 1111 01/30", "4111 1111 1111 1111"),
        "card number (code right after)": ("4111111111111111 123", "4111111111111111"),
        "card number (15 digits, count after)": ("amex 3782 822463 10005 1234", "3782 822463 10005"),
        "bank number (IBAN)": ("IBAN GB82 WEST 1234 5698 7654 32", "5698 7654 32"),
        "bank number (account)": ("account number: 000123456789", "000123456789"),
        "ID number (SSN shape)": ("SSN 219-09-9999", "219-09-9999"),
        "ID number (SSN with spaces)": ("SSN: 219 09 9999", "219 09 9999"),
        "ID number (SSN with dots)": ("his number 219.09.9999", "219.09.9999"),
        "ID number (passport)": ("passport number: X12345678", "X12345678"),
    }


def bar4():
    env = Env().start()
    try:
        needles, blanked = [], 0
        for number, (label, (text, secret)) in enumerate(samples().items()):
            needles.append(secret)
            reply = env.save(f"test/bar4/s{number}", f"note {text} end")  # raw socket: the service check alone
            value = env.call("read", key=f"test/bar4/s{number}")["entry"]["value"]
            good = reply["result"] == "saved" and "blanked" in reply.get("notice", "") and secret not in value
            blanked += good
            check(f"service blanks {label} and tells the writer", good, reply.get("notice", "no notice"))
        extra = "password: " + "".join(["Src9", "fakeSOURCE"])
        needles.append("Src9fakeSOURCE")
        reply = env.save("test/bar4/source", "clean", source=extra)
        check("a secret in the source is blanked", "password" in reply.get("notice", ""))
        needles.append("Doc7fakeBODY")
        reply = env.call("save-doc", name="test/bar4/sample.md", body="pwd=" + "Doc7" + "fakeBODY\n", source="f",
                         op=uuid.uuid4().hex)
        check("a secret in a document is blanked", "password" in reply.get("notice", ""))
        needles.append("Cli5fakeSTDIN")
        done = env.cli("save", "test/bar4/cli", "-", "--source", "cli", text="password: " + "Cli5" + "fakeSTDIN")
        check("the client blanks before sending and says so", "blanked before sending" in done.stderr
              and done.returncode == 0, done.stderr.strip())
        done = env.cli("save", "test/bar4/cli-source", "clean", "--source", "password: " + "Cls3" + "fakeSOURCE")
        needles.append("Cls3fakeSOURCE")
        check("the client says so when only the source held a secret", "blanked before sending: password" in done.stderr
              and done.returncode == 0, done.stderr.strip())
        for label, text, secret in (
                ("a labelled line", "secret key: AK" + "IA" + "FAKEFAKEFAKE1234 " + "Sec2fakeSECOND", "Sec2fakeSECOND"),
                ("a cookie line", "Cookie: a=ey" + "JfakeHEAD1.ey" + "JfakeBODY22.fakeSIGN333; sid=Ck2fakeSECOND",
                 "Ck2fakeSECOND")):
            needles.append(secret)
            name = "test/bar4/two-" + label.split()[1]
            env.save(name, text)
            value = env.call("read", key=name)["entry"]["value"]
            check(f"Negative: a second secret after a blanked one on {label} is blanked too", secret not in value, value)
        reply = env.save("test/bar4/sk-" + "fake0123456789abcdefgh", "x")
        check("a secret used as a key is refused", reply["result"] == "refused-secret-in-key", reply["result"])
        env.call("search", query=needles[0])
        env.call("off")
        env.call("on")
        check("backup taken", env.call("backup")["ok"])
        env.stop()
        found, looked = files_holding(needles, env.data, env.root, env.log, env.notes if env.notes.exists() else env.log)
        check(f"no planted value in database, side files, log, backup or export ({looked} files read)", not found, found)
        print(f"planted {len(samples())} samples through the service, blanked {blanked}")
    finally:
        env.close()

    misses = {
        "a password with no label": "hunter2fakeValue99",
        "a random key of an unknown vendor, unlabelled": "Zk3" + "q9LmN0pQrStUvWxYz12",
        "a password described in words": "my password rhymes with the dog's name Biscuit7",
        "a secret split across two lines": "password:\nTq7fakeSplit99",
        "a recovery phrase of plain words, unlabelled": "apple river stone lamp orbit velvet cactus",
        "a password said with 'is' and only letters": "the password is correcthorsebattery",
        "a token base64-wrapped a second time": "c2stZmFrZWZha2VmYWtlZmFrZWZha2U=",
        "a card number written with dots": "4111.1111.1111.1111",
        "a bare bank account number with no label": "000123456789",
        "a secret under a label in another language": "contraseña: Tq7fakeES99",
        "a card number run together with more digits, no space": "4" + "1" * 16 + "23",
        "a cookie given to a command with no header name": "curl -b 'sid=fakebare7c6d5e' x",
        "a short label (pw, pwd, pin) glued to other letters": "dbpw=Sh4fakeSHORT",
        "other words between a label and its value": "password the admin uses: Ow5fakeWORDS",
        "recovery codes under a heading with no colon": "backup codes for GitHub\n8842 1075",
        "only letters after a command flag": "app --password " + "inventedword",
        "a token that is only letters": "token: qwhzkvnrtplmxcbd",
        "a label and value in a table": "| password | Tb3fakeTABLE |",
        "a lower-case label with more after it": "client_secret_prod: Lc6fakeLOWER",
        "recovery codes under a heading with no digit": "Recovery codes:\nfakeq-codez",
        "recovery codes with commas": "Recovery codes:\nab1de-fk2j3, kl3no-fk4st",
        "recovery codes in backticks": "Recovery codes:\n`ab1de-fk2j3`",
        "an IBAN with dashes": "IBAN GB82-WEST-1234-5698-7654-32",
        "a card number with double spaces": "card 4111  1111  1111  1111",
        "a card number broken over lines": "card 4111 1111\n1111 1111",
        "a URL password with a slash in it": "https://u:fake/Pw9x@" + "host.test/y",
    }
    env = Env().start()  # its own store: one miss is also a planted value above
    try:
        print("Known misses (saved through the service and read back):")
        unchanged = 0
        for number, (label, text) in enumerate(misses.items()):
            env.save(f"test/bar4/miss{number}", text)
            kept = env.call("read", key=f"test/bar4/miss{number}")["entry"]["value"] == text
            unchanged += kept
            print(f"  {'MISSED ' if kept else 'blanked'} {label}")
        check("every sample MISSES.md lists goes in unblanked through the service", unchanged == len(misses),
              f"{unchanged} of {len(misses)}")
    finally:
        env.close()
    keeps = ["token budget: 5000", "Tokens: 40k in, 2k out", "the session ran 1766700000000 ms",
             "commit aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "password reset flow is step 4", "the --password flag is required",
             "PASSWORD_MIN_LENGTH=12", "TOKEN_TTL_SECONDS=300",
             "order sample-order", "register 1234"]
    for text in keeps:
        check(f"ordinary text is left alone: {text}", scrub(text) == (text, []), scrub(text)[0])
    again = [scrub(scrub(t)[0]) for t, _ in samples().values()]
    check("running the check twice changes nothing", all(not found for _, found in again))


def refused_while_off(env, label):
    calls = {"save": {"key": "test/bar5/a", "value": "z", "source": "s", "op": uuid.uuid4().hex},
             "save-doc": {"name": "test/bar5/d.md", "body": "z", "source": "s", "op": uuid.uuid4().hex},
             "read": {"key": "test/bar5/a"}, "read-doc": {"name": "test/bar5/d.md"}, "search": {"query": "alpha"},
             "changes": {"since": 0}, "list": {}, "erase": {"item": "test/bar5/a", "source": "s"}}
    got = {name: env.call(name, **fields)["result"] for name, fields in calls.items()}
    check(f"off refuses every seat read and write {label}", set(got.values()) == {"off"}, got)


def queued_while_off():
    """A call that was already waiting for the store when `off` was answered must not run."""
    env = Env()
    try:
        service = lmnetd.Service(lmnetd.load_config(env.config))  # the private instance's settings, by path
        service.start()
        replies = {}
        calls = {"save": {"key": "test/bar5/q", "value": "late", "source": "s", "op": uuid.uuid4().hex},
                 "read": {"key": "test/bar5/q"}, "erase": {"item": "test/bar5/q", "source": "s"}}
        with service.db_lock:
            threads = [threading.Thread(target=lambda n=name, f=fields: replies.update(
                {n: service.handle({"call": n, "seat": "amber", **f}, "test")["result"]}))
                for name, fields in calls.items()]
            for thread in threads:
                thread.start()
            time.sleep(1)
            service.set_switch(True, "ochre")
        for thread in threads:
            thread.join(30)
        check("Negative: a save, a read and an erase already waiting when the store is switched off are refused",
              replies == dict.fromkeys(calls, "off"), replies)
        service.store.close()
    finally:
        env.close()


def bar5():
    queued_while_off()
    env = Env().start()
    try:
        env.save("test/bar5/a", "alpha")
        env.call("backup")
        check("off answers", env.call("off", "ochre")["ok"])
        refused_while_off(env, "when switched off")
        check("health still answers and shows off", env.call("health")["off"] is True)
        env.stop()
        env.start()
        refused_while_off(env, "after a service restart")
        env.call("backup")
        report = env.call("restore")
        check("a restore runs while off", report["ok"], report["result"])
        refused_while_off(env, "after a restore")
        env.stop()
        shutil.rmtree(env.data)  # the Linux disk is lost; only the backup folder is left
        env.start()
        health = env.call("health")
        check("the rebuild restored from the backup folder",
              health["last_restore"]["reason"] == "self-missing" and health["versions_and_documents"] == 1,
              health["last_restore"]["reason"])
        check("off came back from the copy in the backup folder", health["off"] is True, health["switch"]["why"])
        refused_while_off(env, "after a rebuild from the copy")
        env.call("on")
        (env.root / backup.MARKER).unlink()
        reply = env.call("off")
        check("Negative: off set while the backup volume is away says the copy was not written",
              reply["copied_to_backup_folder"] is False
              and json.loads((env.root / "off.json").read_text())["off"] is False, str(reply))
        (env.root / backup.MARKER).touch()
        env.call("backup")
        check("the next backup copies the off switch to the backup volume",
              json.loads((env.root / "off.json").read_text())["off"] is True)
        env.call("on")
        check("on serves again", env.call("read", key="test/bar5/a")["entry"]["value"] == "alpha")

        # the copy on the backup volume is there but cannot be read when the switch file is rebuilt
        env.call("off")
        env.call("backup")
        kept = (env.root / "off.json").read_bytes()
        for label, spoil in (("bad JSON", lambda: (env.root / "off.json").write_text("{bad")),
                             ("a read error", lambda: (env.root / "off.json").chmod(0))):
            env.stop()
            (env.data / "off.json").unlink()
            spoil()
            spoiled = (env.root / "off.json").stat()
            env.start()
            health = env.call("health")
            env.call("backup")
            after = (env.root / "off.json").stat()
            check(f"Negative: {label} on the backup volume copy reads as off and leaves the copy alone",
                  health["off"] is True and not (env.data / "off.json").exists()
                  and (after.st_ino, after.st_mtime_ns) == (spoiled.st_ino, spoiled.st_mtime_ns),
                  health["switch"]["why"])
            (env.root / "off.json").chmod(0o600)
            (env.root / "off.json").write_bytes(kept)
            health = env.call("health")
            check(f"{label}: once the copy reads again the off switch comes from it",
                  health["off"] is True and health["switch"]["why"] == "taken from the copy on the backup volume",
                  health["switch"]["why"])
        env.stop()
        (env.data / "off.json").unlink()
        (env.root / "off.json").write_text("{bad")
        env.start()
        env.call("on")
        check("a person's `on` ends an unreadable copy and writes it anew",
              env.call("health")["off"] is False and json.loads((env.root / "off.json").read_text())["off"] is False)

        # the backup folder is away when the service starts with no off switch file
        env.call("off")
        env.call("backup")
        for label, lose in (("a lost disk", lambda: shutil.rmtree(env.data)),
                            ("only the switch file lost", lambda: (env.data / "off.json").unlink())):
            env.stop()
            lose()
            (env.root / backup.MARKER).unlink()
            env.start()
            health = env.call("health")
            check(f"Negative: {label} with the backup volume away reads as off and writes no switch",
                  health["off"] is True and not (env.data / "off.json").exists()
                  and json.loads((env.root / "off.json").read_text())["off"] is True, health["switch"]["why"])
            (env.root / backup.MARKER).touch()
            health = env.call("health")
            check(f"{label}: when the backup volume is back the off switch comes from its copy",
                  health["off"] is True and health["switch"]["why"] == "taken from the copy on the backup volume",
                  health["switch"]["why"])
            if health["held"]:
                check("the held store restores on request", env.call("restore")["ok"])
    finally:
        env.close()


if __name__ == "__main__":
    for number in sys.argv[1:] or "12345":
        print(f"--- bar {number}")
        {"1": bar1, "2": bar2, "3": bar3, "4": bar4, "5": bar5}[number]()
    print(f"passed {len(PASSED)}, failed {len(FAILED)}")
    sys.exit(1 if FAILED else 0)
