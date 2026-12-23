"""Local web UI: a read-only JSON API and one static page, bound to loopback."""
from __future__ import annotations

import json
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import db, graph
from .config import Config
from .query import QueryError, search

WEB = Path(__file__).parent / "web"
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}


def _int(params: dict, key: str, default: int, lo: int, hi: int) -> int:
    try:
        return min(hi, max(lo, int(params.get(key, default))))
    except ValueError:
        raise QueryError(f"'{key}' must be a number") from None


def _status(con: sqlite3.Connection, p: dict) -> dict:
    hub = con.execute("SELECT dst_id, count(DISTINCT src_id) c FROM links l JOIN files f ON f.id = l.dst_id "
                      "WHERE f.kind != 'asset' AND src_id != dst_id GROUP BY dst_id ORDER BY c DESC, dst_id LIMIT 1").fetchone()
    row = (con.execute("SELECT path FROM files WHERE id = ?", (hub[0],)).fetchone() if hub else
           con.execute("SELECT path FROM files WHERE kind != 'asset' ORDER BY kind DESC, path LIMIT 1").fetchone())
    return {"generation": db.generation(con), "stats": graph.stats(con), "start": row["path"] if row else None}


API = {
    "/api/generation": lambda con, p: {"generation": db.generation(con)},
    "/api/status": _status,
    "/api/search": lambda con, p: search(con, p.get("q", ""), limit=_int(p, "limit", 50, 1, 500)),
    "/api/file": lambda con, p: graph.details(con, p.get("path", "")),
    "/api/graph": lambda con, p: graph.Graph(
        con, tags=p.get("tags") == "1", symbols=p.get("symbols") == "1", broken=p.get("broken", "1") == "1",
    ).neighborhood(p.get("path", ""), _int(p, "depth", 1, 0, 5), _int(p, "limit", 150, 1, 500)),
}


class Handler(BaseHTTPRequestHandler):
    server: "Server"
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        # A page on another site can point its own hostname at 127.0.0.1 (DNS rebinding);
        # refusing foreign Host headers keeps it from reading the notes.
        if self.headers.get("Host", "").lower() not in self.server.allowed_hosts:
            return self._json(403, {"error": "unexpected Host header"})
        url = urlsplit(self.path)
        if url.path in STATIC:
            name, mime = STATIC[url.path]
            return self._send(200, (WEB / name).read_bytes(), mime)
        if url.path not in API:
            return self._json(404, {"error": "not found"})
        params = {k: v[-1] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
        con = None
        try:
            con = db.connect(self.server.cfg.db_path, readonly=True)
            con.execute("BEGIN")  # one consistent snapshot for all queries of this request
            self._json(200, API[url.path](con, params))
        except QueryError as e:
            self._json(400, {"error": str(e)})
        except graph.NotFound as e:
            self._json(404, {"error": str(e)})
        except sqlite3.Error as e:
            print(f"trellis: {self.path}: {e}", file=sys.stderr)
            self._json(500, {"error": f"index error: {e}"})
        finally:
            if con:
                con.close()

    def _json(self, status: int, data: dict) -> None:
        # Undecodable bytes in a URL parse to lone surrogates; never let them break the reply.
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8", "replace"), "application/json")

    def _send(self, status: int, body: bytes, mime: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{mime}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cfg: Config, port: int):
        super().__init__(("127.0.0.1", port), Handler)
        self.cfg = cfg
        port = self.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.url = f"http://127.0.0.1:{port}/"
