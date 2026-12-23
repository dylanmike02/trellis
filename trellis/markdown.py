"""Extract links, tags, headings and frontmatter from Markdown."""
from __future__ import annotations

import datetime
import math
import posixpath
import re
from typing import Any
from urllib.parse import unquote

import yaml

from .model import Link, Parsed, Symbol, excerpt, slugify

WIKI_RE = re.compile(r"!?\[\[([^\[\]|#\n]*)(#[^\[\]|\n]*)?(\|[^\[\]\n]*)?\]\]")
MD_LINK_RE = re.compile(r"!?\[(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]\(\s*(?:<([^<>\n]*)>|([^\s()]*(?:\([^\s()]*\)[^\s()]*)*))"
                        r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'))?\s*\)")
TAG_RE = re.compile(r"(?<![\w/#&\\])#([\w][\w/-]*)")
FENCE_RE = re.compile(r"^ {0,3}(?:> ?)*\s*(`{3,}|~{3,})(.*)$")
HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
SETEXT_RE = re.compile(r"^ {0,3}(=+|-{2,})[ \t]*$")
CODE_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
COMMENT_RE = re.compile(r"<!--.*?(?:-->|\Z)", re.S)
BLOCK_ID_RE = re.compile(r"(?:^|\s)\^([A-Za-z0-9-]+)\s*$")
SCHEME_RE = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.-]*:|//)")
YamlLoader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _blank(m: re.Match) -> str:
    """Replace a match with spaces, keeping newlines so line numbers survive."""
    return re.sub(r"[^\n]", " ", m.group())


def _jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x) for x in v]
    if isinstance(v, (datetime.date, datetime.datetime)):
        return v.isoformat()
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, int):
        return v if abs(v) < 2**63 else str(v)
    if isinstance(v, float) and math.isfinite(v):
        return v
    return str(v)


def split_frontmatter(text: str) -> tuple[str, int]:
    """Returns (raw yaml, number of lines the block occupies); ("", 0) when absent."""
    lines = text.split("\n")
    if lines[0].rstrip() != "---":
        return "", 0
    for i in range(1, len(lines)):
        if lines[i].rstrip() in ("---", "..."):
            return "\n".join(lines[1:i]), i + 1
    return "", 0


def _strings(value: Any, *, split: bool = False) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,\s]+", value) if split else [value]
    if not isinstance(value, list):
        value = [] if value is None or isinstance(value, dict) else [value]
    return [s for s in (str(v).strip() for v in value if v is not None) if s]


def wiki_links(text: str, first_line: int = 1) -> list[Link]:
    out = []
    for n, line in enumerate(text.split("\n"), first_line):
        if "[[" not in line:
            continue
        for m in WIKI_RE.finditer(line):
            # Inside tables the alias pipe is written "\|".
            target = m.group(1).rstrip("\\").strip()
            anchor = (m.group(2) or "").rstrip("\\").split("#")[-1].strip()
            if target or anchor:
                out.append(Link(target, anchor, n, "wiki", col=m.start()))
    return out


def md_links(masked: str, first_line: int, src: str) -> list[Link]:
    out = []
    for n, line in enumerate(masked.split("\n"), first_line):
        if "](" not in line:
            continue
        for m in MD_LINK_RE.finditer(line):
            dest = m.group(1) if m.group(1) is not None else m.group(2)
            if not dest or SCHEME_RE.match(dest):
                continue
            path, _, anchor = dest.partition("#")
            path = unquote(path.partition("?")[0])
            if path.endswith("/") or path in (".", ".."):
                continue  # a directory: nothing to link to in the graph
            anchor = unquote(anchor)
            if path or anchor:
                out.append(Link(relative(src, path) if path else "", anchor, n, "md", exact=True, col=m.start()))
    return out


def relative(src: str, target: str) -> str:
    """Resolve a relative (or /root-anchored) path against the linking file."""
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/") or ".")
    return posixpath.normpath(posixpath.join(posixpath.dirname(src), target))


def _plain(heading: str) -> str:
    heading = WIKI_RE.sub(lambda m: (m.group(3) or "|" + m.group(1))[1:], heading)
    heading = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    return re.sub(r"[`*]|(?<!\w)_|_(?!\w)", "", heading).strip()


def parse_markdown(path: str, text: str) -> Parsed:
    p = Parsed(kind="note", lang="markdown", body=text)
    raw_fm, fm_lines = split_frontmatter(text)
    if raw_fm:
        try:
            meta = yaml.load(raw_fm, Loader=YamlLoader)
            if isinstance(meta, dict):
                p.meta = _jsonable(meta)
            elif meta is not None:
                p.warnings.append("frontmatter is not a mapping, ignored")
        except (yaml.YAMLError, ValueError, RecursionError) as e:
            line = getattr(getattr(e, "problem_mark", None), "line", None)
            where = f" near line {line + 2}" if line is not None else ""
            p.warnings.append(f"invalid frontmatter{where}, ignored")
    # Obsidian treats frontmatter keys case-insensitively.
    fm = {k.lower(): v for k, v in p.meta.items()}

    lines = text.split("\n")
    body = lines[fm_lines:]

    # Mask everything that is code or comment, preserving line structure.
    fence = None
    for i, line in enumerate(body):
        m = FENCE_RE.match(line)
        if fence:
            if m and m[1][0] == fence[0] and len(m[1]) >= len(fence) and not m[2].strip():
                fence = None
            body[i] = ""
        elif m and not (m[1][0] == "`" and "`" in m[2]):
            fence = m[1]
            body[i] = ""
    # Code spans are masked for links and tags but remain part of heading text.
    with_spans = COMMENT_RE.sub(_blank, "\n".join(body))
    masked = "\n".join(CODE_SPAN_RE.sub(_blank, ln) for ln in with_spans.split("\n"))
    first = fm_lines + 1

    p.links = wiki_links(raw_fm, 2) + wiki_links(masked, first)
    p.links += md_links(WIKI_RE.sub(_blank, masked), first, path)
    for link in p.links:
        link.context = excerpt(lines[link.line - 1], link.col)  # unmasked, as the author wrote it
        if link.kind == "wiki" and link.target.startswith(("./", "../", "/")):
            link.target, link.exact = relative(path, link.target), True

    seen: dict[str, int] = {}
    prev = ""
    for n, line in enumerate(with_spans.split("\n"), first):
        level, title = 0, ""
        if m := HEADING_RE.match(line):
            level, title = len(m[1]), m[2] or ""
        elif (m := SETEXT_RE.match(line)) and prev and not re.match(r"^\s*(?:[-*+>|]|\d+[.)])\s|^\s*\|", prev):
            level, title = (1 if m[1][0] == "=" else 2), prev
            n -= 1
        if level and (name := _plain(title)):
            slug = slugify(name)
            count = seen.get(slug, 0)
            seen[slug] = count + 1
            p.symbols.append(Symbol("heading", name, name, n, level, f"{slug}-{count}" if count else slug))
        if m := BLOCK_ID_RE.search(line):
            p.symbols.append(Symbol("block", "^" + m[1], "^" + m[1], n, 0, "^" + m[1].lower()))
        prev = "" if level else line.strip()

    tags = {t.lstrip("#").strip("/") for key in ("tags", "tag") for t in _strings(fm.get(key), split=True)}
    tag_text = MD_LINK_RE.sub(_blank, WIKI_RE.sub(_blank, masked))
    for m in TAG_RE.finditer(tag_text):
        if not m[1].replace("/", "").isdigit():
            tags.add(m[1].strip("/"))
    p.tags = sorted({t.lower() for t in tags if t})

    h1 = next((s.name for s in p.symbols if s.kind == "heading" and s.level == 1), None)
    fm_title = fm.get("title")
    title = str(fm_title).strip() if isinstance(fm_title, (str, int, float)) else ""
    p.title = title or h1 or posixpath.splitext(posixpath.basename(path))[0]
    p.aliases = [a for key in ("aliases", "alias") for a in _strings(fm.get(key))]
    p.words = len(re.findall(r"\w+", "\n".join(lines[fm_lines:])))
    return p
