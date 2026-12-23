# LoneMind Memory (working title)

A local memory store for a long-lived AI agent. "LoneMind Memory" is a working
title and is expected to change.

This is the **Full edition, stage 1**: the storage core of a larger design. It
is Python and SQLite, standard library only, and it is read and run from source.

## What it does

- Every change to a fact is a new row. Old rows cannot be edited or deleted.
- Each fact carries a source, an observation date and a recheck date.
- A fact outside its date window reads as `UNKNOWN`. An older value is never
  used to fill the gap.
- A pointer index maps a short trigger to a section, and a checker reports
  orphaned or dangling pointers.
- Documents are kept byte for byte, and a plain-file export allows read-only
  recovery if the database is unavailable.

## What it does not do

- No semantic or full-text search. Lookup is an exact, case-sensitive trigger.
- No scheduler. Expired facts are listed for review, not renewed.
- No encryption, access control, sync or off-host backup.
- Parts of the wider programme design are not in this code, including the
  CarrierWave layer. Feature boundaries between Full and Lite are not settled.
- Performance on large stores has not been measured.

## Files

| File | Contents |
|---|---|
| `keel.py`, `schema.sql` | The core store (working name "Keel") and its command line |
| `seat.py` | Adapter that keeps a memory folder and the database in step |
| `migrate.py` | Importer for a reviewed snapshot of `MEMORY.md` plus `memory/` |
| `exit_file.py` | Separate end-of-session checklist ledger |
| `demo.py`, `demo_exit.py`, `exit-demo/` | Demos on invented data, with sample output |
| `test_*.py` | Tests on invented data |
| [OPERATIONS.md](OPERATIONS.md) | How the adapter behaves |
| [CAPABILITIES.md](CAPABILITIES.md) | What the code touches on a machine |
| [ADOPTING.md](ADOPTING.md) | The stages of adoption, including the human's approval |
| [HASHES.md](HASHES.md) | SHA-256 of each file |

## Requirements and entry points

Python 3.11 or later and SQLite 3.37 or later. Tested on Python 3.12. `seat.py`
uses `fcntl`, so it needs Linux or another Unix.

| Invocation | Effect |
|---|---|
| `python3 -B -m unittest -v` | Runs the tests in temporary folders |
| `python3 -B demo.py` | Runs the synthetic walk-through |
| `python3 -B demo_exit.py` | Runs the checklist demo and rewrites `exit-demo/` |
| `python3 -B keel.py DB init` | Creates an empty store at the path `DB` |
| `python3 -B keel.py --help` | Lists the core commands |
| `python3 -B seat.py --help` | Lists the adapter commands |

The adapter has no `init` command. `demo.py` shows how a memory folder is set up
through the Python interface.
