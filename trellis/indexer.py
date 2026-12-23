"""Bring the SQLite index in line with the files on disk, touching only what changed."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import db, links
from .code import parse_code
from .config import LANGUAGES, Config
from .markdown import parse_markdown
from .model import Parsed, norm, split_identifier
from .scanner import Sig, Snapshot, scan

TOO_LARGE = "asset:too-large"


@dataclass
class SyncResult:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: int = 0
    touched: int = 0  # stat changed but the content hash did not, so parsing was skipped
    warnings: list[str] = field(default_factory=list)
    seconds: float = 0.0

    @property
    def changed(self) -> bool:
        return bool(self.added or self.updated or self.removed)

    def __str__(self) -> str:
        text = (f"{len(self.added)} added, {len(self.updated)} updated, {len(self.removed)} removed, "
                f"{self.unchanged} unchanged")
        if self.touched:
            text += f" ({self.touched} touched, same content)"
        return f"{text} in {self.seconds * 1000:.0f} ms"


def _language(path: str) -> str | None:
    return LANGUAGES.get(os.path.splitext(path)[1].lower())


class Indexer:
    """Opens its own connection per sync, so it can be used from any thread."""

    def __init__(self, cfg: Config):
        self.cfg = cfg

    def sync(self, *, snapshot: Snapshot | None = None, only: set[str] | None = None,
             rehash: bool = False, rebuild: bool = False) -> SyncResult:
        """Index differences. `only` limits the work to those paths; `rehash` distrusts mtimes."""
        started = time.perf_counter()
        snapshot = snapshot or scan(self.cfg)
        con = db.connect(self.cfg.db_path)
        try:
            # Take the write lock before reading state, so concurrent syncs serialise.
            con.execute("BEGIN IMMEDIATE")
            try:
                if rebuild or not db.is_current(con):
                    db.reset(con)
                    only = None
                result = self._sync(con, snapshot, only, rehash)
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
            if len(result.added) > 200:
                con.execute("INSERT INTO fts(fts) VALUES ('optimize')")
                con.execute("ANALYZE")
        finally:
            con.close()
        result.seconds = time.perf_counter() - started
        return result

    def _sync(self, con: sqlite3.Connection, snap: Snapshot, only: set[str] | None, rehash: bool) -> SyncResult:
        res = SyncResult(warnings=list(snap.warnings))
        known = {r["path"]: r for r in con.execute("SELECT id, path, kind, hash, mtime_ns, size FROM files")}
        dirty_keys: set[str] = set()
        dirty_links: set[int] = set()

        def forget(row: sqlite3.Row) -> None:
            fid = row["id"]
            dirty_keys.update(r[0] for r in con.execute("SELECT key FROM names WHERE file_id = ?", (fid,)))
            dirty_links.update(r[0] for r in con.execute("SELECT id FROM links WHERE dst_id = ?", (fid,)))

        for path, row in known.items():
            if path not in snap.files and snap.covers(path) and (only is None or path in only):
                forget(row)
                con.execute("DELETE FROM fts WHERE rowid = ?", (row["id"],))
                con.execute("DELETE FROM files WHERE id = ?", (row["id"],))
                res.removed.append(path)

        for path, sig in sorted(snap.files.items()):
            if only is not None and path not in only:
                continue
            row = known.get(path)
            # A changed size limit has to take effect even though the file itself did not change.
            limit_moved = row and (row["hash"] == TOO_LARGE) != self._too_large(path, sig)
            if row and not rehash and not limit_moved and (row["mtime_ns"], row["size"]) == sig:
                res.unchanged += 1
                continue
            try:
                parsed, digest = self._read(path, sig, row["hash"] if row else None)
            except FileNotFoundError:
                continue  # deleted since the scan; the next scan removes it
            except OSError as e:
                res.warnings.append(f"{path}: {e.strerror}")
                continue
            if row and row["hash"] == digest:
                con.execute("UPDATE files SET mtime_ns = ?, size = ? WHERE id = ?", (*sig, row["id"]))
                res.unchanged += 1
                res.touched += (row["mtime_ns"], row["size"]) != sig
                continue
            if row:
                forget(row)
            fid = self._store(con, row["id"] if row else None, path, sig, digest, parsed)
            dirty_keys |= links.register_names(con, fid, path, parsed)
            (res.updated if row else res.added).append(path)
            if parsed:
                res.warnings += [f"{path}: {w}" for w in parsed.warnings]

        if res.changed:
            dirty_links.update(r[0] for k in dirty_keys
                               for r in con.execute("SELECT id FROM links WHERE key = ?", (k,)))
            # Links without a target point at their own file and share no key with it.
            own = [r[0] for p in res.added + res.updated for r in con.execute(
                "SELECT l.id FROM links l JOIN files f ON f.id = l.src_id WHERE f.path = ?", (p,))]
            alive = [i for i in dirty_links.union(own)
                     if con.execute("SELECT 1 FROM links WHERE id = ?", (i,)).fetchone()]
            links.resolve(con, alive)
            con.execute("UPDATE meta SET value = value + 1 WHERE key = 'generation'")
        return res

    def _too_large(self, path: str, sig: Sig) -> bool:
        return _language(path) is not None and sig[1] > self.cfg.max_file_size

    def _read(self, path: str, sig: Sig, old_hash: str | None) -> tuple[Parsed | None, str]:
        """Returns (parsed, digest). parsed is None for assets, and when the digest is unchanged."""
        lang = _language(path)
        if lang is None:
            return None, "asset"
        if self._too_large(path, sig):
            return None, TOO_LARGE
        data = Path(self.cfg.root, path).read_bytes()
        if b"\0" in data:
            return None, "asset:binary"
        digest = hashlib.blake2b(data, digest_size=16).hexdigest()
        if digest == old_hash:
            return None, digest
        text = data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
        parsed = parse_markdown(path, text) if lang == "markdown" else parse_code(path, text, lang)
        return parsed, digest

    def _store(self, con: sqlite3.Connection, fid: int | None, path: str, sig: Sig, digest: str,
               p: Parsed | None) -> int:
        values = (path, norm(path), p.kind if p else "asset", p.lang if p else "",
                  p.title if p else os.path.basename(path), p.words if p else 0,
                  json.dumps(p.meta if p else {}, ensure_ascii=False), json.dumps(p.warnings if p else []),
                  digest, *sig)
        if fid is None:
            fid = con.execute("INSERT INTO files(path, path_key, kind, lang, title, words, meta, warnings, hash, "
                              "mtime_ns, size) VALUES (?,?,?,?,?,?,?,?,?,?,?)", values).lastrowid
        else:
            # Keep the id: links from other files stay attached until they are resolved again.
            con.execute("UPDATE files SET path=?, path_key=?, kind=?, lang=?, title=?, words=?, meta=?, warnings=?, "
                        "hash=?, mtime_ns=?, size=? WHERE id=?", (*values, fid))
            for table, col in (("names", "file_id"), ("links", "src_id"), ("tags", "file_id"),
                               ("symbols", "file_id"), ("fts", "rowid")):
                con.execute(f"DELETE FROM {table} WHERE {col} = ?", (fid,))
        if p is None:
            return fid
        con.executemany("INSERT INTO tags(file_id, tag) VALUES (?, ?)", [(fid, t) for t in p.tags])
        con.executemany("INSERT INTO symbols(file_id, kind, name, qualname, line, level, slug) VALUES (?,?,?,?,?,?,?)",
                        [(fid, s.kind, s.name, s.qualname, s.line, s.level, s.slug) for s in p.symbols])
        con.executemany(
            "INSERT INTO links(src_id, target, key, exact, anchor, kind, line, context) VALUES (?,?,?,?,?,?,?,?)",
            [(fid, ln.target, norm(ln.target), ln.exact, ln.anchor, ln.kind, ln.line, ln.context) for ln in p.links])
        names = [s.name for s in p.symbols if s.kind != "block"]
        if p.kind == "code":  # make parseConfig findable by "config"
            names += [split_identifier(n) for n in names]
        title = " ".join([p.title, *p.aliases])
        con.execute("INSERT INTO fts(rowid, title, symbols, body) VALUES (?, ?, ?, ?)",
                    (fid, title, "\n".join(names), p.body))
        return fid
