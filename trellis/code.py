"""Extract symbols and comment wiki-links from source code.

Python goes through `ast`. Other languages use a small lexer that separates comments and
strings from code, then line patterns over what is left. That is approximate by design: it
finds declarations, not semantics.
"""
from __future__ import annotations

import ast
import io
import posixpath
import re
import tokenize
import warnings

from .markdown import relative, wiki_links
from .model import Parsed, Symbol, excerpt

C_STYLE = (("//",), ("/*", "*/"))
# lang -> (line comment markers, block comment pair, string delimiters)
LEXICON = {
    "javascript": (*C_STYLE, "\"'`"), "typescript": (*C_STYLE, "\"'`"),
    "rust": (*C_STYLE, '"'), "go": (*C_STYLE, "\"`'"), "java": (*C_STYLE, "\"'"),
    "c": (*C_STYLE, "\"'"), "cpp": (*C_STYLE, "\"'"),
    "ruby": (("#",), None, "\"'"), "shell": (("#",), None, "\"'"),
    "python": (("#",), None, "\"'"),
}
MULTILINE_STRINGS = {("javascript", "`"), ("typescript", "`"), ("go", "`"), ("rust", '"'),
                     ("shell", '"'), ("shell", "'"), ("ruby", '"'), ("ruby", "'")}


def lex(text: str, lang: str) -> tuple[str, str]:
    """Returns (code, comments): same length and line structure, other parts blanked."""
    line_marks, block, quotes = LEXICON[lang]
    code, comments = [], []
    blank = lambda s: re.sub(r"[^\n]", " ", s)
    i, n = 0, len(text)
    starts = "".join({m[0] for m in line_marks} | ({block[0][0]} if block else set()) | set(quotes))
    if lang == "rust":
        starts += "'"
    plain = re.compile("[^" + re.escape(starts) + "]+")
    while i < n:
        if m := plain.match(text, i):
            code.append(m.group())
            comments.append(blank(m.group()))
            i = m.end()
            continue
        ch = text[i]
        if any(text.startswith(m, i) for m in line_marks) and not (
                lang in ("shell", "ruby") and i and not text[i - 1].isspace()):  # $#, ${x#y}, "#{}"
            end = text.find("\n", i)
            end = n if end < 0 else end
            comments.append(text[i:end])
            code.append(blank(text[i:end]))
        elif block and text.startswith(block[0], i):
            end = text.find(block[1], i + len(block[0]))
            end = n if end < 0 else end + len(block[1])
            comments.append(text[i:end])
            code.append(blank(text[i:end]))
        elif lang == "rust" and ch == "'":
            # 'a' is a char literal, 'a a lifetime.
            m = re.compile(r"'(?:\\(?:u\{\w+\}|x\w\w|.)|[^\\'\n])'").match(text, i)
            end = m.end() if m else i + 1
            code.append(blank(text[i:end]) if m else ch)
            comments.append(blank(text[i:end]))
        elif ch in quotes:
            multi = (lang, ch) in MULTILINE_STRINGS
            raw = (lang == "go" and ch == "`") or (lang == "shell" and ch == "'")
            end = i + 1
            while end < n and text[end] != ch and (multi or text[end] != "\n"):
                end += 2 if text[end] == "\\" and not raw else 1
            end = min(n, end + 1 if end < n and text[end] == ch else end)
            code.append(ch + blank(text[i + 1:end]))
            comments.append(blank(text[i:end]))
        else:
            code.append(ch)
            comments.append(" ")
            end = i + 1
        i = end
    return "".join(code), "".join(comments)


# (symbol kind, pattern, opens a scope for nested names)
_R = lambda kind, rx, scope=False: (kind, re.compile(rx), scope)
_VIS = r"^\s*(?:pub(?:\([^)]*\))?\s+)?"
_JS = r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?"
_NOT_CALL = r"(?!(?:if|for|while|switch|catch|return|else|do|new|function|with|await|throw|synchronized|sizeof|case)\b)"
RULES = {
    "javascript": [
        _R("class", _JS + r"(?:abstract\s+)?class\s+([\w$]+)", True),
        _R("function", _JS + r"(?:async\s+)?function\s*\*?\s*([\w$]+)"),
        _R("function", r"^\s*(?:export\s+)?(?:const|let|var)\s+([\w$]+)\s*(?::[^=]+)?=\s*(?:async\s*)?"
                       r"(?:function\b|(?:\([^)]*\)|[\w$]+)\s*(?::[^=]+)?=>|\([^)]*$)"),
    ],
    "rust": [
        _R("function", _VIS + r"(?:default\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?(?:extern\s+\S*\s*)?fn\s+(\w+)"),
        _R("struct", _VIS + r"(?:struct|union)\s+(\w+)"),
        _R("enum", _VIS + r"enum\s+(\w+)"),
        _R("trait", _VIS + r"(?:unsafe\s+)?trait\s+(\w+)", True),
        _R("module", _VIS + r"mod\s+(\w+)", True),
        _R("type", _VIS + r"type\s+(\w+)"),
        _R("const", _VIS + r"(?:const|static)\s+(?:mut\s+)?(\w+)\s*:"),
        _R("macro", r"^\s*macro_rules!\s*(\w+)"),
        # impl blocks scope their methods but are not symbols themselves
        _R("", r"^\s*(?:unsafe\s+)?impl\b(?:\s*<.*?>(?=\s))?\s+(?:.*\bfor\s+)?(?:[\w:]*::)?(\w+)", True),
    ],
    "go": [
        _R("method", r"^func\s+\(\s*(?:\w+\s+)?\*?(\w+)(?:\[[^\]]*\])?\s*\)\s*(\w+)"),
        _R("function", r"^func\s+(\w+)"),
        _R("struct", r"^type\s+(\w+)(?:\[[^\]]*\])?\s+struct\b"),
        _R("interface", r"^type\s+(\w+)(?:\[[^\]]*\])?\s+interface\b"),
        _R("type", r"^type\s+(\w+)"),
    ],
    "java": [
        _R("class", r"^\s*(?:(?:public|private|protected|static|final|abstract|sealed)\s+)*(?:class|record)\s+(\w+)", True),
        _R("interface", r"^\s*(?:(?:public|private|protected|static|sealed)\s+)*@?interface\s+(\w+)", True),
        _R("enum", r"^\s*(?:(?:public|private|protected|static)\s+)*enum\s+(\w+)", True),
    ],
    "c": [
        _R("macro", r"^\s*#\s*define\s+(\w+)"),
        _R("struct", r"^\s*(?:typedef\s+)?(?:struct|union)\s+(\w+)\s*(?:\{|$)"),
        _R("enum", r"^\s*(?:typedef\s+)?enum\s+(?:class\s+)?(\w+)[^;]*(?:\{|$)"),
        _R("function", r"^" + _NOT_CALL + r"[A-Za-z_][\w\s\*&:<>,~]*?\b([A-Za-z_][\w:~]*)\s*\([^;=]*$"),
    ],
    "ruby": [
        _R("class", r"^\s*class\s+([\w:]+)"), _R("module", r"^\s*module\s+([\w:]+)"),
        _R("method", r"^\s*def\s+(?:self\.)?([\w]+[?!=]?)"),
    ],
    "shell": [
        _R("function", r"^\s*function\s+([\w:.-]+)"), _R("function", r"^\s*([\w:.-]+)\s*\(\)\s*(?:\{|\(|$)"),
    ],
}
RULES["typescript"] = RULES["javascript"] + [
    _R("interface", _JS + r"interface\s+([\w$]+)"),
    _R("type", _JS + r"type\s+([\w$]+)\s*(?:<[^=]*>)?\s*="),
    _R("enum", _JS + r"(?:const\s+)?enum\s+([\w$]+)"),
    _R("module", _JS + r"namespace\s+([\w$.]+)", True),
]
RULES["cpp"] = [_R("class", r"^\s*(?:template\s*<.*>\s*)?class\s+(\w+)[^;]*$", True),
                _R("module", r"^\s*namespace\s+([\w:]+)", True)] + RULES["c"]
# Tried only directly inside a class body, where a call cannot be mistaken for a declaration.
_JS_METHOD = re.compile(r"^\s*(?:(?:public|private|protected|static|async|override|readonly|get|set)\s+)*\*?"
                       + _NOT_CALL + r"(#?[\w$]+)\s*(?:<[^>]*>)?\([^;]*(?:\{|,|\()\s*$|^\s*(constructor)\s*\(")

METHODS = {
    "javascript": _JS_METHOD, "typescript": _JS_METHOD,
    "java": re.compile(r"^\s*" + _NOT_CALL + r"(?:(?:public|private|protected|static|final|abstract|synchronized|"
                       r"default)\s+)*(?:<[^>]+>\s+)?(?:[\w.<>\[\],?]+\s+)?(\w+)\s*\([^=]*$"),
}


def _regex_symbols(code: str, lang: str) -> list[Symbol]:
    out: list[Symbol] = []
    scopes: list[tuple[str, int, bool]] = []  # (name, depth outside it, is class-like)
    depth = 0
    for n, line in enumerate(code.split("\n"), 1):
        # Generated or minified lines carry no declarations worth regex time.
        text = line if len(line) < 1000 else ""
        opened = None
        for kind, rx, scope in RULES[lang]:
            m = rx.match(text)
            if not m:
                continue
            name = m[m.lastindex]
            owner = m[1] if m.lastindex == 2 else ".".join(s[0] for s in scopes)
            if kind:
                if kind == "function" and scopes and scopes[-1][2]:
                    kind = "method"
                out.append(_symbol(kind, name, owner, n))
            if scope:
                opened = (name, depth, kind not in ("module",))
            break
        else:
            if lang in METHODS and scopes and scopes[-1][2] and depth == scopes[-1][1] + 1:
                if m := METHODS[lang].match(text):
                    out.append(_symbol("method", m[m.lastindex], ".".join(s[0] for s in scopes), n))
        opens, closes = line.count("{"), line.count("}")
        depth = max(0, depth + opens - closes)
        if opened:
            if depth > opened[1] or (not opens and ";" not in line):
                scopes.append(opened)
        elif opens or closes:
            while scopes and depth <= scopes[-1][1]:
                scopes.pop()
    return out


def _symbol(kind: str, name: str, owner: str, line: int, level: int | None = None) -> Symbol:
    qual = f"{owner}.{name}" if owner else name
    return Symbol(kind, name, qual, line, qual.count(".") + 1 if level is None else level, qual.lower())


def _python_symbols(tree: ast.Module) -> list[Symbol]:
    out: list[Symbol] = []

    def visit(body: list[ast.stmt], owner: str, in_class: bool) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append(_symbol("method" if in_class else "function", node.name, owner, node.lineno))
            elif isinstance(node, ast.ClassDef):
                out.append(_symbol("class", node.name, owner, node.lineno))
                visit(node.body, out[-1].qualname, True)
            elif isinstance(node, (ast.If, ast.Try, ast.With)):
                # Declarations behind `if TYPE_CHECKING:` or try/except ImportError.
                visit(node.body, owner, in_class)
                visit(getattr(node, "orelse", []), owner, in_class)
                for handler in getattr(node, "handlers", []):
                    visit(handler.body, owner, in_class)
            elif not owner and isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                out.extend(_symbol("const", t.id, "", node.lineno) for t in targets
                           if isinstance(t, ast.Name) and t.id.isupper())

    visit(tree.body, "", False)
    return out


def _python_prose(text: str, tree: ast.Module) -> str:
    """Comments and docstrings, on their original lines."""
    lines = [""] * (text.count("\n") + 2)
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                lines[tok.start[0] - 1] = " " * tok.start[1] + tok.string
    except (tokenize.TokenError, SyntaxError):
        pass
    source = text.split("\n")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) \
                and ast.get_docstring(node, clean=False) is not None:
            doc = node.body[0]
            for i in range(doc.lineno - 1, min(doc.end_lineno, len(source))):
                lines[i] = source[i]
    return "\n".join(lines)


def parse_code(path: str, text: str, lang: str) -> Parsed:
    p = Parsed(kind="code", lang=lang, body=text, title=posixpath.basename(path),
               words=len(re.findall(r"\w+", text)))
    prose = None
    if lang == "python":
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # e.g. invalid escapes in the user's code
                tree = ast.parse(text)
            p.symbols, prose = _python_symbols(tree), _python_prose(text, tree)
        except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
            p.warnings.append(f"not parseable as Python ({type(e).__name__}), symbols skipped")
    if prose is None:
        code, prose = lex(text, lang)
        if lang in RULES:
            p.symbols = _regex_symbols(code, lang)
    p.links = wiki_links(prose)
    lines = text.split("\n")
    for link in p.links:
        link.context = excerpt(lines[link.line - 1], link.col)
        if link.target.startswith(("./", "../", "/")):
            link.target, link.exact = relative(path, link.target), True
    # Overloads and cfg-gated duplicates: keep the first of each kind+name for stable anchors.
    seen: set[tuple[str, str]] = set()
    p.symbols = [s for s in p.symbols if (s.kind, s.slug) not in seen and not seen.add((s.kind, s.slug))]
    return p
