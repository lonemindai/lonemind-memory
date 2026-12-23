# What the code touches

These statements can be checked by reading the source.

| Area | Behaviour |
|---|---|
| Network | No network modules are imported. Nothing is sent or downloaded. |
| Other programs | `demo_exit.py` and some tests start the current Python interpreter on files in this folder (`test_keel.py`, `test_exit_file.py`). No shell is used. |
| Writes, core | `keel.py` writes the database path given to it. |
| Writes, adapter | `seat.py` writes under the `--home` folder, plus temporary folders and the path given to `recover`. |
| Bridge | `seat.py bridge` reads `MEMORY.md` and `memory/` in the `--home` folder, or in a separate originals folder if one is given. It writes under `--home`, including preserved copies in `bridge/`, and never writes to a separate originals folder. It runs only when called. |
| Writes, importer | `migrate.py` creates one new database and refuses an existing path. |
| Writes, checklist | `exit_file.py` writes `exit-state/` beside itself, or the `--dir` folder. |
| Writes, demos and tests | `demo_exit.py` rewrites `exit-demo/`. `test_keel.py` and `demo_exit.py` make temporary folders inside this folder. |
| Persistence | No service, startup entry, scheduled job or self-update. |
| Privileges | Runs with the user's ordinary permissions. It is not sandboxed. |
