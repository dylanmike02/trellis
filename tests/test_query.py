import time

import pytest

from trellis.query import QueryError, search


@pytest.fixture
def con(vault):
    day = 86400 * 10**9
    now = time.time_ns()
    vault.write("hub.md", "---\ntags: [rust]\nstatus: Draft\nprio: 3\ndone: true\nwho: [ann, bob]\n---\n# Hub\nthe borrow checker\n")
    vault.write("a.md", "---\ntags: [rust/async]\nstatus: final\n---\n[[hub]] checker of borrow")
    vault.write("b.md", "[[hub]] [[a]] rustic café #rusty")
    vault.write("sub/c.md", "[[hub]] [[nowhere]] said \"hi\"")
    vault.write("lone.md", "# Lonely heading\n[[#Lonely heading]]", mtime=now - 30 * day)
    vault.write("src/x.py", "def parseConfig(): pass  # [[a]]\n", mtime=now)
    vault.sync()
    return vault.con()


@pytest.mark.parametrize("q, expected", [
    ("", "a b hub lone c x"),
    ("tag:rust AND backlinks>2", "hub"),
    ("tag:rust", "a hub"),
    ("tag:#rust/async", "a"),
    ("tag:rust*", "a b hub"),
    ("tag!=rust", "b lone c x"),
    ("borrow checker", "a hub"),
    ('"borrow checker"', "hub"),
    ("rust*", "a b hub"),
    ("cafe", "b"),
    ("NOT tag:rust kind:note", "b lone c"),
    ("-tag:rust -kind:code", "b lone c"),
    ("tag:rusty OR tag:rust backlinks=3", "b hub"),
    ("(tag:rusty OR tag:rust) backlinks=0", "b"),
    ("NOT (borrow OR rustic)", "lone c x"),
    ("NOT NOT rustic", "b"),
    ("path:sub", "c"),
    ("path:*.py", "x"),
    ("kind:code lang:python", "x"),
    ("title:hub", "hub"),
    ("heading:lonely", "lone"),
    ("symbol:config", "x"),
    ("symbol:parseconf*", "x"),
    ("links:hub", "a b c"),
    ("linkedby:b", "a hub"),
    ("is:orphan", "lone"),
    ("is:broken", "c"),
    ("is:untagged", "lone c x"),
    ("outlinks>=2", "b"),
    ("meta.status:draft", "hub"),
    ("meta.status!=draft kind:note", "a b lone c"),
    ("meta.prio>=3", "hub"),
    ("meta.prio>3", ""),
    ("meta.done:true", "hub"),
    ("meta.who:bob", "hub"),
    ("modified:7d", "x"),
    ("path:lone modified<7d", "lone"),
    ("modified>99999w kind:code", "x"),
    ("modified<2100-01-01 modified>=1990-01-01 kind:code", "x"),
    (r'"said \"hi\""', "c"),
    ('"; DROP TABLE files; --"', ""),
    ('"NEAR(a b)" OR "*"', ""),
])
def test_queries(con, q, expected):
    got = {r["path"].split("/")[-1].split(".")[0] for r in search(con, q)["results"]}
    assert got == set(expected.split())


@pytest.mark.parametrize("q, message", [
    ("(a", "missing ')'"), ("a)", "unexpected"), ("a AND", "ends where"), ("AND a", "before 'AND'"), ('"a', "quote"),
    ("foo:x", "unknown field 'foo'"), ("backlinks>x", "whole number"), ("tag:", "needs a value"), ("tag>x", "does not support"),
    ("kind:pdf", "note"), ("is:odd", "orphan"), ("modified:soon", "date"), ("(" * 200 + "a" + ")" * 200, "deep"),
    ("a " * 200, "too many"), ("backlinks>" + "9" * 30, "whole number"), ("()", "before ')'"),
])
def test_errors(con, q, message):
    with pytest.raises(QueryError, match=message.replace("(", r"\(").replace(")", r"\)")):
        search(con, q)


def test_modified_date_covers_the_whole_day(vault):
    noon = int(time.mktime((2024, 5, 2, 12, 0, 0, 0, 0, -1))) * 10**9
    vault.write("a.md", "x", mtime=noon)
    vault.sync()
    hits = lambda q: search(vault.con(), q)["total"]
    assert [hits(f"modified{op}2024-05-02") for op in (":", ">=", "<=", ">", "<", "!=")] == [1, 1, 1, 0, 0, 0]


def test_ranking_limit_and_snippet(con):
    r = search(con, "hub", limit=1)
    assert r["results"][0]["path"] == "hub.md" and len(r["results"]) == 1
    assert "\x02borrow\x03" in search(con, "borrow")["results"][0]["snippet"]
