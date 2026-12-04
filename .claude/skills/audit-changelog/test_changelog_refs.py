"""
Smoke-tests changelog_refs.py's name extraction and exemptions.

Run after editing the script:

    uv run --active --no-sync pytest \\
        .claude/skills/audit-changelog/test_changelog_refs.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import changelog_refs
import changelog_stats
import surface_diff

_TAG = "v0.77.3"
_HAS_TAG = surface_diff._git("rev-parse", "-q", "--verify", f"{_TAG}^{{commit}}")

CHANGES = """- Errors:

  - ``Old`` stays (not a rename)

- Renamed (old → new):

  - ``riko.list_targets`` → ``riko.list_formats``
  - ``ModuleRegistry.resolve(name, interface)`` →
    ``require(name)``
"""


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        pytest.param("``riko.a``/``b`` → ``c``", ["riko.a", "b"], id="arrow"),
        pytest.param("``a``, ``b``: use ``c``", ["a", "b"], id="colon"),
        pytest.param("``a`` (``Pipeline`` reserves it). Use ``c``", ["a"], id="aside"),
        pytest.param("``f(x)`` and ``mode=`` → none", ["f", "mode"], id="call-args"),
        pytest.param('``{"default": 1}`` → ``x``', [], id="not-a-name"),
    ],
)
def test_reads_old_names(item: str, expected: list[str]) -> None:
    """Takes the names left of the arrow, else before the first colon or period."""
    assert changelog_refs.get_old_names(item) == expected


def test_reads_only_the_named_group() -> None:
    """Joins wrapped items and skips the other groups."""
    section = changelog_stats.Section("Changes", CHANGES.splitlines())
    assert changelog_refs.get_items(section, "Renamed") == [
        "``riko.list_targets`` → ``riko.list_formats``",
        "``ModuleRegistry.resolve(name, interface)`` → ``require(name)``",
    ]


def test_matches_a_released_literal_by_last_component() -> None:
    """Finds ``list_targets`` inside a dotted literal, not in plain prose."""
    released = "- Added ``riko.list_targets`` here.\n- list_formats in prose\n"
    assert changelog_refs.is_named("riko.list_targets", released)
    assert not changelog_refs.is_named("list_formats", released)


@pytest.mark.parametrize(
    ("name", "item", "first", "newest", "expected"),
    [
        pytest.param(
            "topsort", "``topsort`` → x", "v0.68.0", True, "accepted", id="accepted"
        ),
        pytest.param(
            "limit", "``f``'s ``limit`` → ``n``", "v0.40.0", True, "param", id="param"
        ),
        pytest.param("x", "``x`` → ``y``", "v0.28.0", True, "pre-v0.28", id="oldest"),
        pytest.param("x", "``x`` → ``y``", "v0.28.0", False, "", id="oldest-removed"),
        pytest.param("x", "``x`` → ``y``", "v0.70.0", True, "", id="lead"),
    ],
)
def test_exempts_by_ruling(
    name: str, item: str, first: str, newest: bool, expected: str
) -> None:
    """Exempts accepted names, owner-named parameters, and names both end tags have."""
    exemption = changelog_refs.get_exemption(name, item, first, "v0.28.0", newest)
    assert exemption == expected


@pytest.mark.parametrize(
    ("presence", "expected"),
    [
        pytest.param("0110", "v0.2.0", id="removed"),
        pytest.param("1011", "v0.1.0", id="restored"),
        pytest.param("1101", "v0.1.0", id="restored-late"),
        pytest.param("1100", "v0.1.0", id="oldest-removed"),
        pytest.param("0011", "v0.3.0", id="added"),
        pytest.param("0000", "-", id="never"),
    ],
)
def test_loads_the_oldest_tag_with_the_word(presence: str, expected: str) -> None:
    """Scans every tag, so a removed or restored name still finds its first tag."""
    tags = {tag: tag for tag in ["v0.1.0", "v0.2.0", "v0.3.0", "v0.4.0"]}
    known = {f"{t}:x": bit == "1" for t, bit in zip(tags, presence, strict=True)}
    assert changelog_refs.load_first_tag("x", tags, known) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("list_targets", True, id="riko-all"),
        pytest.param("ModuleMetadata", True, id="ext-all"),
        pytest.param("Formats", False, id="prose"),
        pytest.param("is_async", False, id="parameter"),
        pytest.param("Pipeline", False, id="type-alias"),
    ],
)
@pytest.mark.skipif(_HAS_TAG.returncode != 0, reason=f"no readable {_TAG} tag")
def test_loads_only_the_tags_public_names(name: str, expected: bool) -> None:
    """Counts a name the tag lists in a public ``__all__``, not one only in its code."""
    assert (name in changelog_refs.load_public(_TAG)) is expected
