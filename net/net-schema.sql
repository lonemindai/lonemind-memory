-- LoneMind Net store: the Keel stage 1 schema plus what a shared store needs.
-- Design file for DESIGN.md. New database; nothing here alters an existing store.
CREATE TABLE versions (
    id INTEGER PRIMARY KEY CHECK(id > 0),
    key TEXT NOT NULL,                         -- area/topic/name
    value TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('ruling','fact','state','pointer')),
    seat TEXT NOT NULL CHECK(length(seat) > 0),       -- new: who wrote it
    source TEXT NOT NULL CHECK(length(trim(source)) > 0),
    date TEXT NOT NULL,                        -- day observed (writer may give it; default today)
    recorded_at TEXT NOT NULL,                 -- new: server time, UTC
    recheck TEXT NOT NULL CHECK(recheck >= date),     -- rulings: 9999-12-31
    withdrawn INTEGER NOT NULL DEFAULT 0 CHECK(withdrawn IN (0,1)),  -- "no longer true"
    previous INTEGER UNIQUE CHECK(previous < id),     -- "replaces"
    op TEXT NOT NULL UNIQUE,                   -- new: client id for one write; also the version's name to readers
    UNIQUE(id, key),
    FOREIGN KEY(previous, key) REFERENCES versions(id, key)
) STRICT;
CREATE UNIQUE INDEX one_root ON versions(key) WHERE previous IS NULL;
CREATE INDEX latest ON versions(key, id DESC);

CREATE TABLE documents (
    id INTEGER PRIMARY KEY CHECK(id > 0),
    name TEXT NOT NULL,                        -- e.g. seat/amber/memory/guide.md
    sha TEXT NOT NULL,                         -- sha256 of body
    body BLOB NOT NULL,
    seat TEXT NOT NULL CHECK(length(seat) > 0),       -- who wrote this version
    source TEXT NOT NULL CHECK(length(trim(source)) > 0),  -- machine and file path
    date TEXT NOT NULL,                        -- day the file was last changed
    recorded_at TEXT NOT NULL,
    previous INTEGER UNIQUE CHECK(previous < id),
    op TEXT NOT NULL UNIQUE,
    owner TEXT NOT NULL CHECK(length(owner) > 0),     -- the one owner seat, the same down the chain
    CHECK(seat = owner OR seat = 'partner'),
    UNIQUE(id, name, owner),
    FOREIGN KEY(previous, name, owner) REFERENCES documents(id, name, owner)
) STRICT;
CREATE UNIQUE INDEX one_document_root ON documents(name) WHERE previous IS NULL;

CREATE TRIGGER keep_versions BEFORE DELETE ON versions
BEGIN SELECT RAISE(ABORT, 'immutable version'); END;
CREATE TRIGGER freeze_versions BEFORE UPDATE ON versions
BEGIN SELECT RAISE(ABORT, 'immutable version'); END;
CREATE TRIGGER keep_documents BEFORE DELETE ON documents
BEGIN SELECT RAISE(ABORT, 'immutable document'); END;
CREATE TRIGGER freeze_documents BEFORE UPDATE ON documents
BEGIN SELECT RAISE(ABORT, 'immutable document'); END;

-- One running number for "what changed since I last looked".
CREATE TABLE changes (seq INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT NOT NULL, at TEXT NOT NULL) STRICT;
CREATE TABLE calls (at TEXT NOT NULL, caller TEXT NOT NULL, seat TEXT NOT NULL, op TEXT, result TEXT NOT NULL) STRICT;
CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;   -- epoch (changes on restore or erase)
CREATE TABLE pointers (trigger TEXT NOT NULL, section TEXT NOT NULL, PRIMARY KEY(trigger, section)) STRICT;

-- Full-text search over current facts and latest documents only.
CREATE VIRTUAL TABLE search USING fts5(ref UNINDEXED, key, body);
PRAGMA user_version = 2;
