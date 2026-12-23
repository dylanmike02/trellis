"""Command line interface."""
from __future__ import annotations

import argparse
import json
import os
import signal
import sqlite3
import sys
import threading
from pathlib import Path

from . import __doc__ as ABOUT
from . import db, graph
from .config import Config, ConfigError, find_root
from .indexer import Indexer, SyncResult
from .query import SORTS, QueryError, search
from .server import Server
from .watcher import Watcher

QUERY_HELP = """\
query syntax:
  word  "exact phrase"  pre*        full text (title, symbols, body)
  AND  OR  NOT  -term  ( )          adjacent terms are ANDed; operators are upper case
  tag:rust                          also matches nested tags such as rust/async
  title: heading: symbol: body:     full text in one part of a file
  path:src/*  kind:note|code  lang:python
  links:NOTE  linkedby:NOTE         files linking to / linked from NOTE
  is:orphan  is:broken  is:untagged
  backlinks>2  outlinks=0  words>=500  size<1000
  modified>2024-01-31  modified:7d  meta.status:draft  meta.priority>=2

  trellis search 'tag:rust AND backlinks>2'
  trellis search '"borrow checker" -path:archive/*'
"""


def say(text: str) -> None:
    print(text, flush=True)


def warn(text: str) -> None:
    print(f"trellis: {text}", file=sys.stderr, flush=True)


def dump(data) -> None:
    say(json.dumps(data, ensure_ascii=False, indent=2))


def highlight(snippet: str) -> str:
    on, off = ("\x1b[1m", "\x1b[0m") if sys.stdout.isatty() and "NO_COLOR" not in os.environ else ("", "")
    return snippet.replace("\x02", on).replace("\x03", off)


def report(result: SyncResult, *, verbose: bool = False) -> None:
    for w in result.warnings:
        warn(w)
    if verbose:
        for mark, paths in (("+", result.added), ("~", result.updated), ("-", result.removed)):
            for p in paths:
                say(f"  {mark} {p}")
    say(str(result))


def cmd_index(cfg: Config, args) -> int:
    report(Indexer(cfg).sync(rehash=args.rehash, rebuild=args.rebuild), verbose=args.verbose)
    return 0


def _watcher(cfg: Config, args) -> Watcher:
    return Watcher(Indexer(cfg), interval=args.interval, quiet=args.debounce / 1000,
                   on_sync=lambda r: report(r, verbose=len(r.added) < 50) if r.changed or r.warnings else None,
                   on_error=lambda e: warn(f"sync failed, will retry: {e}"))


def _run_until_signal(run) -> None:
    def interrupt(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    try:
        run()
    except KeyboardInterrupt:
        pass


def cmd_watch(cfg: Config, args) -> int:
    say(f"Watching {cfg.root} (Ctrl-C to stop)")
    stop = threading.Event()
    _run_until_signal(lambda: _watcher(cfg, args).run(stop))
    return 0


def cmd_serve(cfg: Config, args) -> int:
    try:
        server = Server(cfg, args.port)
    except OSError as e:
        warn(f"cannot listen on port {args.port}: {e.strerror}")
        return 2
    report(Indexer(cfg).sync())
    say(f"Serving {cfg.root} at {server.url} (Ctrl-C to stop)")
    stop = threading.Event()
    if not args.no_watch:
        threading.Thread(target=_watcher(cfg, args).run, args=(stop,), daemon=True).start()
    _run_until_signal(server.serve_forever)
    stop.set()
    server.server_close()
    return 0


def cmd_search(con: sqlite3.Connection, args) -> int:
    # Joined so that both `search 'a b'` and `search a b` work.
    found = search(con, " ".join(args.query), limit=args.limit, sort=args.sort)
    if args.json:
        for r in found["results"]:
            r["snippet"] = r["snippet"].replace("\x02", "").replace("\x03", "")
        dump(found)
    else:
        for r in found["results"]:
            tags = "".join(f" #{t}" for t in r["tags"])
            title = "" if r["title"] == os.path.basename(r["path"]) else f"  {r['title']}"
            say(f"{r['path']}{title}  [{r['backlinks']} backlinks]{tags}")
            if r["snippet"]:
                say(f"    {highlight(r['snippet'])}")
        shown = len(found["results"])
        say(f"{found['total']} result(s)" + (f", showing {shown}" if shown < found["total"] else ""))
    return 0


def cmd_show(con: sqlite3.Connection, args) -> int:
    d = graph.details(con, args.file)
    if args.json:
        dump(d)
        return 0
    say(f"{d['title']}\n{d['path']}  ({d['lang']}, {d['words']} words)")
    if d["tags"]:
        say("tags: " + " ".join("#" + t for t in d["tags"]))
    for k, v in d["meta"].items():
        if k.lower() not in ("tags", "tag", "title"):
            say(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}")
    for w in d["warnings"]:
        say(f"warning: {w}")
    if d["symbols"]:
        say("\noutline")
        for s in d["symbols"]:
            kind = "" if s["kind"] == "heading" else s["kind"] + " "
            say(f"  {s['line']:>5}  {'  ' * (s['level'] - 1)}{kind}{s['name']}")
    if d["outlinks"]:
        say("\nlinks to")
        for ln in d["outlinks"]:
            note = {"missing": "  (broken)", "anchor": "  (no such heading)"}.get(ln["status"], "")
            anchor = f"#{ln['anchor']}" if ln["anchor"] else ""
            say(f"  {ln['line']:>5}  {ln['path'] or ln['target']}{anchor}{note}{'  (ambiguous)' if ln['ambiguous'] else ''}")
    say(f"\nbacklinks ({len({b['path'] for b in d['backlinks']})})")
    for b in d["backlinks"]:
        say(f"  {b['path']}:{b['line']}  {b['context']}")
    return 0


def cmd_neighbors(con: sqlite3.Connection, args) -> int:
    g = graph.Graph(con, tags=args.tags, symbols=args.symbols).neighborhood(args.file, args.depth, args.limit)
    if args.json:
        dump(g)
        return 0
    for n in sorted(g["nodes"], key=lambda n: (n["distance"], n["type"], n["id"])):
        say(f"{'  ' * n['distance']}{n['type']:<7}{n['label']}" + (f"  ({n['path']})" if "path" in n else ""))
    say(f"{len(g['nodes'])} nodes, {len(g['edges'])} edges" + (" (truncated, raise --limit)" if g["truncated"] else ""))
    return 0


def cmd_orphans(con: sqlite3.Connection, args) -> int:
    rows = graph.orphans(con)
    if args.json:
        dump(rows)
    else:
        for r in rows:
            say(f"{r['path']}  {r['title']}")
        say(f"{len(rows)} orphan note(s)")
    return 0


def cmd_broken(con: sqlite3.Connection, args) -> int:
    rows = graph.broken_links(con)
    if args.json:
        dump(rows)
    else:
        for r in rows:
            anchor = f"#{r['anchor']}" if r["anchor"] else ""
            reason = "no such heading" if r["status"] == "anchor" else "no such file"
            say(f"{r['path']}:{r['line']}  {r['target']}{anchor}  ({reason})")
        say(f"{len(rows)} broken link(s)")
    return 1 if rows and args.check else 0


def cmd_tags(con: sqlite3.Connection, args) -> int:
    rows = graph.tag_counts(con)
    if args.json:
        dump(rows)
    else:
        for r in rows:
            say(f"{r['count']:>5}  #{r['tag']}")
    return 0


def cmd_stats(con: sqlite3.Connection, args) -> int:
    data = graph.stats(con)
    if args.json:
        dump(data)
    else:
        for k, v in data.items():
            say(f"{k:<10}{v:>8}")
    return 0


def cmd_export(con: sqlite3.Connection, args) -> int:
    g = graph.Graph(con, tags=args.tags, symbols=args.symbols)
    data = g.neighborhood(args.around, args.depth, args.limit) if args.around else g.everything(args.query)
    text = graph.EXPORTS[args.format](data)
    if args.output == "-":
        sys.stdout.write(text)
    else:
        Path(args.output).write_text(text, "utf-8")
        warn(f"wrote {len(data['nodes'])} nodes, {len(data['edges'])} edges to {args.output}")
    return 0


def _positive(kind, minimum):
    def parse(text: str):
        value = kind(text)
        if not value >= minimum:
            raise argparse.ArgumentTypeError(f"must be at least {minimum}")
        return value
    parse.__name__ = kind.__name__
    return parse


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="trellis", description=ABOUT)
    ap.add_argument("-C", "--root", type=Path, help="vault directory (default: nearest vault above the current directory)")
    sub = ap.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, func, help: str, *, reads: bool = True, **kw) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help, description=help, **kw)
        p.set_defaults(func=func, reads=reads)
        if reads:
            p.add_argument("--no-sync", action="store_true", help="query the index as it is, without updating it first")
            if name != "export":
                p.add_argument("--json", action="store_true", help="machine-readable output")
        return p

    p = command("index", cmd_index, "update the index", reads=False)
    p.add_argument("--rehash", action="store_true", help="compare content even where size and mtime are unchanged")
    p.add_argument("--rebuild", action="store_true", help="discard the index and start over")
    p.add_argument("-v", "--verbose", action="store_true", help="list changed files")

    for name, func, text in (("watch", cmd_watch, "keep the index up to date until stopped"),
                             ("serve", cmd_serve, "run the local web UI (and watch for changes)")):
        p = command(name, func, text, reads=False)
        p.add_argument("--interval", type=_positive(float, 0.05), default=1.0, help="seconds between scans (default 1)")
        p.add_argument("--debounce", type=_positive(int, 0), default=400, metavar="MS",
                       help="index a file once it has been quiet this long (default 400)")
        if name == "serve":
            p.add_argument("--port", type=int, default=7337, help="port on 127.0.0.1 (default 7337, 0 picks one)")
            p.add_argument("--no-watch", action="store_true", help="index once, then only serve")

    p = command("search", cmd_search, "search with the query language", epilog=QUERY_HELP,
                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("query", nargs="+", help="put '--' before a query that starts with '-'")
    p.add_argument("-n", "--limit", type=_positive(int, 1), default=20)
    p.add_argument("--sort", choices=SORTS, default="relevance")

    p = command("show", cmd_show, "metadata, outline, links and backlinks of one file")
    p.add_argument("file", help="path, note name or alias")

    p = command("neighbors", cmd_neighbors, "files around one file in the link graph")
    p.add_argument("file")
    p.add_argument("--depth", type=_positive(int, 0), default=1)
    p.add_argument("--limit", type=_positive(int, 1), default=200)
    p.add_argument("--tags", action="store_true", help="include tags as nodes")
    p.add_argument("--symbols", action="store_true", help="include headings and code symbols as nodes")

    command("orphans", cmd_orphans, "notes with no links in or out")
    p = command("broken", cmd_broken, "links to missing files or headings")
    p.add_argument("--check", action="store_true", help="exit with status 1 if there are any")
    command("tags", cmd_tags, "tags by number of files")
    command("stats", cmd_stats, "index totals")

    p = command("export", cmd_export, "write the graph to a file or stdout")
    p.add_argument("--format", choices=graph.EXPORTS, default="json")
    p.add_argument("-o", "--output", default="-")
    scope = p.add_mutually_exclusive_group()
    scope.add_argument("--query", default="", help="only files matching this query")
    scope.add_argument("--around", metavar="FILE", help="only the neighborhood of FILE")
    p.add_argument("--depth", type=_positive(int, 0), default=1, help="with --around")
    p.add_argument("--limit", type=_positive(int, 1), default=1000, help="with --around: maximum nodes")
    p.add_argument("--tags", action="store_true", help="include tags as nodes")
    p.add_argument("--symbols", action="store_true", help="include headings and code symbols as nodes")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = Config.load(args.root if args.root else find_root(Path.cwd()))
        if not cfg.root.is_dir():
            warn(f"{cfg.root} is not a directory")
            return 2
        if not args.reads:
            return args.func(cfg, args)
        if not args.no_sync:
            for w in Indexer(cfg).sync().warnings:
                warn(w)
        elif not cfg.db_path.exists():
            warn("no index yet, run 'trellis index' first")
            return 2
        con = db.connect(cfg.db_path, readonly=True)
        try:
            if not db.is_current(con):
                warn("the index was written by another version, run 'trellis index' first")
                return 2
            return args.func(con, args)
        finally:
            con.close()
    except (QueryError, graph.NotFound, ConfigError) as e:
        warn(str(e))
        return 2
    except BrokenPipeError:  # e.g. piped into head
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, sqlite3.Error) as e:
        warn(str(e))
        return 1
