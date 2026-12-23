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
