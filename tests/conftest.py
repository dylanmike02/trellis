import itertools
import os

import pytest

from trellis import db
from trellis.config import Config
from trellis.indexer import Indexer

_clock = itertools.count(1_700_000_000_000_000_000, 1_000_000_000)


class Vault:
    def __init__(self, root):
        self.root = root

    @property
    def cfg(self):
        return Config.load(self.root)

    def write(self, path, text, *, mtime=None):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text if isinstance(text, bytes) else text.encode())
        t = mtime or next(_clock)  # strictly increasing, so no test depends on timer resolution
        os.utime(p, ns=(t, t))

    def remove(self, path):
        (self.root / path).unlink()

    def sync(self, **kw):
        return Indexer(self.cfg).sync(**kw)

    def con(self):
        return db.connect(self.cfg.db_path, readonly=True)


@pytest.fixture
def vault(tmp_path):
    return Vault(tmp_path)
