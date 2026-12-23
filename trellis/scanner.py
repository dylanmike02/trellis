"""Walk the vault and report the stat signature of every candidate file."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

from .config import DEFAULT_IGNORE_FILES, Config

Sig = tuple[int, int]  # (mtime_ns, size)


@dataclass
class Snapshot:
    files: dict[str, Sig] = field(default_factory=dict)
    # Directories (relative, "" is the root) that could not be read. Whatever is indexed
    # below them is unknown, not deleted.
    unreadable: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def covers(self, path: str) -> bool:
        return not any(path.startswith(d + "/") for d in self.unreadable)


def _ignored(rel: str, name: str, is_dir: bool, cfg: Config) -> bool:
    if is_dir:
        if name in cfg.ignore_dirs:
            return True
    elif any(fnmatchcase(name, p) for p in DEFAULT_IGNORE_FILES):
        return True
    for pattern in cfg.ignore:
        if pattern.endswith("/"):
            if not is_dir:
                continue
            pattern = pattern[:-1]
        # A pattern with a slash is anchored at the root, otherwise it matches any name.
        subject = rel if "/" in pattern else name
        if fnmatchcase(subject, pattern.lstrip("/")):
            return True
    return False


def scan(cfg: Config) -> Snapshot:
    """Raises OSError if the root itself is unreadable (e.g. an unmounted drive)."""
    snap = Snapshot()
    stack = [""]
    while stack:
        rel_dir = stack.pop()
        try:
            with os.scandir(cfg.root / rel_dir) as it:
                entries = list(it)
        except OSError as e:
            if not rel_dir:
                raise
            if not isinstance(e, FileNotFoundError):  # simply deleted while we were walking
                snap.unreadable.append(rel_dir)
                snap.warnings.append(f"{rel_dir}: {e.strerror}")
            continue
        for entry in entries:
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            try:
                rel.encode("utf-8")
            except UnicodeEncodeError:
                snap.warnings.append(f"{rel!r}: file name is not valid UTF-8, skipped")
                continue
            try:
                # Symlinks are never followed: they can loop or lead out of the vault.
                if entry.is_dir(follow_symlinks=False):
                    if not _ignored(rel, entry.name, True, cfg):
                        stack.append(rel)
                elif entry.is_file(follow_symlinks=False):
                    if not _ignored(rel, entry.name, False, cfg):
                        st = entry.stat(follow_symlinks=False)
                        snap.files[rel] = (st.st_mtime_ns, st.st_size)
            except OSError:
                continue  # vanished between listing and stat
    return snap
