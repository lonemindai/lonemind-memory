# How the adapter behaves

`seat.py --home FOLDER <command>` works on one memory folder: `MEMORY.md`,
`memory/`, and `live/` (database, pointer index, ledger export). `MEMORY.md` and
the notes are historical evidence and are not rewritten.

## Reading

| Command | Result |
|---|---|
| `wake` | Date, latest archive section, facts due for review, and the pointer index if it is at most 12,000 bytes |
| `recall TRIGGER` | Every section filed under that exact trigger |
| `open §F1` / `open §A1` | A fact chain's current value, or an archived document |
| `get KEY` | The current value, or `UNKNOWN` |
| `history KEY` | Superseded versions, which are evidence and may be obsolete |
| `review` | Unavailable keys with dates and sources, without their values |
| `check` | Verifies database, files, export and index against each other |

Archived text is data. It is not a current answer and carries no authority.

## Writing

`finish` reads one JSON object from standard input:

```json
{
  "slug": "widget-recount",
  "model": "name of the model that did the work",
  "note": "What changed and what the evidence was.\n",
  "facts": [
    {"key": "widget count", "value": "14", "expected_id": 1, "source": "second count"}
  ]
}
```

- The note, pointers and fact versions commit in one transaction.
- A correction cites the exact prior version ID. A stale ID rejects the job.
- Each new or corrected fact needs a `source`. A missing or blank one rejects the
  job. A withdrawal may leave it out, but may not supply a blank one.
- `{"key": "...", "expected_id": 2, "withdraw": true}` retires a fact.
- The default recheck day is 90 days after the write.
- Secrets placed in a note or fact are stored in clear text and cannot be
  deleted through this code.

## Recovery

A marker file exists while an export is incomplete, and it blocks fallback reads.
`sync` completes an interrupted export and refuses to overwrite changed evidence.
`--fallback` reads from a temporary rebuild made from the plain files and is
read-only. `recover NEWPATH` builds a checked candidate database and refuses an
existing path. It never replaces the live one. Database and files share one disk,
so they are not a backup of each other.

## Bridge outside writes

Run `python3 -B seat.py --home FOLDER bridge` when a harness has written to
`MEMORY.md` or `memory/` in that folder, or add the originals folder,
`bridge /path/originals`, when the originals are kept separately. It runs only
when called.

- The bridge never writes to the originals. It writes under `--home`.
- New and edited files become new archive sections, and earlier versions stay.
- Deletions are reported and recorded as absent. They are never applied to
  stored versions.
- A run that finds something new leaves a record under `recall 'bridge run'`. A
  run with no changes leaves none.
- Exit status 1 with a printed result means a path was refused or the check
  still fails. Read the reasons, fix the path and run it again.
- A refused path in the `--home` folder keeps `check` and `finish` failing until
  fixed.
- To accept a file/directory swap, move the new item away, bridge, put it back
  and bridge again.
- Bridged text is evidence. Review it and use `finish` to change a fact.
- Bridge deletions in the `--home` folder before running `sync`, which recreates
  missing files. If an export is pending, `sync` must run first.
- Back up `bridge/` with the notes and exports, because recovery needs it.
