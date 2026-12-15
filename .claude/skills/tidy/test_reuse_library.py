"""
Tests reuse_library.py against a fake library package.

Run after editing the tidy scripts:

    uv run --active --no-sync pytest .claude/skills/tidy/test_reuse_library.py --no-cov
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import reuse_index
import reuse_library
import reuse_scan

FILTER_BODY = """\
def use_keys_from(src, template):
    return {k: v for k, v in src.items() if k in template}
"""
PACKAGE = {
    "__init__.py": "from ._core import use_keys_from\n",
    "_core.py": FILTER_BODY,
    "_hidden.py": FILTER_BODY.replace("use_keys_from", "hidden_keys"),
    "util.py": FILTER_BODY.replace("use_keys_from", "pick_keys"),
}
# riko/modules/receive.py, 2026-12-14
RECEIVE_SITE = """\
def f(params, fkwargs):
    accepted = {k: v for k, v in fkwargs.items() if k in params}
    return accepted
"""
OTHER_FILTER = RECEIVE_SITE.replace(" in params", " not in params")
FOUND = {("fakelib.use_keys_from", "idiom"), ("fakelib.util.pick_keys", "idiom")}


@pytest.fixture
def fakelib(tmp_path, monkeypatch):
    package = tmp_path / "fakelib"
    package.mkdir()

    for name, text in PACKAGE.items():
        (package / name).write_text(text)

    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(reuse_library, "WALKED", frozenset({"fakelib"}))
    importlib.invalidate_caches()
    yield "fakelib"

    for name in [name for name in sys.modules if name.startswith("fakelib")]:
        del sys.modules[name]


def _matched(text: str) -> set[tuple[str, str]]:
    helpers = list(reuse_library.gen_library_helpers(5, "fakelib"))
    site = reuse_index.build_source("riko/mod.py", text)
    bodies = reuse_scan.get_whole_bodies(helpers)
    found = reuse_scan.gen_matches(helpers, [site], None, bodies)
    return {(match.helper.where, match.helper.tier) for match in found}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(RECEIVE_SITE, FOUND, id="copy"),
        pytest.param(OTHER_FILTER, set(), id="negated"),
    ],
)
def test_gen_library_helpers_matches_a_restated_library_body(fakelib, text, expected):
    assert _matched(text) == expected


def test_gen_library_helpers_indexes_public_names_only(fakelib):
    helpers = reuse_library.gen_library_helpers(5, fakelib)
    names = {helper.where for helper in helpers}
    assert names == {"fakelib.use_keys_from", "fakelib.util.pick_keys"}


def test_gen_modules_skips_a_skipped_module(fakelib, monkeypatch):
    monkeypatch.setattr(reuse_library, "SKIPPED_MODULES", frozenset({"fakelib.util"}))
    helpers = reuse_library.gen_library_helpers(5, fakelib)
    assert {helper.where for helper in helpers} == {"fakelib.use_keys_from"}


def test_gen_modules_skips_a_missing_module():
    assert not list(reuse_library.gen_modules("no_such_module"))
