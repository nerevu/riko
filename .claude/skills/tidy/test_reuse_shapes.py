"""
Smoke-tests reuse_scan.py --shapes on in-memory modules.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/skills/tidy/test_reuse_shapes.py --no-cov
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import reuse_index
import reuse_scan
import reuse_shapes

NODES = """\
A = ModuleNode(id="a", name="src")
B = ModuleNode(id="b", name="m")
C = ModuleNode(id="c", name="probe")
"""
DOCUMENTS = """\
A = {"id": "a", "name": "fetch"}
B = {"id": "b", "name": "fetch"}
C = {"id": "c", "name": "hash", "conf": 1}
"""
EDGES = """\
A = {"source": {"node": "a", "port": "out", "kind": "x"}, "family": "stream"}
B = {"source": {"node": "b", "port": "out", "kind": "x"}, "family": "stream"}
C = {"source": {"node": "c", "port": "out", "kind": "x"}, "family": "stream"}
"""
TABLE = """\
ROWS = [
    {"id": "a", "name": "fetch"},
    {"id": "b", "name": "fetch"},
    {"id": "c", "name": "hash"},
]
"""


def _build_clusters(text: str, min_count: int = 3):
    source = reuse_index.build_source("tests/_shapes.py", text)
    members = [
        m
        for m in reuse_shapes.gen_members(source, 5)
        if not reuse_shapes.is_shape_ok(m)
    ]
    return reuse_shapes.build_clusters(members, min_count)


def test_build_clusters_groups_calls_differing_in_values(capsys):
    clusters, _ = _build_clusters(NODES)
    assert [(len(c.members), c.is_keys) for c in clusters] == [(3, False)]
    reuse_shapes.report_shapes(clusters)
    out = capsys.readouterr().out
    assert "## ModuleNode(id=<str>, name=<str>): 3 members (values)" in out
    assert "slots: id: a×1, b×1, c×1; name: src×1, m×1, probe×1" in out


def test_build_clusters_groups_dicts_differing_by_one_key():
    clusters, _ = _build_clusters(DOCUMENTS)
    assert [(len(c.members), c.is_keys) for c in clusters] == [(3, True)]
    skeleton = reuse_shapes.get_skeleton(clusters[0])
    assert skeleton == "{'id': <str>, 'name': <str>, ['conf': …]}"


def test_build_clusters_skips_a_group_below_the_minimum_count():
    assert _build_clusters(NODES, min_count=4) == ([], {})


def test_build_clusters_skips_a_cluster_nested_in_a_reported_one():
    clusters, skipped = _build_clusters(EDGES)
    assert [len(c.members) for c in clusters] == [3]
    assert "family" in reuse_shapes.get_skeleton(clusters[0])
    assert skipped["nested"] == 1


def test_build_clusters_skips_rows_of_one_table():
    clusters, skipped = _build_clusters(TABLE)
    assert not clusters
    assert skipped["table"] == 1


def test_build_clusters_drops_a_member_marked_reuse_ok():
    text = NODES.replace('"probe")', '"probe")  # reuse-ok')
    assert _build_clusters(text)[0] == []


def test_build_clusters_keeps_apart_shapes_differing_in_one_value():
    text = 'A = {"id": "a", "pipe": src}\nB = {"id": "b", "pipe": sink}\n' * 2
    assert [len(c.members) for c in _build_clusters(text, min_count=2)[0]] == [2, 2]


IDIOMS = """\
A = attrs.field(default="a", init=False, repr=False)
B = attrs.field(default="b", init=False, repr=False)
C = attrs.field(default="", init=False, repr=False)
"""
PARAMETRIZE_IDIOMS = """\
A = pytest.mark.parametrize("x", TABLE, ids=["a"])
B = pytest.mark.parametrize("y", TABLE, ids=["b"])
C = pytest.mark.parametrize("z", TABLE, ids=["c"])
"""


@pytest.mark.parametrize("text", [IDIOMS, PARAMETRIZE_IDIOMS])
def test_gen_members_skips_declaration_idioms_unless_all_callees(text):
    source = reuse_index.build_source("riko/base/_records.py", text)
    assert not list(reuse_shapes.gen_members(source, 5))
    assert len(list(reuse_shapes.gen_members(source, 5, frozenset()))) == 3


def test_main_all_callees_reports_the_idiom_cluster(monkeypatch, capsys):
    source = reuse_index.build_source("riko/base/_records.py", IDIOMS)
    monkeypatch.setattr(reuse_shapes, "gen_paths", lambda *_: [source.path])
    monkeypatch.setattr(reuse_shapes, "load_source", lambda _: source)
    assert reuse_scan.main(["--all", "--shapes"]) == 0
    assert reuse_scan.main(["--all", "--shapes", "--all-callees"]) == 1
    assert "## attrs.field(" in capsys.readouterr().out


def _build_spread_clusters(*rels: str):
    sources = [reuse_index.build_source(rel, NODES) for rel in rels]
    members = [m for s in sources for m in reuse_shapes.gen_members(s, 5)]
    return reuse_shapes.build_clusters(members, 3)[0]


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("examples,tests", [False, True, False]),
        ("only:examples", [True, False, False]),
        ("riko,mixed", [False, False, True]),
        ("tests", [False, True, True]),
    ],
)
def test_spans_keeps_clusters_spanning_the_named_roots(spec, expected):
    spreads = [
        ("examples/demo.py", "examples/usage.py"),
        ("examples/demo.py", "tests/_shapes.py"),
        ("riko/base/_nodes.py", "tests/_shapes.py"),
    ]
    clusters = [c for rels in spreads for c in _build_spread_clusters(*rels)]
    spans = reuse_shapes.Spans.parse(spec)
    assert [spans.is_spanned(c) for c in clusters] == expected


def test_main_spans_rejects_an_unknown_root(capsys):
    with pytest.raises(SystemExit):
        reuse_scan.main(["--all", "--shapes", "--spans", "docs"])
    assert "unknown roots ['docs']" in capsys.readouterr().err
