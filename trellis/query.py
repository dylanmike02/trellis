"""The query language: parse to a tree, compile to one parameterised SQL condition.

    tag:rust AND backlinks>2
    "borrow checker" (kind:note OR lang:rust) -path:archive/*
    meta.status:draft modified>=2024-01-01
"""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from .model import norm


class QueryError(ValueError):
    pass


BACKLINKS = "(SELECT count(DISTINCT src_id) FROM links WHERE dst_id = f.id AND src_id != f.id)"
OUTLINKS = "(SELECT count(DISTINCT dst_id) FROM links WHERE src_id = f.id AND dst_id != f.id)"
LINKED = ("(EXISTS (SELECT 1 FROM links l JOIN files o ON o.id = l.dst_id WHERE l.src_id = f.id AND l.dst_id != f.id "
          "AND o.kind != 'asset') OR EXISTS (SELECT 1 FROM links WHERE dst_id = f.id AND src_id != f.id))")
ORPHAN = f"(f.kind = 'note' AND NOT {LINKED})"
BROKEN = "EXISTS (SELECT 1 FROM links WHERE src_id = f.id AND status != 'ok')"

NUMBERS = {"backlinks": BACKLINKS, "outlinks": OUTLINKS, "words": "f.words", "size": "f.size"}
FTS_COLUMNS = {"title": "title", "symbol": "symbols", "heading": "symbols", "body": "body"}
TEXT_FIELDS = ("tag", "path", "title", "heading", "symbol", "body", "kind", "lang", "links", "linkedby", "is")
IS = {"orphan": ORPHAN, "broken": BROKEN, "untagged": "NOT EXISTS (SELECT 1 FROM tags WHERE file_id = f.id)"}
MAX_TERMS, MAX_DEPTH = 100, 40

TOKEN_RE = re.compile(r"""
    (?P<space>\s+)
  | (?P<paren>[()])
  | (?P<neg>-)(?=[^\s)])
  | (?P<field>[A-Za-z][\w-]*(?:\.[\w-]+)*)(?P<op>!=|>=|<=|:|=|>|<)
  | "(?P<phrase>(?:[^"\\]|\\.)*)"(?P<pstar>\*?)
  | (?P<word>[^\s()"]+)
""", re.X)
VALUE_RE = re.compile(r'\s*(?:"((?:[^"\\]|\\.)*)"|([^\s()"]+))')


@dataclass
class Compiled:
    where: str
    params: list
    rank: str  # FTS expression of all non-negated text terms, "" if there are none


def _unescape(s: str) -> str:
    return re.sub(r"\\(.)", r"\1", s)


def _fts(text: str, column: str = "", prefix: bool = False) -> str:
    text = text.replace("\0", "").replace('"', '""')
    return (f"{{{column}}} : " if column else "") + f'"{text}"' + ("*" if prefix else "")


def _tokens(q: str) -> list[tuple]:
    out, i = [], 0
    while i < len(q):
        m = TOKEN_RE.match(q, i)
        if not m:
            raise QueryError(f'unbalanced quote at position {i + 1}')
        i = m.end()
        if m["space"]:
            continue
        if m["paren"]:
            out.append((m["paren"],))
        elif m["neg"]:
            out.append(("NOT",))
        elif m["field"]:
            v = VALUE_RE.match(q, i)
            if not v:
                raise QueryError(f"'{m['field']}{m['op']}' needs a value")
            i = v.end()
            quoted = v[1] is not None
            out.append(("field", m["field"], m["op"], _unescape(v[1]) if quoted else v[2], quoted))
        elif m["phrase"] is not None:
            out.append(("text", _unescape(m["phrase"]), bool(m["pstar"])))
        elif m["word"] in ("AND", "OR", "NOT"):
            out.append((m["word"],))
        else:
            word = m["word"]
            out.append(("text", word.rstrip("*"), word.endswith("*")))
    return out


class _Parser:
    def __init__(self, q: str):
        self.toks = _tokens(q)
        self.pos = self.depth = 0
        self.params: list = []
        self.rank: list[str] = []
        self.negated = False
        if sum(t[0] in ("text", "field") for t in self.toks) > MAX_TERMS:
            raise QueryError(f"too many terms (limit {MAX_TERMS})")

    def peek(self) -> str:
        return self.toks[self.pos][0] if self.pos < len(self.toks) else ""

    def parse(self) -> str:
        if not self.toks:
            return "1"
        sql = self.any_of()
        if self.peek():
            raise QueryError(f"unexpected '{self.peek()}'")
        return sql

    def any_of(self) -> str:
        parts = [self.all_of()]
        while self.peek() == "OR":
            self.pos += 1
            parts.append(self.all_of())
        return parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"

    def all_of(self) -> str:
        parts = [self.unary()]
        while self.peek() not in ("", ")", "OR"):
            if self.peek() == "AND":
                self.pos += 1
            parts.append(self.unary())
        return parts[0] if len(parts) == 1 else "(" + " AND ".join(parts) + ")"

    def unary(self) -> str:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise QueryError("query is nested too deeply")
        try:
            kind = self.peek()
            if kind in ("", ")", "AND", "OR"):
                raise QueryError(f"expected a search term before '{kind}'" if kind
                                 else "query ends where a search term is expected")
            tok = self.toks[self.pos]
            self.pos += 1
            if kind == "NOT":
                self.negated = not self.negated
                sql = self.unary()
                self.negated = not self.negated
                return f"NOT coalesce({sql}, 0)"
            if kind == "(":
                sql = self.any_of()
                if self.peek() != ")":
                    raise QueryError("missing ')'")
                self.pos += 1
                return sql
            if kind == "text":
                return self.text(_fts(tok[1], "", tok[2]))
            return self.field(*tok[1:])
        finally:
            self.depth -= 1

    def bind(self, sql: str, *params) -> str:
        self.params += params
        return sql

    def text(self, expr: str) -> str:
        if not self.negated:
            self.rank.append(expr)
        return self.bind("f.id IN (SELECT rowid FROM fts WHERE fts MATCH ?)", expr)

    def field(self, name: str, op: str, value: str, quoted: bool) -> str:
        key = name.lower()
        if key in NUMBERS:
            try:
                number = int(value)
                if abs(number) >= 2**63:
                    raise ValueError
            except ValueError:
                raise QueryError(f"'{name}' compares with a whole number, not '{value}'") from None
            return self.bind(f"{NUMBERS[key]} {'=' if op == ':' else op} ?", number)
        if key == "modified":
            return self.modified(op, value)
        if key.startswith("meta."):
            return self.meta(name[5:], op, value)
        if key not in TEXT_FIELDS:
            known = ", ".join([*TEXT_FIELDS, *NUMBERS, "modified", "meta.<key>"])
            raise QueryError(f"unknown field '{name}'. Fields: {known}. "
                             f"To search for this text literally, put it in quotes")
        if op not in (":", "=", "!="):
            raise QueryError(f"'{name}' does not support '{op}'")
        if op == "!=":
            self.negated = not self.negated
            sql = self.match(key, value, quoted)
            self.negated = not self.negated
            return f"NOT {sql}"
        return self.match(key, value, quoted)

    def match(self, key: str, value: str, quoted: bool) -> str:
        if key in FTS_COLUMNS:
            prefix = not quoted and value.endswith("*")
            return self.text(_fts(value.rstrip("*") if prefix else value, FTS_COLUMNS[key], prefix))
        if key == "tag":
            tag = value.lstrip("#").strip("/").lower()
            if "*" in tag:
                return self.bind("f.id IN (SELECT file_id FROM tags WHERE tag GLOB ?)", tag.replace("[", "[[]"))
            # tag:rust also covers nested tags such as rust/async ('0' is the character after '/').
            return self.bind("f.id IN (SELECT file_id FROM tags WHERE tag = ? OR (tag > ? AND tag < ?))",
                             tag, tag + "/", tag + "0")
        if key == "path":
            pattern = norm(value).replace("[", "[[]")
            return self.bind("f.path_key GLOB ?", pattern if re.search(r"[*?]", pattern) else f"*{pattern}*")
        if key == "kind":
            if value.lower() not in ("note", "code"):
                raise QueryError("kind is either 'note' or 'code'")
            return self.bind("f.kind = ?", value.lower())
        if key == "lang":
            return self.bind("f.lang = ?", value.lower())
        if key == "is":
            if value.lower() not in IS:
                raise QueryError(f"'is:' accepts {', '.join(IS)}")
            return IS[value.lower()]
        # links:X = files that link to X; linkedby:X = files X links to.
        named = "(SELECT file_id FROM names WHERE key = ? AND symbol_id IS NULL)"
        if key == "links":
            return self.bind(f"f.id IN (SELECT src_id FROM links WHERE dst_id IN {named} AND src_id != dst_id)",
                             norm(value))
        return self.bind(f"f.id IN (SELECT dst_id FROM links WHERE src_id IN {named} AND src_id != dst_id)",
                         norm(value))

    def modified(self, op: str, value: str) -> str:
        try:
            if m := re.fullmatch(r"(\d{1,5})([hdw])", value):
                unit = {"h": "hours", "d": "days", "w": "weeks"}[m[2]]
                start = datetime.now() - timedelta(**{unit: int(m[1])})
                end = start
                if op in (":", "="):  # modified:7d means "within the last 7 days"
                    op = ">="
            else:
                start = datetime.fromisoformat(value)
                end = start + timedelta(days=1) if len(value) == 10 else start + timedelta(seconds=1)
            # Clamped to what SQLite can store; dates that far out compare the same anyway.
            lo, hi = (max(-2**63, min(2**63 - 1, int(t.timestamp()) * 10**9)) for t in (start, end))
        except (ValueError, OverflowError, OSError):
            raise QueryError(f"'modified' takes a date (2024-01-31) or an age (12h, 7d, 4w), not '{value}'") from None
        # A date names a whole day: > means after it ends, <= includes it.
        if op in (":", "="):
            return self.bind("(f.mtime_ns >= ? AND f.mtime_ns < ?)", lo, hi)
        if op == "!=":
            return self.bind("(f.mtime_ns < ? OR f.mtime_ns >= ?)", lo, hi)
        return self.bind(f"f.mtime_ns {'>=' if op in ('>', '>=') else '<'} ?", hi if op in (">", "<=") else lo)

    def meta(self, key: str, op: str, value: str) -> str:
        """Compare a frontmatter value; list values match if any element does."""
        params: list = ["$." + ".".join(f'"{part}"' for part in key.split("."))]
        if op in (":", "=", "!="):
            cond = "lower(CASE j.type WHEN 'true' THEN 'true' WHEN 'false' THEN 'false' ELSE j.value END) = lower(?)"
            params.append(value)
        else:
            try:
                params.append(float(value))
                cond = f"j.type IN ('integer', 'real') AND j.value {op} ?"
            except ValueError:  # ISO dates and other strings order lexically
                params.append(value)
                cond = f"j.type = 'text' AND j.value {op} ?"
        sql = f"EXISTS (SELECT 1 FROM json_each(f.meta, ?) j WHERE {cond})"
        return self.bind(f"NOT {sql}" if op == "!=" else sql, *params)


def compile_query(q: str) -> Compiled:
    parser = _Parser(q)
    where = parser.parse()
    return Compiled(where, parser.params, " OR ".join(dict.fromkeys(parser.rank)))


SORTS = {"relevance": "rank, backlinks DESC, path", "path": "path", "modified": "mtime_ns DESC, path",
         "backlinks": "backlinks DESC, path"}


def search(con: sqlite3.Connection, q: str, *, limit: int = 50, sort: str = "relevance") -> dict:
    """Returns {total, results}; each result has path, title, kind, lang, tags, backlinks, snippet."""
    started = time.perf_counter()
    c = compile_query(q)
    ranks = ("WITH r AS MATERIALIZED (SELECT rowid AS id, bm25(fts, 10.0, 4.0, 1.0) AS rank FROM fts WHERE fts MATCH ?) "
             if c.rank else "WITH r(id, rank) AS (SELECT NULL, NULL WHERE 0) ")
    rank_params = [c.rank] if c.rank else []
    rows = con.execute(
        f"{ranks} SELECT f.id, f.path, f.title, f.kind, f.lang, f.mtime_ns, coalesce(r.rank, 0) AS rank, "
        f"{BACKLINKS} AS backlinks, count(*) OVER () AS total "
        f"FROM files f LEFT JOIN r ON r.id = f.id WHERE f.kind != 'asset' AND ({c.where}) "
        f"ORDER BY {SORTS[sort]} LIMIT ?", [*rank_params, *c.params, limit]).fetchall()
    snippets = {}
    if c.rank and rows:
        marks = ",".join("?" * len(rows))
        # \x02 and \x03 delimit matches; each front end renders them its own way.
        snippets = dict(con.execute(
            "SELECT rowid, snippet(fts, -1, char(2), char(3), '…', 16) FROM fts "
            f"WHERE fts MATCH ? AND rowid IN ({marks})", [c.rank, *(r["id"] for r in rows)]).fetchall())
    results = [{
        "path": r["path"], "title": r["title"], "kind": r["kind"], "lang": r["lang"], "backlinks": r["backlinks"],
        "tags": [t[0] for t in con.execute("SELECT tag FROM tags WHERE file_id = ? ORDER BY tag", (r["id"],))],
        "snippet": " ".join(snippets.get(r["id"], "").split()),
    } for r in rows]
    return {"total": rows[0]["total"] if rows else 0, "results": results,
            "ms": round((time.perf_counter() - started) * 1000, 1)}
