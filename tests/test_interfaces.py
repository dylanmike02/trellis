import http.client
import json
import threading
import xml.etree.ElementTree as ET

import pytest

from trellis import graph
from trellis.cli import main
from trellis.server import Server


@pytest.fixture
def small(vault):
    vault.write("a.md", "---\ntags: [t]\n---\n[[b]] [[gone]] [[m.py#fn]]")
    vault.write("b.md", "# B\n[[c]]")
    vault.write("c.md", "\"quoted\" <c>")
    vault.write("alone.md", "#t")
    vault.write("m.py", "def fn(): pass")
    vault.sync()
    return vault


def shape(g):
    return {n["id"] for n in g["nodes"]}, {(e["source"], e["target"], e["type"]) for e in g["edges"]}


def test_neighborhood(small):
    nodes, edges = shape(graph.Graph(small.con()).neighborhood("c", 1))
    assert nodes == {"f:c.md", "f:b.md"} and edges == {("f:b.md", "f:c.md", "link")}
    nodes, _ = shape(graph.Graph(small.con()).neighborhood("c", 3))
    assert nodes == {"f:c.md", "f:b.md", "f:a.md", "f:m.py", "x:gone"}
    nodes, edges = shape(graph.Graph(small.con(), tags=True, symbols=True, broken=False).neighborhood("a.md", 2))
    assert "f:alone.md" in nodes and "x:gone" not in nodes
    assert {("f:a.md", "s:m.py#fn", "link"), ("f:m.py", "s:m.py#fn", "contains"), ("f:a.md", "t:t", "tag")} <= edges
    g = graph.Graph(small.con()).neighborhood("a", 3, limit=2)
    assert g["truncated"] and len(g["nodes"]) == 2


def test_exports(small, capsys):
    root = ["-C", str(small.root), "export", "--tags", "--symbols"]
    assert main(root) == 0
    g = json.loads(capsys.readouterr().out)
    ids = {n["id"] for n in g["nodes"]}
    assert {"f:alone.md", "t:t", "x:gone", "s:m.py#fn", "s:b.md#b"} <= ids
    assert all(e["source"] in ids and e["target"] in ids for e in g["edges"])
    assert main([*root, "--format", "graphml"]) == 0
    assert len(ET.fromstring(capsys.readouterr().out).findall(".//{*}node")) == len(ids)
    assert main([*root, "--format", "dot", "--query", "tag:t"]) == 0
    assert '"f:b.md"' not in capsys.readouterr().out


def test_cli(small, capsys):
    run = lambda *a: (main(["-C", str(small.root), *a]), capsys.readouterr())
    code, out = run("search", "tag:t", "--json")
    assert code == 0 and json.loads(out.out)["total"] == 2
    small.write("new.md", "[[a]] #t")  # picked up without an explicit index run
    assert "3 result(s)" in run("search", "tag:t")[1].out
    assert "3 result(s)" in run("search", "--no-sync", "tag:t")[1].out
    assert run("broken", "--check")[0] == 1
    assert run("broken")[0] == 0
    assert "alone.md" in run("orphans")[1].out
    code, out = run("search", "bogus:x")
    assert code == 2 and "unknown field" in out.err
    assert run("show", "nothing")[0] == 2
    assert run("show", "a")[0] == run("neighbors", "a")[0] == run("tags")[0] == run("stats")[0] == 0


def test_no_index_yet(tmp_path, capsys):
    assert main(["-C", str(tmp_path), "stats", "--no-sync"]) == 2
    assert not (tmp_path / ".trellis").exists()


@pytest.fixture
def get(small):
    server = Server(small.cfg, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def request(path, method="GET", **headers):
        con = http.client.HTTPConnection(*server.server_address, timeout=10)
        con.request(method, path, headers=headers)
        res = con.getresponse()
        return res.status, res.read(), res
    yield request
    server.shutdown()
    server.server_close()


def test_server(get):
    status, body, res = get("/")
    assert status == 200 and b"<svg" in body and "script-src 'self'" in res.headers["Content-Security-Policy"]
    data = lambda path: json.loads(get(path)[1])
    assert data("/api/search?q=tag%3At")["total"] == 2
    assert data("/api/file?path=a.md")["tags"] == ["t"]
    assert len(data("/api/graph?path=a.md&depth=1")["nodes"]) == 4
    assert data("/api/status")["stats"]["broken"] == 1


@pytest.mark.parametrize("path, status", [
    ("/api/search?q=%28", 400), ("/api/graph?path=a.md&depth=x", 400), ("/api/file?path=../../etc/passwd", 404),
    ("/api/file?path=%FF%00", 404), ("/../cli.py", 404), ("/api/nope", 404), ("/api/search?q=%FF", 200),
])
def test_server_errors(get, path, status):
    assert get(path)[0] == status


def test_server_rejects_foreign_hosts_and_writes(get):
    assert get("/api/status", Host="evil.example")[0] == 403
    assert get("/api/status", method="POST")[0] == 501
