# Optional Net store • test-stage

Linux, Python 3.11+, SQLite with FTS5. From this directory run
`for t in tests/test_*.py; do python3 -B "$t" || exit 1; done` as a non-root user.
Each store test uses a disposable directory. The uninstall test uses a simulated
service manager; do not run uninstall.py on your own installation.
All sample accounts, credentials and identifiers in tests are invented.

For a scratch run in a separate terminal:
```sh
umask 077
d=$(mktemp -d)
mkdir "$d/copies"
touch "$d/copies/.lonemind-net-backup"
export LONEMIND_NET_CONFIG="$d/config.json"
echo "{\"data_dir\":\"$d/data\",\"backup_dir\":\"$d/copies\",\"socket\":\"$d/store.sock\",\"seats\":[\"amber\",\"indigo\"]}" > "$LONEMIND_NET_CONFIG"
python3 -B lmnetd.py &
pid=$!
# Once the socket is ready:
python3 -B lmnet.py --seat amber save test/club/ink blue --source swatch
python3 -B lmnet.py --seat indigo read test/club/ink
python3 -B lmnet.py --seat amber backup
kill "$pid"
```

The local socket trusts the OS user; seat labels are attribution, not isolation.
The peer policy is a test hook only. No network listener, automatic startup,
encryption or production installer. Keep private material out (see MISSES.md).
Backups here share the disk. A restore changes the generation. Retry a lost
write with its original --op, --first-saved timestamp, date, kind and source;
do not invent a new identity or replay erased content.

### Erase one item

In a disposable instance only: `python3 lmnet.py --seat amber erase test/club/ink --source "sample cleanup"`.
This also purges older backups and exports and can affect matching documents.
It cannot recall copies outside the store, wipe free space or edit source files.
### Find the lost saves

The restore kept the replaced database: `health` names its folder in `last_restore`, `kept_replaced_file`. This
prints every save that is in it and not in the store now, with its id (`op`) and time (`recorded_at`). Put that
folder in place of KEPT:

```
python3 - KEPT/net.sqlite CURRENT/net.sqlite <<'EOF'
import json, sqlite3, sys
old, new = (sqlite3.connect(f"file:{path}?mode=ro", uri=True) for path in sys.argv[1:3])
for table, name, text in (("versions", "key", "value"), ("documents", "name", "body")):
    have = {row[0] for row in new.execute(f"select op from {table}")}
    extra = "kind, withdrawn" if table == "versions" else "owner"
    cursor = old.execute(f"select op, recorded_at, seat, {name}, source, date, {extra}, {text} from {table} order by id")
    for row in cursor:
        if row[0] not in have:
            entry = dict(zip((column[0] for column in cursor.description), row))
            if isinstance(entry.get("body"), bytes):
                entry["body"] = entry["body"].decode("utf8", "replace")
            print(json.dumps(entry))
EOF
```
