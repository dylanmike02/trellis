"""SQLite schema and connections."""
from __future__ import annotations

import sqlite3
from pathlib import Path

# Bump whenever the schema or any parser output changes: old indexes are then rebuilt.
INDEX_VERSION = "1"

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;

-- kind: 'note' | 'code' | 'asset' (known to exist so links to it resolve, but not indexed)
CREATE TABLE files(
  id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, path_key TEXT NOT NULL,
  kind TEXT NOT NULL, lang TEXT NOT NULL, title TEXT NOT NULL, words INTEGER NOT NULL,
  meta TEXT NOT NULL, warnings TEXT NOT NULL,
  hash TEXT NOT NULL, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL);
CREATE INDEX files_path_key ON files(path_key);

CREATE TABLE tags(file_id INTEGER NOT NULL REFERENCES files ON DELETE CASCADE, tag TEXT NOT NULL,
  PRIMARY KEY(tag, file_id)) WITHOUT ROWID;
CREATE INDEX tags_file ON tags(file_id);

CREATE TABLE symbols(
  id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES files ON DELETE CASCADE,
  kind TEXT NOT NULL, name TEXT NOT NULL, qualname TEXT NOT NULL, line INTEGER NOT NULL,
  level INTEGER NOT NULL, slug TEXT NOT NULL);
CREATE INDEX symbols_file ON symbols(file_id, slug);

-- Every name a loose link may use. Lowest rank wins; see links.py.
CREATE TABLE names(key TEXT NOT NULL, rank INTEGER NOT NULL,
  file_id INTEGER NOT NULL REFERENCES files ON DELETE CASCADE,
  symbol_id INTEGER REFERENCES symbols ON DELETE CASCADE);
CREATE INDEX names_key ON names(key, rank);
CREATE INDEX names_file ON names(file_id);
CREATE INDEX names_symbol ON names(symbol_id);

-- status: 'ok' | 'missing' (no such target) | 'anchor' (target exists, heading does not)
CREATE TABLE links(
  id INTEGER PRIMARY KEY, src_id INTEGER NOT NULL REFERENCES files ON DELETE CASCADE,
  target TEXT NOT NULL, key TEXT NOT NULL, exact INTEGER NOT NULL, anchor TEXT NOT NULL,
  kind TEXT NOT NULL, line INTEGER NOT NULL, context TEXT NOT NULL,
  dst_id INTEGER REFERENCES files ON DELETE SET NULL,
  symbol_id INTEGER REFERENCES symbols ON DELETE SET NULL,
  status TEXT NOT NULL DEFAULT 'missing', ambiguous INTEGER NOT NULL DEFAULT 0);
CREATE INDEX links_src ON links(src_id);
CREATE INDEX links_dst ON links(dst_id, src_id);
CREATE INDEX links_key ON links(key);
CREATE INDEX links_symbol ON links(symbol_id);
CREATE INDEX links_status ON links(status) WHERE status != 'ok';

CREATE VIRTUAL TABLE fts USING fts5(title, symbols, body, tokenize = "unicode61 remove_diacritics 2");
"""


def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    if not readonly:
        path.parent.mkdir(exist_ok=True)
        ignore = path.parent / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n")
    con = sqlite3.connect(path, timeout=15, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA synchronous = NORMAL")
    if readonly:
        con.execute("PRAGMA query_only = ON")
    else:
        con.execute("PRAGMA journal_mode = WAL")
    return con


def is_current(con: sqlite3.Connection) -> bool:
    try:
        row = con.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return False
        raise
    return row is not None and row[0] == INDEX_VERSION


def reset(con: sqlite3.Connection) -> None:
    """Drop everything and recreate the schema. Call inside a transaction."""
    for name in ("fts", "links", "names", "symbols", "tags", "files", "meta"):
        con.execute(f"DROP TABLE IF EXISTS {name}")
    for statement in _statements(SCHEMA):
        con.execute(statement)
    con.executemany("INSERT INTO meta VALUES (?, ?)", [("version", INDEX_VERSION), ("generation", "0")])


def _statements(script: str):
    buf = ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            yield buf
            buf = ""


def generation(con: sqlite3.Connection) -> int:
    return int(con.execute("SELECT value FROM meta WHERE key = 'generation'").fetchone()[0])
