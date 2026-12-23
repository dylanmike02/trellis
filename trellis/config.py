"""Vault location and per-vault settings (.trellis.toml)."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

STATE_DIR = ".trellis"
CONFIG_FILE = ".trellis.toml"

DEFAULT_IGNORE_DIRS = frozenset({
    STATE_DIR, ".git", ".hg", ".svn", ".jj", "node_modules", "target", "build", "dist", "out",
    "__pycache__", ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".next", ".cache", ".gradle", ".idea", ".vscode", ".obsidian", ".terraform", "coverage",
})
# Editor swap/backup files: they appear and vanish on every save.
DEFAULT_IGNORE_FILES = ("*~", ".#*", "#*#", "*.swp", "*.swo", "*.swx", "*.tmp", "4913", ".DS_Store")

LANGUAGES = {
    ".md": "markdown", ".markdown": "markdown", ".mdx": "markdown",
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".rs": "rust", ".go": "go", ".java": "java",
    ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".hh": "cpp",
    ".rb": "ruby", ".sh": "shell", ".bash": "shell",
}


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    root: Path
    ignore: tuple[str, ...] = ()
    ignore_dirs: frozenset[str] = field(default=DEFAULT_IGNORE_DIRS)
    max_file_size: int = 2_000_000

    @property
    def db_path(self) -> Path:
        return self.root / STATE_DIR / "index.db"

    @classmethod
    def load(cls, root: Path) -> "Config":
        root = root.resolve()
        path = root / CONFIG_FILE
        try:
            raw = tomllib.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            return cls(root)
        except (OSError, ValueError) as e:  # TOMLDecodeError and UnicodeDecodeError are ValueErrors
            raise ConfigError(f"{path}: {e}") from None
        unknown = set(raw) - {"ignore", "unignore", "max_file_size"}
        if unknown:
            raise ConfigError(f"{path}: unknown setting(s): {', '.join(sorted(unknown))}")
        for key in ("ignore", "unignore"):
            value = raw.get(key, [])
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ConfigError(f"{path}: '{key}' must be a list of strings")
        size = raw.get("max_file_size", cls.max_file_size)
        if type(size) is not int or size <= 0:
            raise ConfigError(f"{path}: 'max_file_size' must be a positive integer (bytes)")
        # The index's own directory can never be un-ignored: it would index itself forever.
        dirs = (DEFAULT_IGNORE_DIRS - set(raw.get("unignore", []))) | {STATE_DIR}
        return cls(root, tuple(raw.get("ignore", [])), frozenset(dirs), size)


def find_root(start: Path) -> Path:
    """Nearest ancestor that already is a vault, else `start` itself."""
    start = start.resolve()
    for p in (start, *start.parents):
        if (p / CONFIG_FILE).is_file() or (p / STATE_DIR / "index.db").is_file():
            return p
    return start
