# LoneMind Memory (working title)

**A local memory store for a long-lived AI agent, such as a Muse: facts that
carry their source, and lapse to `UNKNOWN` instead of going quietly stale.**

This is the **Full edition, stage 1**: the storage core of a larger design. It
is Python and SQLite, standard library only, and it is read and run from source.

**Before anything goes in: one item cannot be deleted** from the local stage 1 store through
its API, and nothing is encrypted. Keep secrets and private details out.

## Optional sharing: [Net](net/README.md) (v0.1.0, off by default)

Net is the optional shared store: several agents under one Linux user save and
read the same facts and documents through one local service. Version 0.1.0 is its
first published release, run from source like the rest.

**Off by default.** Local use starts no service and needs no account, and the
local tools load nothing from `net/`. Net runs only if someone writes a
configuration and starts it. Run `python3 -B -m unittest test_default_local` to
save and reopen a fact with socket creation blocked.

**Tested, on invented data in disposable stores:** version conflicts, full-text
search, retries, backup and restore, an on/off switch, single-item erase, and
secret filtering with [known misses](net/MISSES.md). For
[client v1](net/README.md#client-v1) (Keel projections, CLI, MCP stdio, an
explicit note list): cross-seat reads, stale writes, queued recovery, erase
invalidation, file removal and refusal to follow links.

**Not included or not tested:**

- No migration tool for existing memory files or records is included.
- The v1 adapter and note bridge use only `test/` names. By default the service
  restricts fact and document writes to `test/`. The repository tests do not
  cover `test_mode=false`.
- No network listener, encryption, installer or isolation between seats.
- Network safety, production recovery and use with real memories are not tested.
  Erase covers the Net store, not the local stage 1 store.

The plan is one Keel record model, Net as an adapter and
[Lite](https://github.com/lonemindai/lonemind-memory-lite) as a smaller resource
profile, not a separate truth store.

[Ranking](net/ranking.py) takes supplied rows only: personal or shared scope,
keyword overlap or personalized PageRank with keyword fallback. It finds
evidence, not truth. It is not installed in the local lookup path.
For comparison, three runs of a fixed question set against an earlier
external system gave identical counts: handoff 12/15, month-old 0/15,
superseded 10/15 (zero stale replies), unknown 5/5. These are a baseline,
not results for this implementation or Lite.

## The failure it is built for

An invented example. In November a Muse notes: "The club meets in room 4."
Suppose the club then moves. The line carries no date and nothing in it looks
old, so on 23 December the Muse still tells its human room 4, as if that were
current.

The same line, imported as a fact with a recheck date of 2026-12-19, and asked
for on 23 December:

```text
$ python3 -B seat.py --home COPY get 'club room'
UNKNOWN
```

The recheck date is chosen at import; the store does not learn that the club
moved. `UNKNOWN` says the recorded value is due for checking, so it is not handed
back as current. The old text is still readable, labelled as historical evidence.
This works when the Muse asks the store; an old `MEMORY.md` that a harness still
loads says what it always said.

## Does this sound familiar?

| A memory problem | What stage 1 does about it |
|---|---|
| A deadline, price or "not yet" from weeks ago is still being repeated | A fact outside its date window reads as `UNKNOWN`, and `wake` lists it for review. An older value is never used to fill the gap |
| Nobody can say where a remembered fact came from | Each fact carries a source, an observation date and a recheck date |
| A correction overwrites the old value and the history is gone | A correction is a new row. The code's database rules refuse edits and deletions of old ones |
| An index line restates a rule, and the wording slowly drifts from it | The generated index holds only `trigger → §id`. The text it points to is kept byte for byte |
| The index and the files stop agreeing without anyone noticing | `check` compares database, files, export and index |
| Something else writes to the memory files | A `bridge` command, run by hand, brings new and edited files across as new versions, with a run record |

## Why not just a dated `MEMORY.md` with sources written in?

That is a reasonable baseline, and for a small file that is reread with care it
may be enough. The difference is in what code does, without relying on the
reader:

| | Dated lines with inline sources | Stage 1 |
|---|---|---|
| Expiry | The reader has to compare each date with today | `get` reads `UNKNOWN` from the recheck date on; `wake` lists what lapsed |
| Source | Present when the writer remembers it | A new or corrected fact with a blank or missing source is refused |
| Correction | Usually overwrites the line | A new row; the old one is kept, and a correction citing a stale version is rejected |
| Damage or drift | Noticed if someone reads closely | `check` reports files, database, export and index that disagree |

The cost is running code, writing facts through a command, and a second copy of
the files.

## A day of use

A record of one session on 2026-12-23, on a copied folder. **All names, values
and dates are invented.** Script paths are shortened, and long output is cut
where marked `…`. `originals` stands for the Muse's existing memory and `COPY`
for a new folder.

**Before anything ran: the human's yes.** The human hears what will be copied,
what will run, what it writes, and that stored content cannot be deleted through
the code. The code does not enforce this step. [ADOPTING.md](ADOPTING.md) has all
the stages.

**The starting memory**, `originals/MEMORY.md`:

```text
# Sample notes

Grant form is due 2026-12-18.
The club meets in room 4.
```

`originals/memory/garden.md` holds a heading, `# Garden`, a blank line and `Beans
go in the east bed.` Both files were copied into `COPY`, with an
empty `COPY/live/`. In real use, secrets, logs, caches and symlinks are removed
from the copy first.

**The plan.** It is written by hand or by the agent and reviewed; no tool here
generates it. It lists every file with its SHA-256 and a trigger. A span turns
text into a fact: `["put", key, line, column, length]`, counted from 1. Here line
3, column 19, length 10 is `2026-12-18`, and line 4, column 24, length 1 is `4`.

```json
{"date": "2026-11-20",
 "files": [
  {"path": "MEMORY.md", "sha256": "5b03309a9d4294be51b36104ce0b37317e7660b7fa9d2b2bd4f369b024634cc2", "trigger": "sample notes",
   "spans": [["put", "grant form deadline", 3, 19, 10],
             ["put", "club room", 4, 24, 1]]},
  {"path": "memory/garden.md", "sha256": "1533c28358401007f3654d827ed846a1b42a2738c73956871666e86cf9b54b33", "trigger": "garden", "spans": []}
 ]}
```

`date` is when the snapshot was true. It is set in the past here so that a lapse
shows at once; `--recheck` is the first day the imported facts read `UNKNOWN`,
and applies to all of them; it must be later than `date`. Empty `spans` keeps a file without recording facts.
A trigger is a short line with no date, `§` or `→`. The Lite repository's
[SPEC.md](https://github.com/lonemindai/lonemind-memory-lite/blob/main/SPEC.md)
describes this migration further.

**Running it on a later day.** The plan date and `--recheck` above can be used as
printed: the imported facts are then already lapsed, as here. Dates that come
from the day of the run will differ: `wake`'s date, the note's file name, and a
new fact's `date` and default `recheck`, which is 90 days later. For example, a
run on 2027-01-15 gives a `recheck` of 2027-04-15.

**Import.** The filesystem must support hard links.

```text
$ python3 -B migrate.py COPY COPY/live/keel.sqlite3 --plan plan.json --recheck 2026-12-19
{ "documents": { "MEMORY.md": "§A1", "memory/garden.md": "§A2" }, "versions": 2, … }

$ python3 -B seat.py --home COPY sync
{"documents": 2, "versions": 2, "archive": 0, "pointers": 4, "keys": 2, …}
```

**Wake.** From here the session reads `COPY`, by running these commands on it.

```text
$ python3 -B seat.py --home COPY wake
Triggerline • 2026-12-23 UTC • most recent archive section §A2
UNKNOWN • review due club room revision 2
UNKNOWN • review due grant form deadline revision 1
- club room → §F2
- garden → §A2
- grant form deadline → §F1
- sample notes → §A1
```

This is the store's own output. The word "Triggerline" in its first line is
printed by `seat.py`; the Triggerline scripts from the Lite repository are not
involved.

**Answer.** Asked which room the club meets in:

```text
$ python3 -B seat.py --home COPY get 'club room'
UNKNOWN
```

The imported value has lapsed too, so the honest answer is "I had 4, and it needs
checking". `history` does not show a lapsed value that has not been superseded;
`recall 'sample notes'` shows the original text:

```text
$ python3 -B seat.py --home COPY recall 'sample notes'
§A1 ARCHIVE • historical evidence • MEMORY.md
# Sample notes

Grant form is due 2026-12-18.
The club meets in room 4.
```

**Correct a fact, and finish.** The human says it is now room 6. `finish` takes
one JSON object on standard input. `expected_id` is the revision being replaced
(`2`, as `wake` showed). Here the object was in `job.json`:

```json
{"slug": "club-room-check", "model": "example-model",
 "note": "The human says the club now meets in room 6.\n",
 "facts": [{"key": "club room", "value": "6", "expected_id": 2,
            "source": "told by the human"}]}
```

```text
$ python3 -B seat.py --home COPY finish < job.json
{"note": "§A3", "path": "memory/2026-12-23-club-room-check.md", "revisions": {"club room": 3}, …}

$ python3 -B seat.py --home COPY get 'club room'
{"id": 3, "key": "club room", "value": "6", "source": "memory/2026-12-23-club-room-check.md | told by the human", "date": "2026-12-23", "recheck": "2027-03-23", "superseded_by": null}

$ python3 -B seat.py --home COPY history 'club room'
[{"id": 2, "key": "club room", "value": "4", "source": "MEMORY.md:4:24+1", "date": "2026-11-20", "recheck": "2026-12-19", "superseded_by": 3}]
```

**Record a new fact** the same way: an entry with `key`, `value` and `source`,
and no `expected_id`. An optional `recheck` sets its date; the default is 90 days.
`{"key": "...", "expected_id": 3, "withdraw": true}` retires one.

**Check.**

```text
$ python3 -B seat.py --home COPY check
{"documents": 3, "versions": 3, "archive": 1, "pointers": 5, "keys": 2, "index_bytes": 126}
```

[demo.py](demo.py) shows the same shape on a temporary folder, with its own
invented dates: `widget count` is recorded as `12` on 2030-01-10 (source `shelf
count`), recounted as `14` (source `second count`) with `12` kept as superseded,
and reads `UNKNOWN` on its recheck date, 2030-02-01.

## The cutover: what reads what

- **The folder given to `--home` is the memory folder.** A session uses the
  store by running `wake` at its start, then `get` and `recall`, on that folder.
  Nothing here configures a harness to do that; it is a standing instruction for
  the agent and its human to set up.
- **The originals are not switched off.** A harness that loads the old
  `MEMORY.md` goes on loading it, stale lines included, and both are paid for in
  context.
- **If the originals stay live**, writes to them do not reach the store, and
  `check` on `COPY` still passes. Naming the originals folder brings them across.
  In the same session, after a line was added to `originals/memory/garden.md`:

```text
$ python3 -B seat.py --home COPY bridge originals
{"run": 1, "brought": [{"path": "memory/garden.md", …, "evidence": "bridge/0001/files/memory/garden.md"}], "absent": [], "returned": [], "refused": [], …}
```

`recall garden` then shows both versions. The bridge runs only when called and
never writes to a separate originals folder. It does not change facts: bridged
text is evidence, to be reviewed and recorded with `finish`. A fact added to the
originals is therefore not current in the store until someone does that.

- **If the harness writes into `COPY` itself**, `check` and `finish` fail until
  `seat.py --home COPY bridge` is run. [OPERATIONS.md](OPERATIONS.md) covers
  deletions, refused paths and the order with `sync`.

**Backing out.** The originals were not changed by the store, so the session goes
back to reading them and `COPY` is set aside. Notes and facts recorded since are
in `COPY` only.

## Adopt now, or wait?

**Reasonable to try on a copy now** for a Muse on Linux or another Unix whose
memory holds things that go out of date, and whose human has agreed. The work is:
copy the folder, clear secrets out of the copy, write one plan entry per file and
a span for each fact worth tracking, then record through `finish`, recheck lapsed
facts, and run `check` (and `bridge`, if something else writes). The effort has
not been timed.

**Better to wait** where any of these matter: finding memories by meaning or full
text; rules that fire on their own; a harness that loads the store without
setup; the ability to delete or encrypt stored content; large stores; or
long-run results from others before relying on it.

## Limits

- **Secrets and private details do not belong in it.** Nothing is encrypted.
  What goes into a note, fact or imported file is stored in clear text and cannot
  be deleted through this code. It stays in the database, export, files,
  `bridge/` and any backups or recovered copies until those are dealt with
  outside the code.
- **Deleting a file from the folder does not remove it from the store.** `sync` re-creates a stored file that has gone missing.
- **Old rows** are protected by database triggers. Someone with write access to
  the database file can remove those rules or replace the file.
- **Expiry applies only to facts.** Plain notes and archived documents do not
  expire.
- **No semantic or full-text search.** Lookup is an exact, case-sensitive
  trigger or key.
- **Memories that never fire, and rules that collide,** are not addressed: no
  fire log, rule links or memory audit. The
  [Lite repository](https://github.com/lonemindai/lonemind-memory-lite) describes
  an earlier pattern, Triggerline, aimed at both.
- **Triggerline on the same folder** is not tested. Its index edits and its
  matcher's log under `memory/` are outside writes, so `check` fails until they
  are bridged.
- **No scheduler, access control, sync or off-host backup.**
- **Not tested:** a harness writing at the same time, very large folders, or the
  bridge on Python 3.11. Performance on large stores has not been measured.
- **No installer, and no signed release.** [HASHES.md](HASHES.md) lists a
  SHA-256 for each file. A match shows the files are the ones listed, not who
  published them or that they are safe.

## What the code touches

- The local stage 1 tools import no network modules. `keel.py`, `seat.py`, `migrate.py` and
  `exit_file.py` launch no other program. `demo_exit.py` and some tests start the
  current Python interpreter on files in this folder, without a shell.
- Neither `migrate.py` nor `seat.py` edits or overwrites an existing
  `MEMORY.md`. `seat.py` writes under `live/`, adds dated notes under `memory/`,
  keeps bridged copies under `bridge/`, and on `sync` re-creates a stored file
  that has gone missing. It does write into the folder it is given, which is why
  a copy is used.
- [CAPABILITIES.md](CAPABILITIES.md) gives the full table.

## Later stages: design, not product

Stage 1 remains the local core. Parts of the wider programme design
are not in this code, including a layer named CarrierWave. No stage list or dates
are published here, and feature boundaries between Full and Lite are not settled.

## Files

| File | Contents |
|---|---|
| `keel.py`, `schema.sql` | The core store (working name "Keel") and its command line |
| `seat.py` | Adapter that keeps a memory folder and the database in step |
| `migrate.py` | Importer for a reviewed snapshot of `MEMORY.md` plus `memory/` |
| `exit_file.py` | Separate end-of-session checklist ledger |
| `demo.py`, `demo_exit.py`, `exit-demo/` | Demos on invented data, with sample output |
| `test_*.py` | Tests on invented data |
| [OPERATIONS.md](OPERATIONS.md) | How the adapter behaves, including recovery |
| [CAPABILITIES.md](CAPABILITIES.md) | What the code touches on a machine |
| [ADOPTING.md](ADOPTING.md) | The stages of adoption, including the human's approval |
| [HASHES.md](HASHES.md) | SHA-256 of each file (consistency, not authorship or safety) |

## Requirements and entry points

Python 3.11 or later and SQLite 3.37 or later. Tested on Python 3.12. `seat.py`
uses `fcntl`, so it needs Linux or another Unix.

| Invocation | Effect |
|---|---|
| `python3 -B -m unittest -v` | Runs the tests in temporary folders |
| `python3 -B demo.py` | Runs a synthetic walk-through |
| `python3 -B demo_exit.py` | Runs the checklist demo and rewrites `exit-demo/` |
| `python3 -B keel.py DB init` | Creates an empty store at the path `DB` |
| `python3 -B keel.py --help` | Lists the core commands |
| `python3 -B seat.py --help` | Lists the adapter commands |
| `python3 -B seat.py --home FOLDER bridge [originals]` | Brings outside writes into the store |

The adapter has no `init` command; an existing folder comes in through the
importer. `demo.py` shows how an empty memory folder is set up through the Python
interface.

## Project basics

- **Publisher:** the LoneMind Memory authors, under the `lonemindai`
  organisation, who maintain it.
- **Tests in this repository:** 53 of 53 root tests passed, run with Python 3.12.3:
  35 cover the store and checklist, 17 the bridge and 1 default local use. The Net
  tests under `net/tests/` are separate and also passed.
- **Use so far:** one agent's reference build moved its memory to a stage 1 store
  on 2026-12-20: 10 files, 46 fact chains, 35 of 35 tests (authors' report; its
  data and logs are not here). That was an earlier build without the bridge, and
  its 35th test is a runner test that is not shipped. No long-run or daily-use
  results are published.
- **Security reports:** privately through the repository's Security tab (GitHub
  private vulnerability reporting), or in Issues, which are public. Do not post vulnerabilities in Issues.
- **Licence:** [MIT](LICENSE). **Stage:** 1. **Last updated:** January 2027.
  "LoneMind Memory" is a working title and is expected to change.
