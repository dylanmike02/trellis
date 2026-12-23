# Trellis

A local-first knowledge engine for folders of Markdown and source code. It keeps a SQLite index of
links, tags, frontmatter, headings and code symbols, updates only what changed, and gives you a query
language, a CLI and a local web page with an interactive neighborhood graph.

Your files are never modified. Everything Trellis writes lives in `.trellis/` inside the folder and can be
deleted at any time.

## Start

Needs Python 3.11 or newer. The only dependency is PyYAML.

```sh
pip install .
cd ~/notes
trellis serve          # http://127.0.0.1:7337, re-indexes as you edit
```

Or try the bundled sample from a checkout: `python3 -m trellis -C examples/vault serve`

## Commands

| Command | Does |
|---|---|
| `trellis index [--rehash] [--rebuild] [-v]` | Update the index |
| `trellis watch` | Keep it up to date until stopped |
| `trellis serve [--port N]` | Web UI plus watcher |
| `trellis search QUERY` | Search; see below |
| `trellis show FILE` | Outline, links and backlinks of one file |
| `trellis neighbors FILE --depth 2` | Files around it in the graph |
| `trellis orphans`, `broken`, `tags`, `stats` | Reports. `broken --check` exits 1 if any exist, for CI |
| `trellis export --format json\|dot\|graphml` | The graph, whole or cut down with `--query` or `--around FILE` |

Reading commands bring the index up to date first (`--no-sync` skips that) and, except `export`, accept `--json`.
`-C DIR` before the command picks the folder; the default is the nearest indexed folder at or above the current one.

## Queries

```
tag:rust AND backlinks>2
"borrow checker" (kind:note OR lang:rust) -path:archive/*
meta.status:draft modified:7d
```

| Term | Matches |
|---|---|
| `word`, `"exact phrase"`, `pre*` | Title, headings, symbols and body |
| `AND`, `OR`, `NOT`, `-`, `( )` | Upper case. Adjacent terms are ANDed; AND binds tighter than OR |
| `tag:rust` | The tag and tags nested under it, such as `rust/async` |
| `title:` `heading:` `symbol:` `body:` | Text in one part of a file |
| `path:src/*` | Path pattern, or any part of the path if there is no wildcard |
| `kind:note`, `kind:code`, `lang:python` | File type |
| `links:X`, `linkedby:X` | Files that link to X; files X links to |
| `is:orphan`, `is:broken`, `is:untagged` | Notes with no links either way; files with a broken link; files without tags |
| `backlinks` `outlinks` `words` `size` | Compare with `:` `=` `!=` `<` `<=` `>` `>=` |
| `modified>2024-01-31`, `modified:7d` | Date, or age in `h`, `d`, `w` |
| `meta.KEY` | Any frontmatter value; lists match if one element does |

`backlinks` counts distinct files, not individual links.

## How links resolve

`[[Name]]` is compared without regard to case, in this order: note path or any trailing part of it, alias,
title, other file, code symbol. If several notes share a name, one in the same folder wins, then the shallowest,
and the link is marked ambiguous. A symbol such as `[[Cache.get]]` resolves only when it is unique.
`[text](path.md#heading)`, `[[Note#Heading]]`, `[[file.py#Class.method]]` and `[[Note#^block]]` work too.

Wiki links are also read from comments and docstrings in code. Python symbols come from the real parser; JavaScript,
TypeScript, Rust, Go, Java, C, C++, Ruby and shell use line patterns, which find ordinary declarations but
can miss unusual ones.

## Settings

Optional `.trellis.toml` in the folder:

```toml
ignore = ["drafts/", "*.gen.md", "vendor/*"]   # trailing slash: folders only; a slash inside: from the root
unignore = ["build"]                           # drop a name from the built-in ignore list
max_file_size = 2000000                        # larger files are linkable but not indexed
```

Ignored by default: `.git`, `node_modules`, `target`, `build`, `dist`, `out`, virtualenvs, caches, editor folders and
swap files (`trellis/config.py`). `.gitignore` is not read. Symlinks are not followed.

## How it works

```
scanner ─► watcher (debounce) ─► indexer ─► markdown / code parsers
                                   │
                                   ▼
                         SQLite: files, names, links, tags, symbols, FTS5
                                   │
                    query ◄────────┴────────► graph ─► CLI, web UI, exports
```

- **Skipping work.** Unchanged size and mtime: the file is not opened. Changed stat but same content hash: not parsed.
  `--rehash` ignores mtimes, for tools that restore them.
- **Links between files.** Each file registers the names it can be linked by. When those change, only links using one of
  the names are resolved again. `tests/test_indexer.py` checks that random edit sequences give the same index as a rebuild.
- **Watching** is polling, once a second by default. It behaves the same on every system and on network mounts, at the
  cost of one directory walk per second (about 0.1 s for 10,000 files; slower scans are spaced out automatically).
- **Web UI** listens on 127.0.0.1 only, is read-only, loads nothing from the internet, and rejects requests
  addressed to other host names.

## Development

```sh
pip install -e '.[dev]'
pytest
```

Bump `INDEX_VERSION` in `trellis/db.py` when the schema or parser output changes; old indexes then rebuild themselves.

## License

[MIT](LICENSE)
