import random
import sqlite3
import threading

import pytest

from trellis import db, graph
from trellis.indexer import Indexer
from trellis.watcher import Debouncer, Watcher


def status(v, src):
    return [(o["target"], o["anchor"], o["status"], o["path"]) for o in graph.details(v.con(), src)["outlinks"]]


def test_incremental_skips(vault, monkeypatch):
    vault.write("a.md", "[[b]]")
    vault.write("b.md", "x")
    assert vault.sync().added == ["a.md", "b.md"]
    reads = []
    real = Indexer._read
    monkeypatch.setattr(Indexer, "_read", lambda self, p, *a: reads.append(p) or real(self, p, *a))
    assert not vault.sync().changed and reads == []  # same stat: not even opened
    vault.write("a.md", "[[b]]")
    r = vault.sync()  # new mtime, same bytes: read and hashed, not re-indexed
    assert not r.changed and r.touched == 1 and reads == ["a.md"]
    assert not vault.sync().changed and reads == ["a.md"]


def test_rehash_finds_changes_that_kept_size_and_mtime(vault):
    vault.write("a.md", "one", mtime=10**18)
    vault.sync()
    vault.write("a.md", "two", mtime=10**18)
    assert not vault.sync().changed
    assert vault.sync(rehash=True).updated == ["a.md"]


def test_ignores(vault):
    for p in (".git/x.md", "node_modules/a/x.md", "sub/build/x.md", "drafts/x.md", "a.md~", "k.gen.md", "sub/only.md"):
        vault.write(p, "x")
    vault.write("ok/drafts.md", "x")
    vault.write(".trellis.toml", 'ignore = ["drafts/", "*.gen.md", "sub/only.md"]')
    notes = lambda: [r[0] for r in vault.con().execute("SELECT path FROM files WHERE kind = 'note' ORDER BY path")]
    vault.sync()
    assert notes() == ["ok/drafts.md"]
    vault.write(".trellis.toml", 'unignore = ["build"]')
    vault.sync()
    assert notes() == ["drafts/x.md", "k.gen.md", "ok/drafts.md", "sub/build/x.md", "sub/only.md"]


def test_symlinks_are_not_followed(vault, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "secret.md").write_text("secret")
    (vault.root / "dir").symlink_to(outside)
    (vault.root / "file.md").symlink_to(outside / "secret.md")
    (vault.root / "loop").symlink_to(vault.root)
    assert vault.sync().added == []


def test_resolution_order(vault):
    vault.write("notes/Foo Bar.md", "# Title Here\n## Sec One\n")
    vault.write("other/dup.md", "x")
    vault.write("notes/dup.md", "x")
    vault.write("al.md", "---\naliases: [Nick]\n---")
    vault.write("img/p.png", b"\0")
    vault.write("m.py", "class K:\n    def meth(self): pass\ndef twice(): pass\n")
    vault.write("n.py", "def twice(): pass\n")
    vault.write("notes/src.md", "[[foo  bar#sec one]] [[Title Here]] [[NICK]] [[dup]] [[other/dup]] [[m.py#K.meth]] [[K.meth]] "
                                "[[twice]] [[p.png]] [[foo bar#nope]] [[m.py#L3]] [x](dup.md) [y](../al.md) [z](al.md)")
    vault.sync()
    assert [(s, p) for _, _, s, p in status(vault, "notes/src.md")] == [
        ("ok", "notes/Foo Bar.md"), ("ok", "notes/Foo Bar.md"), ("ok", "al.md"), ("ok", "notes/dup.md"),
        ("ok", "other/dup.md"), ("ok", "m.py"), ("ok", "m.py"), ("missing", None), ("ok", "img/p.png"),
        ("anchor", "notes/Foo Bar.md"), ("ok", "m.py"), ("ok", "notes/dup.md"), ("ok", "al.md"), ("missing", None)]
    out = graph.details(vault.con(), "notes/src.md")["outlinks"]
    assert [o["target"] for o in out if o["ambiguous"]] == ["dup"]


def test_links_follow_changes_in_other_files(vault):
    vault.write("a.md", "[[b#H]]")
    vault.sync()
    assert status(vault, "a.md") == [("b", "H", "missing", None)]
    vault.write("b.md", "x")
    vault.sync()
    assert status(vault, "a.md") == [("b", "H", "anchor", "b.md")]
    vault.write("b.md", "# H")
    vault.sync()
    assert status(vault, "a.md") == [("b", "H", "ok", "b.md")]
    vault.remove("b.md")
    vault.sync()
    assert status(vault, "a.md") == [("b", "H", "missing", None)]


def dump(con):
    """The whole index with row ids replaced by names, so two indexes can be compared."""
    q = lambda sql: sorted(tuple(map(str, r)) for r in con.execute(sql))
    return [
        q("SELECT path, kind, lang, title, words, meta, hash FROM files"),
        q("SELECT path, tag FROM tags JOIN files ON id = file_id"),
        q("SELECT path, s.kind, qualname, line, slug FROM symbols s JOIN files f ON f.id = file_id"),
        q("SELECT path, key, rank FROM names JOIN files ON id = file_id"),
        q("SELECT s.path, l.line, target, anchor, status, ambiguous, d.path, y.qualname FROM links l JOIN files s ON s.id = src_id "
          "LEFT JOIN files d ON d.id = dst_id LEFT JOIN symbols y ON y.id = symbol_id"),
        q("SELECT path, f.title, symbols, body FROM fts f JOIN files ON id = f.rowid"),
    ]


@pytest.mark.parametrize("seed", range(12))
def test_incremental_equals_rebuild(vault, seed):
    rng = random.Random(seed)
    paths = [f"{d}{n}" for d in ("", "x/", "x/y/") for n in ("a.md", "b.md", "c.md", "m.py", "n.py", "a.png")]
    names = ["a", "b", "x/a", "x/y/b", "m.py", "fn", "gn", "Cls.fn", "Alias", "Title", "a.png", "./b", "../a", ""]

    def content(path):
        if path.endswith(".png"):
            return b"\0"
        refs = " ".join(f"[[{rng.choice(names)}{rng.choice(['', '#H', '#fn'])}]]" for _ in range(rng.randint(0, 4)))
        if path.endswith(".py"):
            return f"# {refs}\n" + rng.choice(["", "def fn(): pass\n", "def gn(): pass\n", "class Cls:\n  def fn(self): pass\n"])
        head = rng.choice(["", "---\naliases: [Alias]\n---\n", "---\ntitle: Title\ntags: [t]\n---\n"])
        return head + rng.choice(["", "# H\n", "# fn\n"]) + refs + " [m](b.md) [n](../a.md#h)"

    for _ in range(25):
        for path in rng.sample(paths, rng.randint(1, 4)):
            if (vault.root / path).exists() and rng.random() < 0.4:
                vault.remove(path)
            else:
                vault.write(path, content(path))
        vault.sync()
    incremental = dump(vault.con())
    vault.sync(rebuild=True)
    assert incremental == dump(vault.con())
    assert vault.con().execute("PRAGMA foreign_key_check").fetchall() == []


def test_unreadable_directory_is_not_a_deletion(vault, monkeypatch):
    vault.write("d/a.md", "x")
    vault.write("b.md", "x")
    vault.sync()
    import os
    real = os.scandir
    monkeypatch.setattr("trellis.scanner.os.scandir", lambda p: (_ for _ in ()).throw(PermissionError(13, "denied"))
                        if str(p).endswith("/d") else real(p))
    r = vault.sync()
    assert r.removed == [] and r.warnings == ["d: denied"]


def test_missing_root_does_not_wipe_the_index(vault, monkeypatch):
    vault.write("a.md", "x")
    vault.sync()
    monkeypatch.setattr("trellis.scanner.os.scandir", lambda p: (_ for _ in ()).throw(FileNotFoundError(2, "gone")))
    with pytest.raises(FileNotFoundError):
        vault.sync()
    assert vault.con().execute("SELECT count(*) FROM files").fetchone()[0] == 1


def test_odd_content(vault):
    vault.write("bin.md", b"a\0b")
    vault.write("latin.md", "caf\u00e9".encode("latin-1"))
    vault.write("bom.md", b"\xef\xbb\xbf---\r\ntitle: T\r\n---\r\n[[latin]]\r\n")
    vault.write("empty.md", "")
    vault.sync()
    assert dict(vault.con().execute("SELECT path, kind FROM files").fetchall())["bin.md"] == "asset"
    d = graph.details(vault.con(), "bom.md")
    assert d["title"] == "T" and d["outlinks"][0]["line"] == 4


def test_size_limit_change_takes_effect(vault):
    vault.write("a.md", "x" * 100)
    vault.write(".trellis.toml", "max_file_size = 50")
    vault.sync()
    kind = lambda: vault.con().execute("SELECT kind FROM files WHERE path = 'a.md'").fetchone()[0]
    assert kind() == "asset"
    vault.write(".trellis.toml", "max_file_size = 500")
    vault.sync()
    assert kind() == "note"


def test_failed_sync_leaves_the_index_untouched(vault, monkeypatch):
    vault.write("a.md", "old")
    vault.sync()
    before = dump(vault.con())
    vault.write("a.md", "new")
    vault.write("b.md", "new")
    monkeypatch.setattr("trellis.indexer.links.resolve", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        vault.sync()
    assert dump(vault.con()) == before


def test_old_index_version_is_rebuilt(vault):
    vault.write("a.md", "x")
    vault.sync()
    con = sqlite3.connect(vault.cfg.db_path)
    con.execute("UPDATE meta SET value = 'older' WHERE key = 'version'")
    con.commit()
    assert vault.sync().added == ["a.md"]
    assert db.is_current(vault.con())


def test_debouncer():
    d = Debouncer(quiet=1, max_wait=5)
    d.touch("a", 0)
    d.touch("a", 0.8)
    assert d.ready(1.5) == set()
    assert d.ready(1.8) == {"a"} and not d
    for t in range(0, 60):  # saved every 0.1 s without pause
        d.touch("b", t / 10)
        if d.ready(t / 10):
            break
    assert t == 50


def test_watcher_coalesces_rapid_saves(vault):
    vault.write("a.md", "0")
    w = Watcher(Indexer(vault.cfg), quiet=1, max_wait=100)
    assert w.step(0).added == ["a.md"]
    for i in range(1, 6):
        vault.write("a.md", str(i))
        assert w.step(i * 0.5) is None
    vault.write("b.md", "x")
    assert w.step(3.6).updated == ["a.md"]  # b.md is still settling
    assert w.step(4.7).added == ["b.md"]
    assert w.step(9) is None
    vault.remove("a.md")
    assert w.step(10) is None
    assert w.step(11).removed == ["a.md"]


def test_watcher_retries_a_failed_batch(vault, monkeypatch):
    w = Watcher(Indexer(vault.cfg), quiet=0)
    w.step(0)
    vault.write("a.md", "x")
    with monkeypatch.context() as m:
        m.setattr(Indexer, "sync", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
        with pytest.raises(sqlite3.OperationalError):
            w.step(1)
    assert w.step(2).added == ["a.md"]


def test_watcher_thread_end_to_end(vault):
    seen, stop = threading.Event(), threading.Event()
    w = Watcher(Indexer(vault.cfg), interval=0.05, quiet=0.05, on_sync=lambda r: "a.md" in r.added and seen.set())
    t = threading.Thread(target=w.run, args=(stop,))
    t.start()
    vault.write("a.md", "x")
    assert seen.wait(10)
    stop.set()
    t.join(10)
    assert not t.is_alive()
