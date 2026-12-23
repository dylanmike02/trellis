"""Name registration and link resolution.

A loose link such as [[Note]] is matched against the `names` table. In rank order:
note path (any suffix of it), alias, title, other file path, unique code symbol.
Only links whose key is touched by a change are resolved again, which is what makes
incremental indexing equivalent to a rebuild.
"""
from __future__ import annotations

import posixpath
import sqlite3
from typing import Iterable

from .model import Parsed, norm, slugify

PATH, ALIAS, TITLE, OTHER, SYMBOL = range(5)


def path_keys(path: str, *, bare: bool) -> set[str]:
    """a/b/c.md -> c.md, b/c.md, a/b/c.md and, if bare, the same without extension."""
    parts = norm(path).split("/")
    keys = {"/".join(parts[i:]) for i in range(len(parts))}
    if bare:
        keys |= {posixpath.splitext(k)[0] for k in keys}
    return keys


def register_names(con: sqlite3.Connection, file_id: int, path: str, parsed: Parsed | None) -> set[str]:
    note = parsed is not None and parsed.kind == "note"
    rows = {(k, PATH if note else OTHER, None) for k in path_keys(path, bare=note)}
    if note:
        rows |= {(norm(a), ALIAS, None) for a in parsed.aliases}
        rows.add((norm(parsed.title), TITLE, None))
    elif parsed:
        for sid, name, qual in con.execute("SELECT id, name, qualname FROM symbols WHERE file_id = ?", (file_id,)):
            rows |= {(norm(name), SYMBOL, sid), (norm(qual), SYMBOL, sid)}
    rows = {r for r in rows if r[0]}
    con.executemany("INSERT INTO names(key, rank, file_id, symbol_id) VALUES (?, ?, ?, ?)",
                    [(k, rank, file_id, sid) for k, rank, sid in rows])
    return {r[0] for r in rows}


def _lookup(con: sqlite3.Connection, key: str, exact: bool, src: str):
    """Returns (file_id, kind, symbol_id, ambiguous) or None."""
    if exact:
        for candidate in (key, key + ".md", key + ".markdown", key + ".mdx"):
            rows = con.execute("SELECT id, kind FROM files WHERE path_key = ? ORDER BY path",
                               (candidate,)).fetchall()
            if rows:
                return rows[0]["id"], rows[0]["kind"], None, len(rows) > 1
        return None
    rows = con.execute(
        "SELECT n.rank, n.file_id, n.symbol_id, f.path, f.path_key, f.kind FROM names n "
        "JOIN files f ON f.id = n.file_id WHERE n.key = ? "
        "AND n.rank = (SELECT min(rank) FROM names WHERE key = ?)", (key, key)).fetchall()
    if not rows:
        return None
    if rows[0]["rank"] == SYMBOL and len(rows) > 1:
        return None  # guessing between same-named symbols would invent edges
    src_dir = posixpath.dirname(src)

    def preference(r):
        full = r["path_key"] == key or posixpath.splitext(r["path_key"])[0] == key
        return (not full, posixpath.dirname(r["path"]) != src_dir, r["path"].count("/"), r["path"])

    best = min(rows, key=preference)
    unique = len(rows) == 1 or (best["rank"] in (PATH, OTHER) and "/" in key and not preference(best)[0])
    return best["file_id"], best["kind"], best["symbol_id"], not unique


def resolve(con: sqlite3.Connection, link_ids: Iterable[int]) -> None:
    updates = []
    for lid in link_ids:
        ln = con.execute("SELECT l.*, f.path AS src FROM links l JOIN files f ON f.id = l.src_id "
                         "WHERE l.id = ?", (lid,)).fetchone()
        if not ln["target"]:
            hit = (ln["src_id"], "", None, False)
        else:
            hit = _lookup(con, ln["key"], bool(ln["exact"]), ln["src"])
        if hit is None:
            updates.append((None, None, "missing", 0, lid))
            continue
        dst, kind, symbol, ambiguous = hit
        status = "ok"
        if ln["anchor"] and symbol is None and kind != "asset":
            symbol = _anchor(con, dst, ln["anchor"])
            if symbol is None and not _is_line_ref(ln["anchor"]):
                status = "anchor"
        updates.append((dst, symbol, status, int(ambiguous), lid))
    con.executemany("UPDATE links SET dst_id = ?, symbol_id = ?, status = ?, ambiguous = ? WHERE id = ?", updates)


def _is_line_ref(anchor: str) -> bool:
    digits = anchor[1:].replace("-L", "").replace("-", "")
    return anchor[:1] == "L" and digits.isdigit()


def _anchor(con: sqlite3.Connection, file_id: int, anchor: str) -> int | None:
    # "Some Heading" and "some-heading" for headings; "Class.method" or "method" for code.
    for value in dict.fromkeys((anchor.lower(), slugify(anchor))):
        row = con.execute("SELECT id FROM symbols WHERE file_id = ? AND slug = ? ORDER BY line LIMIT 1",
                          (file_id, value)).fetchone()
        if row:
            return row[0]
    row = con.execute("SELECT id FROM symbols WHERE file_id = ? AND lower(name) = lower(?) ORDER BY line LIMIT 1",
                      (file_id, anchor)).fetchone()
    return row[0] if row else None
