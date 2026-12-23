"""
Smoke-tests mistake_scan.py on snippets shaped like the bugs its rules were mined from.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/tidy/test_mistake_scan.py --no-cov
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import mistake_scan

RULE_CASES = [
    pytest.param("def f(limit):\n    return limit or 10\n", "RM101", id="or-default"),
    pytest.param(
        "def f(newval):\n    if newval:\n        pass\n", "RM102", id="if-value"
    ),
    pytest.param("def f(path):\n    if path:\n        pass\n", "RM102", id="if-path"),
    pytest.param("def f(keys):\n    if keys:\n        pass\n", "RM102", id="if-plural"),
    pytest.param(
        "def f(item, field, rule):\n    value = item.get(field)\n"
        "    return bool(value) if rule.get('include') else not value\n",
        "RM102",
        id="bool-value",
    ),
    pytest.param(
        "def f(objconf):\n    if objconf.join_key or objconf.other_join_key:\n"
        "        pass\n",
        "RM102",
        id="if-either-key",
    ),
    pytest.param(
        "def f(objconf):\n    if objconf.group_key:\n        pass\n",
        "RM102",
        id="if-attribute",
    ),
    pytest.param(
        "def f(previous):\n    if not (word := previous.text):\n        pass\n",
        "RM102",
        id="if-walrus-value",
    ),
    pytest.param(
        "def f(_skip):\n    if is_mapping(_skip) and (field := _skip['field']):\n"
        "        pass\n",
        "RM102",
        id="and-walrus-field",
    ),
    pytest.param(
        "def f(objconf):\n    return objconf.token_key or TOKEN_KEY\n",
        "RM101",
        id="attribute-or-default",
    ),
    pytest.param(
        "def f(def_assign, module_name):\n    _assign = def_assign or module_name\n",
        "RM101",
        id="assign-or-module-name",
    ),
    pytest.param(
        "def f(key, content):\n    yield {key: content} if key else content\n",
        "RM102",
        id="ternary-key",
    ),
    pytest.param(
        "SWITCH = {'contains': lambda x, y: x and y.lower() in x.lower()}\n",
        "RM101",
        id="lambda-and-guard",
    ),
    pytest.param("def f(it):\n    yield next(it)\n", "RM103", id="bare-next"),
    pytest.param("def f(s):\n    return list(set(s))\n", "RM201", id="set-order"),
    pytest.param("def f(a, b):\n    g(*a.difference(b))\n", "RM201", id="set-splat"),
    pytest.param("import json\njson.loads('{}')\n", "RM301", id="json-loads"),
    pytest.param(
        "names = (values.get(key) for key in ('name', 'input_key'))\n",
        "RM302",
        id="alias-keys-read-in-turn",
    ),
    pytest.param(
        "def f(it):\n    if isinstance(it, Generator):\n        it.close()\n",
        "RM401",
        id="generator-close",
    ),
    pytest.param(
        "def f(cleanup, v):\n    cleanup(v)\n", "RM402", id="dropped-callback"
    ),
    pytest.param(
        "async def f(s):\n    async for x in g(s):\n        yield x\n",
        "RM403",
        id="no-aclosing",
    ),
    pytest.param(
        "def f(value):\n    cast('SyncClosable', value).close()\n",
        "RM404",
        id="cast-close",
    ),
    pytest.param(
        "def f[T](value: T):\n    value.close()\n", "RM404", id="generic-close"
    ),
    pytest.param("def f(raw):\n    return raw.decode('utf-8')\n", "RM501", id="decode"),
    pytest.param(
        "def f(s, m):\n    i = s.find(m)\n    return s[i:]\n", "RM502", id="find-slice"
    ),
    pytest.param(
        "def f(s, m):\n    i = s.find(m) if m else 0\n    return s[i:]\n",
        "RM502",
        id="find-slice-ifexp",
    ),
    pytest.param("def f(timeout=0):\n    pass\n", "RM601", id="timeout-zero"),
    pytest.param(
        "import subprocess\nsubprocess.run(['git', 'status'], check=True)\n",
        "RM602",
        id="subprocess-no-timeout",
    ),
    pytest.param(
        "from subprocess import run\n\ndef fmt(args):\n    run(args, check=True)\n",
        "RM602",
        id="imported-run-no-timeout",
    ),
    pytest.param(
        "@define(frozen=True)\nclass C:\n    modes: frozenset[str]\n",
        "RM701",
        id="frozen-no-converter",
    ),
    pytest.param(
        "@define(frozen=True)\nclass C:\n    schemas: InputSchemas\n",
        "RM701",
        id="frozen-mutable-alias",
    ),
    pytest.param(
        "def read(url):\n    get(url, timeout=1)\n\n"
        "async def aread(url):\n    await get(url)\n",
        "RM801",
        id="twin-keywords",
    ),
    pytest.param(
        "class Tee:\n    def close(self):\n        pass\n\n"
        "class AsyncTee:\n    async def close(self):\n        pass\n",
        "RM802",
        id="twin-colors",
    ),
    pytest.param(
        "def call(wrapper, conf, options, item=None, context=None, **extra):\n"
        "    pass\n\n"
        "def build(wrapper, conf, options):\n"
        "    return partial(call, wrapper, conf, options)\n",
        "RM1001",
        id="partial-kwarg-shadow",
    ),
    pytest.param(
        "def f(caster, content, default):\n    try:\n"
        "        value = caster(content)\n"
        "    except (TypeError, InvalidOperation, ValueError):\n"
        "        value = default\n    return value\n",
        "RM1101",
        id="cast-overflow",
    ),
    pytest.param(
        "def load(source, defaults):\n"
        "    return _env_int(source, 'RIKO_CONCURRENCY_LIMIT', defaults.limit)\n",
        "RM1102",
        id="env-int-unbounded",
    ),
]
CLEAN_CASES = [
    pytest.param("def f(limit):\n    return limit or 0\n", id="empty-default"),
    pytest.param("def f(is_ok):\n    if is_ok:\n        pass\n", id="predicate"),
    pytest.param("def f(*path):\n    if path:\n        pass\n", id="if-variadic-path"),
    pytest.param("def f(*path):\n    return not path\n", id="not-variadic-path"),
    pytest.param(
        "def f(descends):\n    if descends:\n        pass\n", id="contains-trigger-word"
    ),
    pytest.param(
        "def f(node):\n    if (is_ok := node.is_ok):\n        pass\n",
        id="walrus-predicate",
    ),
    pytest.param(
        "def f(node):\n    if (things := node.value):\n        pass\n",
        id="walrus-collection-name",
    ),
    pytest.param(
        "def f(item, fields):\n    if extra := set(item).difference(fields):\n"
        "        pass\n",
        id="walrus-collection-builder",
    ),
    pytest.param("def f(it):\n    yield next(it, None)\n", id="next-default"),
    pytest.param(
        "class C:\n    def __hash__(self):\n        return hash(1)\n", id="dunder-hash"
    ),
    pytest.param(
        "def f(it):\n    if isinstance(it, AsyncGenerator):\n        raise E\n"
        "    else:\n        it.close()\n",
        id="type-discriminator",
    ),
    pytest.param(
        "async def f(s):\n    async with aclosing(g(s)) as r:\n"
        "        async for x in r:\n            yield x\n",
        id="aclosing",
    ),
    pytest.param("def f(stream: IO[str]):\n    stream.close()\n", id="typed-close"),
    pytest.param(
        "def f[T](result: T | Awaitable[T]):\n    if iscoroutine(result):\n"
        "        result.close()\n",
        id="narrowed-close",
    ),
    pytest.param(
        "def f(limit):\n    return limit or 10  # intentional: truthiness\n",
        id="suppressed",
    ),
    pytest.param(
        "class Tee:\n    def close(self):\n        pass\n\n"
        "    def __call__(self):\n        pass\n\n"
        "class AsyncTee:\n    async def aclose(self):\n        pass\n\n"
        "    async def __call__(self):\n        pass\n\n"
        "class AsyncSub(Sub):\n    async def close(self):\n        pass\n\n"
        "class Sub:\n    def close(self):\n        pass\n",
        id="prefixed-twin",
    ),
    pytest.param(
        "def f(limit, other):\n    return limit and other\n", id="and-no-reuse"
    ),
    pytest.param(
        "def call(wrapper, conf, options, /, item=None, **extra):\n    pass\n\n"
        "def build(wrapper, conf, options):\n"
        "    return partial(call, wrapper, conf, options)\n",
        id="positional-only-partial",
    ),
    pytest.param(
        "def f(caster, content, default):\n    try:\n"
        "        value = caster(content)\n"
        "    except (TypeError, InvalidOperation, ValueError, OverflowError):\n"
        "        value = default\n    return value\n",
        id="cast-overflow-caught",
    ),
    pytest.param(
        "def f(value, default):\n    try:\n"
        "        result = Decimal(str(value))\n"
        "    except (TypeError, InvalidOperation, ValueError):\n"
        "        result = default\n    return result\n",
        id="decimal-only-cast",
    ),
    pytest.param(
        "def cast_arg(value):\n    return value\n\n"
        "def f(value, default):\n    try:\n"
        "        result = cast_arg(value)\n"
        "    except (TypeError, InvalidOperation, ValueError):\n"
        "        result = default\n    return result\n",
        id="named-function-cast",
    ),
    pytest.param(
        "def require(cls, /, value, **_):\n    pass\n\n"
        "require_str = partial(require, str)\n",
        id="module-function-cls",
    ),
    pytest.param(
        "def load(source, defaults):\n    return _env_int(\n"
        "        source, 'RIKO_CONCURRENCY_LIMIT', defaults.limit, minimum=1\n    )\n",
        id="env-int-bounded",
    ),
    pytest.param(
        "import subprocess\nsubprocess.run(['git', 'status'], timeout=60)\n",
        id="subprocess-timeout",
    ),
    pytest.param("def f(args):\n    run(args)\n", id="unimported-run"),
]


def _codes(tmp_path: Path, source: str) -> set[str]:
    path = tmp_path / "mod.py"
    path.write_text(source)
    return {lead.code for lead in mistake_scan.scan_file(path)}


@pytest.mark.parametrize(("source", "code"), RULE_CASES)
def test_each_rule_flags_its_origin_shape(tmp_path, source, code):
    assert code in _codes(tmp_path, source)


@pytest.mark.parametrize("source", CLEAN_CASES)
def test_reviewed_and_safe_shapes_stay_quiet(tmp_path, source):
    assert not _codes(tmp_path, source)


@pytest.mark.parametrize("folder", ["riko/cli", ".claude/tidy", "benchmarks"])
def test_tooling_subprocess_calls_need_no_timeout(tmp_path, folder):
    path = tmp_path / folder / "mod.py"
    path.parent.mkdir(parents=True)
    path.write_text("from subprocess import run\n\ndef fmt(args):\n    run(args)\n")
    assert "RM602" not in {lead.code for lead in mistake_scan.scan_file(path)}


def test_diff_scope_reports_only_added_lines(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mistake_scan, "ROOT", tmp_path)
    (tmp_path / "riko").mkdir()
    (tmp_path / "riko" / "a.py").write_text(
        "def f(limit):\n    return limit or 1\n\n\n"
        "def g(count):\n    return count or 2\n"
    )
    diff_file = tmp_path / "scope.diff"
    diff_file.write_text(
        "diff --git a/riko/a.py b/riko/a.py\n--- a/riko/a.py\n+++ b/riko/a.py\n"
        "@@ -1,6 +1,6 @@\n def f(limit):\n     return limit or 1\n \n \n"
        " def g(count):\n"
        "-    return count\n+    return count or 2\n"
    )
    assert mistake_scan.main(["--diff-file", str(diff_file)]) == 1
    out = capsys.readouterr().out
    assert "riko/a.py:6: RM101" in out
    assert "riko/a.py:2:" not in out


def test_diff_ref_compares_against_the_committed_scanner(tmp_path, monkeypatch, capsys):
    def fake_git(*args: str, check: bool = True) -> str:
        assert args == ("show", "HEAD:.claude/tidy/mistake_scan.py")
        return Path(mistake_scan.__file__).read_text()

    monkeypatch.setattr(mistake_scan, "git", fake_git)
    path = tmp_path / "mod.py"
    path.write_text("def f(limit):\n    return limit\n")
    assert mistake_scan.main(["--diff-ref", "HEAD", str(path)]) == 0
    assert capsys.readouterr().out == "# 0 added, 0 removed\n"
    assert sys.modules["mistake_scan"] is mistake_scan


_MOVED_SCANNER = ".claude/skills/tidy/mistake_scan.py"
_MOVED_SOURCE = "from pathlib import Path\nROOT = Path(__file__).resolve().parents[3]\n"


def _fake_moved_git(listing: str):
    def fake_git(*args: str, check: bool = True) -> str:
        shown = {f"HEAD:{_MOVED_SCANNER}": _MOVED_SOURCE}
        missing = args[0] == "show" and args[1] not in shown

        if missing and check:
            raise subprocess.CalledProcessError(128, ["git", *args])

        return listing if args[0] == "ls-tree" else shown.get(args[1], "")

    return fake_git


def test_load_scanner_finds_a_moved_scanner_by_name(monkeypatch):
    listing = f"riko/mistake_scan.py\n{_MOVED_SCANNER}\nriko/a.py\n"
    monkeypatch.setattr(mistake_scan, "git", _fake_moved_git(listing))
    module = mistake_scan.load_scanner("HEAD")
    assert module.__file__ == str(mistake_scan.ROOT / _MOVED_SCANNER)
    assert module.ROOT == mistake_scan.ROOT


def test_load_scanner_names_a_ref_that_lacks_the_scanner(monkeypatch):
    monkeypatch.setattr(mistake_scan, "git", _fake_moved_git("riko/a.py\n"))

    with pytest.raises(SystemExit, match=r"HEAD tracks no mistake_scan\.py"):
        mistake_scan.load_scanner("HEAD")


def test_class_history_source_is_what_rewrap_builds():
    source = Path(mistake_scan.__file__).read_text()
    assert mistake_scan.build_class_history_source() in source


def test_class_table_lists_every_class_with_rules_or_probe(capsys):
    assert mistake_scan.main(["--classes"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n## ") + out.startswith("## ") == len(mistake_scan.CLASS_HISTORY)
    assert "## kwarg-shadow: RM1001; fixed " in out
    assert "## races: probe-only; fixed " in out
    assert "\nguard: tests/public/test_module_close.py::TestModuleClose (" in out


def test_every_guard_names_a_test_class_that_exists():
    for entry in mistake_scan.CLASS_HISTORY.values():
        if entry.guard:
            path, name = entry.guard.split(" ")[0].split("::")
            assert f"\nclass {name}" in (mistake_scan.ROOT / path).read_text()


@pytest.mark.parametrize(
    ("cited", "expected"),
    [
        pytest.param(("abc12345",), 0, id="all-cited"),
        pytest.param((), 1, id="one-uncited"),
    ],
)
def test_unclassified_lists_fixes_no_class_cites(monkeypatch, capsys, cited, expected):
    def fake_git(*args: str) -> str:
        replies = {
            "describe": "v1.0.0\n",
            "log": "abc123456 [FIX] Cited fix\ndef987654 [FIX] Typo fix\n",
        }
        return replies[args[0]]

    history = {"close": mistake_scan.BugClass(" ".join(cited), "", "")}
    monkeypatch.setattr(mistake_scan, "git", fake_git)
    monkeypatch.setattr(mistake_scan, "CLASS_HISTORY", history)
    monkeypatch.setattr(mistake_scan, "NON_BEHAVIORAL", ("def98765",))
    assert mistake_scan.main(["--unclassified"]) == expected
    out = capsys.readouterr().out
    assert out == ("" if cited else "abc123456 [FIX] Cited fix\n")


@pytest.mark.parametrize(
    ("sha", "expected"),
    [
        pytest.param("eeee5555", "non-behavioral", id="non-behavioral"),
        pytest.param("dddd4444", "probe-only: races", id="probe-only"),
        pytest.param("aaaa1111", "explained: parity", id="explained"),
        pytest.param("bbbb2222", "unexplained: parity", id="unexplained"),
        pytest.param("cccc3333", "unexplained: close", id="two-classes"),
        pytest.param("ffff6666", "uncited", id="uncited"),
        pytest.param("abab1212", "unexplained: parity", id="found-by-tag-only"),
        pytest.param("cdcd3434", "explained: parity", id="note-and-found-by-tag"),
        pytest.param("aaaa11119f", "explained: parity", id="long-sha"),
    ],
)
def test_status_reads_replay_status_from_the_table(monkeypatch, capsys, sha, expected):
    history = {
        "parity": mistake_scan.BugClass(
            "aaaa1111 (11-01 a; note); bbbb2222 (11-02 b); cccc3333 (11-03 c; note); "
            "abab1212 (11-06 f; found by close probe); cdcd3434 (11-07 g; note; found "
            "by close probe)",
            "",
            "",
        ),
        "close": mistake_scan.BugClass("cccc3333 (11-04 d)", "", ""),
        "races": mistake_scan.BugClass("dddd4444 (11-05 e)", "", ""),
    }
    monkeypatch.setattr(mistake_scan, "CLASS_HISTORY", history)
    monkeypatch.setattr(mistake_scan, "NON_BEHAVIORAL", ("eeee5555",))
    assert mistake_scan.main(["--status", sha]) == 0
    assert capsys.readouterr().out == f"{sha} {expected}\n"


SUBJECT_COUNTS = [
    pytest.param("<[FIX] Fix a, b (fixes #1)> (12-01 a; note)", 1, id="one"),
    pytest.param("<[FIX] Fix (01-02 x)> (12-01 a, b)", 2, id="dated-subject"),
    pytest.param("abcd1234 (11-01 a); <[FIX] Fix c; d> (12-01 b)", 2, id="mixed"),
]
QUOTED_SUBJECTS = [
    pytest.param("<[FIX] Yield \"\" from x> (12-01 '' value)", id="both-quotes"),
    pytest.param("<[FIX] Default x's missing pubDate> (12-01 a)", id="apostrophe"),
    pytest.param("<[FIX] Keep a \\ path> (12-01 a)", id="backslash"),
]


@pytest.mark.parametrize(("refs", "count"), SUBJECT_COUNTS)
def test_subject_ref_counts_as_one_item(refs, count):
    assert mistake_scan.BugClass(refs, "", "").count == count


@pytest.mark.parametrize("refs", QUOTED_SUBJECTS)
@pytest.mark.parametrize("guard", [(), ("g",)], ids=["no-guard", "guard"])
def test_rewrap_round_trips_a_subject_ref(refs, guard):
    wrapped = f"{refs}; {'word ' * 20}end"
    history = {"close": mistake_scan.BugClass(wrapped, "p", "s", *guard)}
    tree = ast.parse(mistake_scan.build_class_history_source(history))
    strings = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)]
    assert strings == ["close", wrapped, "p", "s", *guard]


@pytest.fixture
def repo(tmp_path, monkeypatch):
    def run(*args: str) -> str:
        config = ("-c", "user.name=t", "-c", "user.email=t@t")
        cmd = ("git", *config, "-c", "core.hooksPath=/dev/null", *args)
        found = subprocess.run(cmd, cwd=tmp_path, check=True, capture_output=True)
        return found.stdout.decode().strip()

    def commit(name: str, text: str, subject: str) -> str:
        (tmp_path / name).write_text(text)
        run("add", "-A")
        run("commit", "-qm", subject)
        return run("rev-parse", "HEAD")

    monkeypatch.setattr(mistake_scan, "ROOT", tmp_path)
    config = tmp_path / ".claude" / "land" / "land.toml"
    config.parent.mkdir(parents=True)
    config.write_text('base_branches = ["next", "main"]\n')
    run("init", "-q", "-b", "topic")
    commit("a.txt", "a\n", "init")
    return run, commit


def test_status_resolves_a_subject_ref(repo, monkeypatch, capsys):
    _, commit = repo
    sha = commit("b.py", "b = 1\n", "[FIX] Fix b, c (fixes #1)")
    refs = "<[FIX] Fix b, c (fixes #1)> (12-01 b; note)"
    history = {"parity": mistake_scan.BugClass(refs, "", "")}
    monkeypatch.setattr(mistake_scan, "CLASS_HISTORY", history)
    monkeypatch.setattr(mistake_scan, "NON_BEHAVIORAL", ())
    assert mistake_scan.main(["--status", sha]) == 0
    assert capsys.readouterr().out == f"{sha} explained: parity\n"


REMAP_CASES = [
    pytest.param("{merged8} (12-01 a)", "{merged8} (12-01 a)", id="merged-hash"),
    pytest.param(
        "{branch8} (12-01 a)", "<[FIX] Branch fix> (12-01 a)", id="to-subject"
    ),
    pytest.param("<[FIX] Merged fix> (12-01 a)", "{merged8} (12-01 a)", id="to-hash"),
    pytest.param(
        "<[FIX] Branch fix> (12-01 a)", "<[FIX] Branch fix> (12-01 a)", id="kept"
    ),
    pytest.param("{stale8} (12-01 a)", "<[FIX] Amended fix> (12-01 a)", id="stale"),
    pytest.param(
        "uncommitted ({day} `beta_name` fix)",
        "<[FIX] Branch fix> ({day} `beta_name` fix)",
        id="fill-subject",
    ),
    pytest.param(
        "uncommitted ({day} `alpha_name` fix)",
        "{merged8} ({day} `alpha_name` fix)",
        id="fill-hash",
    ),
    pytest.param(
        "uncommitted ({day} `delta_name` fix)",
        "uncommitted ({day} `delta_name` fix)",
        id="no-match",
    ),
    pytest.param(
        "uncommitted (01-01 `beta_name` fix)",
        "uncommitted (01-01 `beta_name` fix)",
        id="other-day",
    ),
]


@pytest.mark.parametrize(("refs", "expected"), REMAP_CASES)
def test_remap_cites_merged_by_hash_and_unmerged_by_subject(
    repo, tmp_path, monkeypatch, capsys, refs, expected
):
    run, commit = repo
    base = run("rev-parse", "HEAD")
    merged = commit("m.py", "alpha_name = 1\n", "[FIX] Merged fix")
    run("branch", "next")
    branch = commit("b.py", "beta_name = 1\n", "[FIX] Branch fix")
    stale = commit("c.py", "gamma = 1\n", "[FIX] Amended fix")
    (tmp_path / "c.py").write_text("gamma = 2\n")
    run("commit", "-q", "--amend", "-a", "-m", "[FIX] Amended fix")
    day = run("log", "-1", "--format=%ad", "--date=format:%m-%d")
    names = {"merged8": merged[:8], "branch8": branch[:8], "stale8": stale[:8]}
    path = tmp_path / "scan.py"
    path.write_text("NON_BEHAVIORAL = (\n)\nCLASS_HISTORY = {\n}\n")
    history = {"close": mistake_scan.BugClass(refs.format(day=day, **names), "", "")}
    monkeypatch.setattr(mistake_scan, "CLASS_HISTORY", history)
    monkeypatch.setattr(mistake_scan, "NON_BEHAVIORAL", ())
    pending = "uncommitted" in expected
    assert mistake_scan.remap_class_history(path, since=base) == pending
    wanted = expected.format(day=day, **names)
    assert f'BugClass("{wanted}", "", "")' in path.read_text()
    assert ("uncommitted" in capsys.readouterr().out) == pending


@pytest.mark.parametrize(
    ("merges", "expected", "code"),
    [
        pytest.param(True, "{new8}", 0, id="merged-successor"),
        pytest.param(False, "{old8}", 1, id="unmerged-successor"),
    ],
)
def test_remap_moves_non_behavioral_only_to_a_merged_successor(
    repo, tmp_path, monkeypatch, capsys, merges, expected, code
):
    run, commit = repo
    old = commit("b.py", "b = 1\n", "[FIX] Typo")
    (tmp_path / "b.py").write_text("b = 2\n")
    run("commit", "-q", "--amend", "-a", "-m", "[FIX] Typo")
    new = run("rev-parse", "HEAD")
    run("branch", "next", "HEAD" if merges else "HEAD~1")
    path = tmp_path / "scan.py"
    path.write_text("NON_BEHAVIORAL = (\n)\nCLASS_HISTORY = {\n}\n")
    monkeypatch.setattr(mistake_scan, "CLASS_HISTORY", {})
    monkeypatch.setattr(mistake_scan, "NON_BEHAVIORAL", (old[:8],))
    assert mistake_scan.remap_class_history(path, since="HEAD~1") == code
    wanted = expected.format(new8=new[:8], old8=old[:8])
    assert f'    "{wanted}",\n)' in path.read_text()
    assert ("is unmerged" in capsys.readouterr().out) is not merges


@pytest.mark.parametrize(
    ("refs", "expected"),
    [
        pytest.param("<[FIX] Gone> (12-01 a)", "<[FIX] Gone> matches 0", id="none"),
        pytest.param(
            "<[FIX] Fix spacing> (12-01 a)", "<[FIX] Fix spacing> matches 2", id="two"
        ),
    ],
)
def test_check_refs_reports_a_subject_matching_no_single_commit(
    repo, monkeypatch, capsys, refs, expected
):
    run, commit = repo
    commit("b.py", "b = 1\n", "[FIX] Fix spacing")
    commit("b.py", "b = 2\n", "[FIX] Fix spacing")
    run("branch", "next")
    history = {"close": mistake_scan.BugClass(refs, "", "")}
    monkeypatch.setattr(mistake_scan, "CLASS_HISTORY", history)
    monkeypatch.setattr(mistake_scan, "NON_BEHAVIORAL", ())
    assert mistake_scan.main(["--check-refs"]) == 1
    assert capsys.readouterr().out == f"close: {expected} commits\n"


def test_remap_writes_nothing_without_an_integration_branch(repo, tmp_path, capsys):
    path = tmp_path / "scan.py"
    path.write_text("unchanged\n")
    assert mistake_scan.remap_class_history(path) == 1
    assert path.read_text() == "unchanged\n"
    assert "no integration branch resolves" in capsys.readouterr().out
