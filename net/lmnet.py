#!/usr/bin/env python3
"""lmnet: talk to the LoneMind Net store on its socket. In test mode only names under test/ are accepted.

  lmnet --seat SEAT save KEY VALUE --source S [--replaces OP] [--kind K] [--date D]    (VALUE '-' reads stdin)
  lmnet --seat SEAT withdraw KEY --replaces OP --source S          "no longer true"
  lmnet --seat SEAT read KEY | search WORDS... | changes [--since N --epoch E] | list
  lmnet --seat SEAT save-doc NAME FILE --source S [--replaces OP] [--taken] | read-doc NAME
  After a restore, a lost save is sent again with --first-saved TIME --op OP (see README.md).
  lmnet --seat SEAT health | off | on | backup | restore [--file BACKUP_NAME] | erase ITEM --source S
"""
import argparse
import json
import os
import socket
import sys
import uuid
from pathlib import Path

sys.dont_write_bytecode = True

import lmnetd
import store as st
from scrub import scrub


def send(path, request, timeout=600):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as link:
        link.settimeout(timeout)
        link.connect(path)
        link.sendall(json.dumps(request).encode("utf8") + b"\n")
        with link.makefile("rb") as reader:
            line = reader.readline()
    if not line:
        raise ConnectionError("the service closed the call without a reply")
    return json.loads(line)


def build(argv):
    parser = argparse.ArgumentParser(prog="lmnet", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seat", default=os.environ.get("LONEMIND_SEAT"))
    sub = parser.add_subparsers(dest="call", required=True)
    add = sub.add_parser
    add("bridge").add_argument("--taken", metavar="FILE")
    save = add("save")
    save.add_argument("key")
    save.add_argument("value")
    withdraw = add("withdraw")
    withdraw.add_argument("key")
    doc = add("save-doc")
    doc.add_argument("name")
    doc.add_argument("file")
    doc.add_argument("--taken", action="store_true")
    for command in (save, withdraw, doc):
        command.add_argument("--source", required=True)
        command.add_argument("--replaces", required=command is withdraw)
        command.add_argument("--date", dest="observed")
        command.add_argument("--op")
        command.add_argument("--first-saved", dest="first_saved")  # resend of a save a restore lost
    save.add_argument("--kind", choices=st.KINDS)
    add("read").add_argument("key")
    add("read-doc").add_argument("name")
    add("search").add_argument("words", nargs="+")
    changes = add("changes")
    changes.add_argument("--since", type=int, default=0)
    changes.add_argument("--epoch")
    for name in ("list", "health", "off", "on"):
        add(name)
    add("backup").add_argument("--timer", action="store_true")
    add("restore").add_argument("--file")
    erase = add("erase")
    erase.add_argument("item")
    erase.add_argument("--source", required=True)
    args = parser.parse_args(argv)
    if not args.seat:
        parser.error("say who you are: --seat NAME or LONEMIND_SEAT")
    request = {k: v for k, v in vars(args).items() if v not in (None, False) and k != "timer"}
    found = []  # everything blanked here, before anything is sent
    if args.call in ("save", "withdraw", "save-doc"):
        request.setdefault("op", str(uuid.uuid4()))
        request["source"], found = scrub(request["source"])
    elif args.call == "erase":
        request["source"], found = scrub(request["source"])
    if args.call == "save":
        value = sys.stdin.read() if args.value == "-" else args.value
        request["value"], more = scrub(value)
        found += more
    elif args.call == "withdraw":
        request.update(call="save", withdrawn=True)
    elif args.call == "save-doc":
        text = Path(request.pop("file")).read_text(encoding="utf8")
        request["body"], more = scrub(text)
        found += more
    elif args.call == "search":
        request["query"] = " ".join(request.pop("words"))
    if found:
        print("lmnet: blanked before sending: " + ", ".join(sorted(set(found))), file=sys.stderr)
    return args, request


def timer_backup_failed(cfg, why):
    """The service is not answering at backup time: say so on the board once the last good copy is old."""
    state_path = Path(cfg["data_dir"]) / "state" / "backup.json"
    state = st.read_json(state_path, {})
    good = state.get("good")
    age = (st.utcnow() - st.parse_stamp(good["at"])).total_seconds() / 3600 if good else None
    if state.get("noted") or (age is not None and age <= cfg["stale_hours"]) or not cfg["notify"]:
        return
    service = lmnetd.Service.__new__(lmnetd.Service)  # only its notify(); the data lock is not taken
    service.cfg = cfg
    if service.notify("LoneMind Net backup stale: service not answering",
                      f"The backup timer could not reach the service ({why}). Last good backup: "
                      f"{good['at'] if good else 'none'}. Check: systemctl --user status lonemind-net.service"):
        state["noted"] = True
        st.write_json(state_path, state)


def client_config():
    cfg = lmnetd.load_config()
    extra = Path(__file__).resolve().with_name("client.json")
    if extra.exists() and "LONEMIND_NET_CONFIG" not in os.environ:
        settings = json.loads(extra.read_text())
        for name in ("client_dir", "approval", "note_root"):
            cfg[name] = settings[name]
    return cfg


def main(argv=None):
    args, request = build(sys.argv[1:] if argv is None else argv)
    cfg = client_config()
    try:
        if args.call == "bridge":
            if "client_dir" not in cfg or args.seat not in cfg["seats"]:
                raise ValueError("configured bridge and seat required")
            import bridge
            reply = bridge.run(cfg, args.taken, args.seat)
        elif ("client_dir" in cfg and args.call in ("read", "read-doc", "save")
              and request.get("key", request.get("name", "")).startswith("test/")
              and not request.get("first_saved")):
            import adapter
            reply = adapter.call(cfg, request)
        else:
            reply = send(cfg["socket"], request)
            if args.call == "erase" and reply["ok"] and "client_dir" in cfg:
                import adapter
                with adapter.locked(cfg):
                    pass  # invalidate before returning to the caller
    except (OSError, ValueError) as error:
        why = f"{type(error).__name__}: {error}"
        print(json.dumps({"ok": False, "result": "not-reachable", "detail": why}))
        if args.call == "backup" and args.timer:
            timer_backup_failed(cfg, type(error).__name__)
        return 2
    print(json.dumps(reply, indent=2, ensure_ascii=False))
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
