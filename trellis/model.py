"""Plain data passed from the parsers to the indexer, plus name normalisation."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Link:
    target: str  # "" means the containing file itself
    anchor: str
    line: int
    kind: str  # "wiki" | "md"
    exact: bool = False  # target is a full path from the root, not a loose name
    col: int = 0
    context: str = ""  # the surrounding text, for backlink lists


@dataclass
class Symbol:
    kind: str  # "heading", "block", "function", "class", ...
    name: str
    qualname: str
    line: int
    level: int
    slug: str


@dataclass
class Parsed:
    kind: str  # "note" | "code"
    lang: str
    body: str
    title: str = ""
    words: int = 0
    meta: dict[str, Any] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    symbols: list[Symbol] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def excerpt(line: str, col: int, width: int = 240) -> str:
    """At most `width` characters of a line, cut so that column `col` is well inside."""
    start = max(0, min(col - width // 3, len(line) - width))
    text = line[start:start + width].strip()
    return ("…" if line[:start].strip() else "") + text + ("…" if line[start + width:].strip() else "")


def norm(name: str) -> str:
    """Key under which names are compared: case-, separator- and Unicode-form-insensitive."""
    name = unicodedata.normalize("NFC", name).replace("\\", "/").casefold()
    return re.sub(r"\s+", " ", name).strip().strip("/")


def slugify(heading: str) -> str:
    """GitHub-style heading anchor."""
    text = unicodedata.normalize("NFC", heading).lower().strip()
    return re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", text))


def split_identifier(name: str) -> str:
    """parseHTTPConfig / parse_http_config -> "parse HTTP Config", so parts are searchable."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|_+", " ", name).strip()
