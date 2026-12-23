-- All changes to a value are new rows. One root per key, one successor
-- per row, and strictly increasing links make forks and cycles impossible.
CREATE TABLE versions (
    id INTEGER PRIMARY KEY CHECK(id > 0),
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    source TEXT NOT NULL,
    date TEXT NOT NULL,
    recheck TEXT NOT NULL CHECK(recheck >= date),
    previous INTEGER UNIQUE CHECK(previous < id),
    UNIQUE(id, key),
    FOREIGN KEY(previous, key) REFERENCES versions(id, key)
) STRICT;
CREATE UNIQUE INDEX one_root ON versions(key) WHERE previous IS NULL;
CREATE INDEX latest ON versions(key, id DESC);

-- Reverse the link on read. Superseding never edits the original evidence.
CREATE VIEW facts AS
    SELECT v.id, v.key, v.value, v.source, v.date, v.recheck, n.id AS superseded_by
    FROM versions v LEFT JOIN versions n ON n.previous = v.id;
CREATE VIEW archive AS SELECT * FROM facts WHERE superseded_by IS NOT NULL;

CREATE TABLE documents (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    body BLOB NOT NULL
) STRICT;

CREATE TRIGGER keep_versions BEFORE DELETE ON versions
BEGIN SELECT RAISE(ABORT, 'immutable version'); END;
CREATE TRIGGER freeze_versions BEFORE UPDATE ON versions
BEGIN SELECT RAISE(ABORT, 'immutable version'); END;
CREATE TRIGGER keep_documents BEFORE DELETE ON documents
BEGIN SELECT RAISE(ABORT, 'immutable document'); END;
CREATE TRIGGER freeze_documents BEFORE UPDATE ON documents
BEGIN SELECT RAISE(ABORT, 'immutable document'); END;

-- Each chain is a single addressable section. A document has its own
-- archive address. Both kinds survive changes to a current value.
CREATE VIEW sections AS
    SELECT '§F' || id AS section FROM versions WHERE previous IS NULL
    UNION ALL SELECT '§A' || id FROM documents;
CREATE TABLE pointers (
    trigger TEXT NOT NULL,
    section TEXT NOT NULL,
    PRIMARY KEY(trigger, section)
) STRICT;
PRAGMA user_version = 1;
