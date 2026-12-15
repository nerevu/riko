"""
Tests precedent_scan.py on names from the 2026-12-14 precedent sweep.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/skills/tidy/test_precedent_scan.py --no-cov
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import mistake_scan
import precedent_scan

QUEUE_CALLBACK = """\
class _BaseExecution:
    def queue_callback(self, func, *args):
        \"\"\"Registers a synchronous ``func`` to run during exit-stack unwind.\"\"\"
        self._require_open("add a callback to")
        self._stack.callback(self._record_cleanup_error, func, *args)
"""
PUSH_WORK_CALLBACK = """\
class Driver:
    def push_work_callback(self, func, *args, **kwargs):
        self._work.push_async_callback(func, *args, **kwargs)
"""
SAME_NAME = """\
class Driver:
    def push_async_callback(self, func, *args):
        self._stack.push_async_callback(func, *args)
"""
QUALIFIED = """\
class Workflow:
    def resolve_inputs(self, given):
        return self._schemas.resolve(given)
"""
DERIVED = """\
class _PreparedOperator:
    def _finish(self, result):
        emit = self.prepared.resolve_emit(result)
        return self.module.process(result, emit=emit)
"""
ALIASED = """\
class AsyncExecution:
    def queue_async_callback(self, func, *args):
        record = self._arecord_cleanup_error
        self._driver.push_async_callback(record, func, *args)
"""
DEFINED = """\
class Driver:
    def push_async_callback(self, func, *args):
        self._stack.push_async_callback(func, *args)

    def push_work_callback(self, func, *args):
        self._work.push_async_callback(func, *args)
"""
STORAGE = """\
class Registry:
    def _load_entry_point(self, name):
        return self._loaded.get(name)
"""
PARTIAL = """\
class Driver:
    def start_soon(self, func, *args, name=None):
        self._group.start_soon(func, *args)
"""
START_ROOT_TASK = "import asyncio\n\nstart_root_task = asyncio.create_task\n"
SAME_ALIAS = "import asyncio\n\ncreate_task = asyncio.create_task\n"
LOCAL_ALIAS = "def f(value):\n    closer = value.close\n"
# name, whether it is a noun lead
NOUNS = [
    pytest.param("start_close", True, id="verb-close"),
    pytest.param("_owning_closes", True, id="closes"),
    pytest.param("PassingClose", True, id="capwords"),
    pytest.param("close_owner", True, id="owner"),
    pytest.param("aclose_owner", True, id="aclose-owner"),
    pytest.param("aauto_close", False, id="auto"),
    pytest.param("maybe_close", False, id="maybe"),
    pytest.param("close_shielded", False, id="leading-verb"),
    pytest.param("get_async_closer", False, id="closer"),
    pytest.param("phase_owners", False, id="owner-without-close"),
]
# source, kind, name, whether a ruled lead prints
RULED = [
    pytest.param("def map_unordered(f, xs): ...\n", "map_unordered", True, id="imap"),
    pytest.param("def map_values(f, xs): ...\n", "map_values", False, id="map-values"),
    pytest.param("def f(xs, window=4): ...\n", "window", True, id="window"),
    pytest.param("def f(xs, buffer=4): ...\n", "buffer", False, id="buffer"),
    pytest.param("def f(xs, holder=None): ...\n", "holder", True, id="holder"),
    pytest.param(
        "def is_thread_holder(n): ...\n", "is_thread_holder", False, id="holder-def"
    ),
]


def _leads(source: str, released: frozenset[str] = frozenset()) -> list[str]:
    path = precedent_scan.ROOT / "riko" / "mod.py"
    found = precedent_scan.gen_leads(path, ast.parse(source), set(released))
    return [lead for _, lead in found]


@pytest.mark.parametrize(("name", "expected"), NOUNS)
def test_get_noun_reason_flags_close_as_a_noun_and_owner_wording(name, expected):
    assert (precedent_scan.get_noun_reason(name) is not None) is expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(QUEUE_CALLBACK, "self._stack.callback", id="guarded"),
        pytest.param(PUSH_WORK_CALLBACK, "self._work.push_async_callback", id="plain"),
        pytest.param(SAME_NAME, None, id="same-name"),
        pytest.param(STORAGE, None, id="container"),
        pytest.param(PARTIAL, None, id="dropped-param"),
        pytest.param(QUALIFIED, None, id="qualified-name"),
        pytest.param(DERIVED, None, id="derived-arg"),
        pytest.param(ALIASED, "self._driver.push_async_callback", id="aliased-arg"),
    ],
)
def test_get_delegate_finds_a_method_renaming_its_callee(source, expected):
    func = ast.parse(source).body[0].body[0]
    assert precedent_scan.get_delegate(func) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(START_ROOT_TASK, True, id="renamed-import"),
        pytest.param(SAME_ALIAS, False, id="same-name"),
        pytest.param(LOCAL_ALIAS, False, id="local"),
    ],
)
def test_gen_aliases_finds_an_import_bound_under_another_name(source, expected):
    found = list(precedent_scan.gen_aliases(Path("mod.py"), ast.parse(source)))
    assert bool(found) is expected


@pytest.mark.parametrize(("source", "name", "expected"), RULED)
def test_gen_leads_reports_a_name_a_ruling_settled(source, name, expected):
    ruled = [lead for lead in _leads(source) if f"precedent ruled {name}:" in lead]
    assert bool(ruled) is expected


def test_gen_delegates_skips_a_callee_its_class_defines():
    found = precedent_scan.gen_delegates(Path("mod.py"), ast.parse(DEFINED))
    assert not list(found)


def test_gen_leads_skips_a_kept_name():
    source = "def f(xs, window=4): ...\n"
    path = precedent_scan.ROOT / "riko" / "bado" / "_concurrent.py"
    assert _leads(source)
    assert not list(precedent_scan.gen_leads(path, ast.parse(source), set()))


def test_gen_leads_skips_a_released_name():
    assert _leads(START_ROOT_TASK)
    assert not _leads(START_ROOT_TASK, frozenset({"start_root_task"}))


def test_main_scans_riko_at_a_revision(tmp_path, monkeypatch, capsys):
    def run(*args: str) -> None:
        config = ("-c", "user.name=t", "-c", "user.email=t@t")
        cmd = ("git", *config, "-c", "core.hooksPath=/dev/null", *args)
        subprocess.run(cmd, cwd=tmp_path, check=True, capture_output=True)

    (tmp_path / "riko").mkdir()
    (tmp_path / "riko" / "m.py").write_text(PUSH_WORK_CALLBACK)
    run("init", "-q")
    run("add", "-A")
    run("commit", "-qm", "riko")
    monkeypatch.setattr(precedent_scan, "ROOT", tmp_path)
    monkeypatch.setattr(mistake_scan, "ROOT", tmp_path)
    (tmp_path / "riko" / "m.py").write_text("")

    assert precedent_scan.main(["--all", "--rev", "HEAD"]) == 0
    leads = capsys.readouterr().out.splitlines()
    assert leads
    assert all(lead.startswith("riko/m.py:") for lead in leads)


def test_main_rejects_rev_without_all():
    with pytest.raises(SystemExit):
        precedent_scan.main(["--diff-file", "-", "--rev", "HEAD"])
