"""Read-side view of the index as a directed graph, plus per-file detail and exports."""
from __future__ import annotations

import json
import sqlite3
from collections import deque
from xml.sax.saxutils import escape, quoteattr

from .model import norm
from .query import BACKLINKS, ORPHAN, compile_query

# Node ids: "f:<path>", "s:<path>#<slug>", "t:<tag>", "x:<missing target>"


class NotFound(LookupError):
    pass


def find_file(con: sqlite3.Connection, name: str) -> sqlite3.Row:
    """Look a file up by exact path, else by any unambiguous name a link could use."""
    row = con.execute("SELECT * FROM files WHERE path = ? AND kind != 'asset'", (name.removeprefix("./"),)).fetchone()
    if row:
        return row
    rows = con.execute("SELECT f.*, min(n.rank) AS r FROM names n JOIN files f ON f.id = n.file_id WHERE n.key = ? "
                       "AND f.kind != 'asset' GROUP BY f.id ORDER BY r, f.path", (norm(name),)).fetchall()
    rows = [r for r in rows if r["r"] == rows[0]["r"]]
    if not rows:
        raise NotFound(f"no file named '{name}' in the index")
    if len(rows) > 1:
        raise NotFound(f"'{name}' is ambiguous: {', '.join(r['path'] for r in rows[:8])}")
    return rows[0]


class Graph:
    def __init__(self, con: sqlite3.Connection, *, tags: bool = False, symbols: bool = False, broken: bool = True):
        self.con, self.tags, self.symbols, self.broken = con, tags, symbols, broken
        self.nodes: dict[str, dict] = {}

    def file_node(self, row: sqlite3.Row) -> str:
        nid = "f:" + row["path"]
        if nid not in self.nodes:
            count = self.con.execute(f"SELECT {BACKLINKS} FROM files f WHERE f.id = ?", (row["id"],)).fetchone()[0]
            self.nodes[nid] = {"id": nid, "type": row["kind"], "label": row["title"], "path": row["path"],
                               "backlinks": count, "_id": row["id"]}
        return nid

    def _symbol_node(self, path: str, row: sqlite3.Row) -> str:
        nid = f"s:{path}#{row['slug']}"
        self.nodes.setdefault(nid, {"id": nid, "type": "symbol", "label": row["name"], "path": path,
                                    "symbol": row["kind"], "line": row["line"], "_id": row["id"], "_file": row["file_id"]})
        return nid

    def _tag_node(self, tag: str) -> str:
        nid = "t:" + tag
        self.nodes.setdefault(nid, {"id": nid, "type": "tag", "label": "#" + tag})
        return nid

    def _file(self, fid: int) -> sqlite3.Row:
        return self.con.execute("SELECT id, path, kind, title FROM files WHERE id = ?", (fid,)).fetchone()

    def _link_edge(self, r: sqlite3.Row) -> tuple[str, str, str] | None:
        """Edge for one row of `links`, or None if the current options hide it."""
        src = self.file_node(self._file(r["src_id"]))
        if r["dst_id"] is None:
            if not self.broken:
                return None
            nid = "x:" + r["key"]
            self.nodes.setdefault(nid, {"id": nid, "type": "broken", "label": r["target"]})
            return src, nid, "link"
        file = self._file(r["dst_id"])
        if file["kind"] == "asset":
            return None
        if self.symbols and r["symbol_id"] is not None:
            sym = self.con.execute("SELECT * FROM symbols WHERE id = ?", (r["symbol_id"],)).fetchone()
            if sym["kind"] != "block":
                return src, self._symbol_node(file["path"], sym), "link"
        return None if r["src_id"] == r["dst_id"] else (src, self.file_node(file), "link")

    def edges(self, nid: str, cap: int = -1) -> set[tuple[str, str, str]]:
        """All edges touching a node, in both directions; registers the nodes at the far ends."""
        node, con = self.nodes[nid], self.con
        out: set = set()
        if node["type"] in ("note", "code"):
            fid = node["_id"]
            rows = con.execute("SELECT * FROM links WHERE src_id = ? UNION SELECT * FROM links WHERE dst_id = ? "
                               "ORDER BY id LIMIT ?", (fid, fid, cap)).fetchall()
            out.update(self._link_edge(r) for r in rows)
            if self.tags:
                out.update((nid, self._tag_node(t[0]), "tag") for t in
                           con.execute("SELECT tag FROM tags WHERE file_id = ? ORDER BY tag", (fid,)).fetchall())
            if self.symbols:
                out.update((nid, self._symbol_node(node["path"], s), "contains") for s in con.execute(
                    "SELECT * FROM symbols WHERE file_id = ? AND kind != 'block' ORDER BY line LIMIT ?", (fid, cap)).fetchall())
        elif node["type"] == "tag":
            out.update((self.file_node(f), nid, "tag") for f in con.execute(
                "SELECT f.* FROM tags t JOIN files f ON f.id = t.file_id WHERE t.tag = ? ORDER BY f.path LIMIT ?",
                (nid[2:], cap)).fetchall())
        elif node["type"] == "symbol":
            out.add((self.file_node(self._file(node["_file"])), nid, "contains"))
            out.update(self._link_edge(r) for r in con.execute(
                "SELECT * FROM links WHERE symbol_id = ? ORDER BY id LIMIT ?", (node["_id"], cap)).fetchall())
        else:
            out.update(self._link_edge(r) for r in con.execute(
                "SELECT * FROM links WHERE key = ? AND dst_id IS NULL ORDER BY id LIMIT ?", (nid[2:], cap)).fetchall())
        # Edges of a file include links into its symbols, which then do not touch the file itself.
        return {e for e in out if e}

    def neighborhood(self, path: str, depth: int = 1, limit: int = 200) -> dict:
        """Breadth-first from one file, following links in both directions."""
        start = self.file_node(find_file(self.con, path))
        dist = {start: 0}
        queue, edges, truncated = deque([start]), set(), False
        while queue:
            nid = queue.popleft()
            near = self.edges(nid, limit * 4)
            edges |= near
            if dist[nid] >= depth:
                continue
            found = {n for e in near for n in e[:2]} - dist.keys()
            for other in sorted(found, key=lambda n: (-self.nodes[n].get("backlinks", 0), n)):
                if len(dist) >= limit:
                    truncated = True
                    break
                dist[other] = dist[nid] + 1
                queue.append(other)
        for nid, d in dist.items():
            self.nodes[nid]["distance"] = d
        return {"center": start, "truncated": truncated, **self._result(dist, edges)}

    def everything(self, query: str = "") -> dict:
        """The whole graph, or the part spanned by files matching a query."""
        c = compile_query(query)
        rows = self.con.execute(f"SELECT f.* FROM files f WHERE f.kind != 'asset' AND ({c.where}) ORDER BY f.path",
                                c.params).fetchall()
        files = [self.file_node(r) for r in rows]
        edges: set = set()
        for nid in files:
            edges |= self.edges(nid)
        ends = {n for e in edges for n in e[:2]}
        owned = {n for n in ends if self.nodes[n]["type"] in ("tag", "broken")
                 or (self.nodes[n]["type"] == "symbol" and "f:" + self.nodes[n]["path"] in set(files))}
        return self._result(set(files) | owned, edges)

    def _result(self, keep, edges) -> dict:
        nodes = [{k: v for k, v in self.nodes[n].items() if k[0] != "_"} for n in keep]
        return {"nodes": nodes, "edges": [{"source": s, "target": t, "type": k} for s, t, k in sorted(edges)
                                          if s in keep and t in keep]}


def details(con: sqlite3.Connection, name: str) -> dict:
    f = find_file(con, name)
    fid = f["id"]
    q = lambda sql: [dict(r) for r in con.execute(sql, (fid,))]
    body = con.execute("SELECT body FROM fts WHERE rowid = ?", (fid,)).fetchone()[0]
    return {
        "path": f["path"], "title": f["title"], "kind": f["kind"], "lang": f["lang"], "words": f["words"],
        "meta": json.loads(f["meta"]), "warnings": json.loads(f["warnings"]),
        "tags": [r["tag"] for r in q("SELECT tag FROM tags WHERE file_id = ? ORDER BY tag")],
        "symbols": q("SELECT kind, name, qualname, line, level FROM symbols WHERE file_id = ? AND kind != 'block' ORDER BY line"),
        "backlinks": q("SELECT f.path, f.title, l.line, l.anchor, l.context FROM links l JOIN files f ON f.id = l.src_id "
                       "WHERE l.dst_id = ? AND l.src_id != l.dst_id ORDER BY f.path, l.line"),
        "outlinks": q("SELECT l.target, l.anchor, l.line, l.status, l.ambiguous, f.path, f.title, f.kind FROM links l "
                      "LEFT JOIN files f ON f.id = l.dst_id WHERE l.src_id = ? ORDER BY l.line, l.id"),
        "body": body,
    }


def orphans(con: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in con.execute(f"SELECT f.path, f.title FROM files f WHERE {ORPHAN} ORDER BY f.path")]


def broken_links(con: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT f.path, l.line, l.target, l.anchor, l.status, l.context FROM links l JOIN files f ON f.id = l.src_id "
        "WHERE l.status != 'ok' ORDER BY f.path, l.line, l.id")]


def tag_counts(con: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in con.execute("SELECT tag, count(*) AS count FROM tags GROUP BY tag ORDER BY count DESC, tag")]


def stats(con: sqlite3.Connection) -> dict:
    one = lambda sql: con.execute(sql).fetchone()[0]
    return {
        "notes": one("SELECT count(*) FROM files WHERE kind = 'note'"),
        "code": one("SELECT count(*) FROM files WHERE kind = 'code'"),
        "links": one("SELECT count(*) FROM links"),
        "broken": one("SELECT count(*) FROM links WHERE status != 'ok'"),
        "ambiguous": one("SELECT count(*) FROM links WHERE ambiguous"),
        "tags": one("SELECT count(DISTINCT tag) FROM tags"),
        "symbols": one("SELECT count(*) FROM symbols WHERE kind != 'block'"),
        "orphans": one(f"SELECT count(*) FROM files f WHERE {ORPHAN}"),
        "warnings": one("SELECT count(*) FROM files WHERE warnings != '[]'"),
    }


def to_dot(g: dict) -> str:
    q = lambda s: json.dumps(s, ensure_ascii=False)
    shape = {"note": "ellipse", "code": "box", "tag": "diamond", "symbol": "plaintext", "broken": "ellipse"}
    lines = ["digraph trellis {"]
    for n in g["nodes"]:
        style = ", style=dashed" if n["type"] == "broken" else ""
        lines.append(f"  {q(n['id'])} [label={q(n['label'])}, shape={shape[n['type']]}{style}];")
    lines += [f"  {q(e['source'])} -> {q(e['target'])} [class={q(e['type'])}];" for e in g["edges"]]
    return "\n".join([*lines, "}"]) + "\n"


def to_graphml(g: dict) -> str:
    clean = lambda s: "".join(ch for ch in s if ch >= " " or ch in "\t\n")
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">',
           *(f'  <key id="{k}" for="{t}" attr.name="{k}" attr.type="string"/>'
             for k, t in (("label", "node"), ("type", "node"), ("path", "node"), ("relation", "edge"))),
           '  <graph edgedefault="directed">']
    for n in g["nodes"]:
        data = "".join(f'<data key="{k}">{escape(clean(n[k]))}</data>' for k in ("label", "type", "path") if k in n)
        out.append(f"    <node id={quoteattr(clean(n['id']))}>{data}</node>")
    for e in g["edges"]:
        out.append(f"    <edge source={quoteattr(clean(e['source']))} target={quoteattr(clean(e['target']))}>"
                   f'<data key="relation">{e["type"]}</data></edge>')
    return "\n".join([*out, "  </graph>", "</graphml>"]) + "\n"


EXPORTS = {"json": lambda g: json.dumps(g, ensure_ascii=False, indent=2) + "\n", "dot": to_dot, "graphml": to_graphml}
