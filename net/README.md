# Optional Net store • v0.1.0

Published and off by default: nothing here runs until you configure and start it.
Tested on invented data only. There is no migration tool for existing memories.
The v1 adapter and note bridge use only `test/` names.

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

## Client v1

[Contract](CONTRACT.md). The two clients share one disposable Keel cache
and outbox per local user. Only explicitly read test records are cached;
this is not a full replica. The server remains the existing version arbiter.
For a scratch store as above, add these fields to its configuration before
starting the clients (use absolute paths in a private directory):

- `client_dir`: new directory for local records
- `note_root`: existing directory for synthetic files only
- `approval`: path to a JSON file initially containing `{"files":[]}`

`python3 lmnet.py --seat amber save test/club/ink blue --source swatch`
creates a fact. Read with `python3 lmnet.py --seat indigo read test/club/ink`.
To replace, pass the current operation UUID as `--replaces`; to retry a
specific request, preserve its `--op`. Only test-scope save/read and
read-doc use this opt-in adapter. The remaining administrative and legacy
commands contact the socket directly. Do not expose the CLI as a model tool.

For MCP, launch `python3 tools_stdio.py --seat amber` from this directory
with the same configuration in the environment. It serves JSON-RPC on
stdio only: lmnet_save (key, value, source; optional replaces and op)
and lmnet_read (key). Use a trusted launcher. No hosted connector,
desktop integration or identity isolation is implied.

To approve a single invented file, place test-blue.md in the note root.
Run from here with the scratch configuration exported:

```sh
python3 - <<'PY'
import adapter, lmnet, store
cfg = lmnet.client_config()
store.write_json(cfg["approval"], {"erase_id": adapter.erase_id(cfg),
    "files": [{"seat": "amber", "file": "test-blue.md"}]})
PY
python3 lmnet.py --seat amber bridge
python3 lmnet.py --seat indigo read-doc test/amber/test-blue.md
```

The included systemd user templates assume a launcher in ~/.local/bin
that sets the configuration and invokes lmnet.py. Review the seat and
paths before opting in. The timer leaves a minute of scheduling margin.
When a store is down the next tick reads the latest source, not each
intermediate edit. A removed file produces one empty version. For a
corrected document, update the source first, then confirm with
`bridge --taken test-blue.md`. After erasure, inspect and clean sources
before renewing approval. The client discards all its local records on
an erase ledger change, even unrelated queued writes. External erasure
is detected at the next client access or tick, not while this user is
offline. Keep the store's data directory accessible to the local client.
The repository tests invoke the bridge directly, not through systemd. Separate
checks used invented data with `test_mode=false` and the supplied timer with a
seat-specific service.
